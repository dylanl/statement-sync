"""Orchestration: open a browser per institution, find, download, upload."""
from __future__ import annotations

import dataclasses
import re
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

from .config import Config, InstitutionOverride, get_bank_credentials
from .institutions import Institution, get
from .institutions.base import DOC_KINDS, tax_form_name, tax_year
from .paperless import Paperless, file_hashes
from .state import State


def effective(inst: Institution, cfg: Config) -> tuple[Institution, InstitutionOverride]:
    ov = cfg.institutions.get(inst.slug, InstitutionOverride())
    changes = {}
    if ov.statements_url:
        changes["statements_url"] = ov.statements_url
    if ov.statement_link_selector:
        changes["statement_link_selector"] = ov.statement_link_selector
    if ov.correspondent:
        changes["correspondent"] = ov.correspondent
    return (dataclasses.replace(inst, **changes) if changes else inst), ov


@contextmanager
def browser_page(cfg: Config, slug: str, headless: bool | None = None):
    profile = cfg.profiles_dir / slug
    profile.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        kwargs = dict(
            user_data_dir=str(profile),
            headless=cfg.headless if headless is None else headless,
            accept_downloads=True,
            viewport={"width": 1400, "height": 1000},
        )
        if cfg.browser_executable:
            kwargs["executable_path"] = cfg.browser_executable
        elif cfg.browser_channel:
            kwargs["channel"] = cfg.browser_channel
        ctx = pw.chromium.launch_persistent_context(**kwargs)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            yield page
        finally:
            ctx.close()


def open_statements(inst: Institution, ov: InstitutionOverride, cfg: Config, page: Page,
                    interactive: bool) -> bool:
    page.goto(inst.statements_url, wait_until="domcontentloaded")
    page.wait_for_timeout(3000)
    if inst.is_logged_in(page):
        inst.prepare_statements_page(page)
        return True
    if ov.autofill_login:
        user, pw = get_bank_credentials(inst.slug)
        if user and pw:
            inst.autofill_login(page, user, pw)
    if not interactive:
        print(f"  [{inst.slug}] not logged in. Run: statement-sync login {inst.slug}")
        return False
    print(f"  [{inst.slug}] Log in (and finish MFA) in the browser window. "
          f"Waiting up to {cfg.login_timeout_seconds}s...")
    if not inst.wait_for_login(page, cfg.login_timeout_seconds):
        print(f"  [{inst.slug}] gave up waiting for login")
        return False
    page.goto(inst.statements_url, wait_until="domcontentloaded")
    inst.prepare_statements_page(page)
    return True


def save_debug(cfg: Config, slug: str, page: Page) -> Path:
    d = cfg.debug_dir / slug
    d.mkdir(parents=True, exist_ok=True)
    try:
        page.screenshot(path=str(d / "statements.png"), full_page=True)
    except Exception:
        pass
    (d / "statements.html").write_text(page.content())
    (d / "url.txt").write_text(page.url)
    return d


KIND_LABEL = {"statement": "statement", "tax": "tax form", "confirmation": "trade confirmation",
              "disclosure": "disclosure"}


def final_name(inst: Institution, ref, sha: str) -> str:
    if ref.kind == "tax":
        year = tax_year(ref.label)
        when = str(year) if year else "undated"
    else:
        when = ref.statement_date.isoformat() if ref.statement_date else "undated"
    return f"{inst.slug}_{ref.kind}_{when}_{sha[:8]}.pdf"


def title_for(inst: Institution, ref) -> str:
    who = inst.correspondent or inst.name
    if ref.kind == "tax":
        form = tax_form_name(ref.label)
        base = f"{who} {'Form ' + form if form else 'tax form'}"
        year = tax_year(ref.label)
        if year:
            base += f" {year}"
    elif ref.kind == "disclosure":
        text = re.sub(r"\s+", " ", ref.label).strip()
        text = re.sub(r"\b(pdf|download|view)\b", "", text, flags=re.I).strip(" -|")
        base = f"{who} disclosure: {text[:60]}" if text else f"{who} disclosure"
    else:
        base = f"{who} {KIND_LABEL[ref.kind]}"
        if ref.statement_date:
            base += f" {ref.statement_date:%Y-%m}"
    acct = re.search(r"(?:\.{2,}|x+|\*+|ending in\s*)(\d{3,4})\b", ref.label, re.I)
    if acct and ref.kind != "disclosure":
        base += f" (…{acct.group(1)})"
    return base


def upload_args(paperless: Paperless, kind: str, extra_tags: list[str]) -> dict:
    return {
        "tags": paperless.cfg.tags + [kind] + extra_tags,
        "document_type": paperless.cfg.document_types.get(kind),
    }


def sync_institution(slug: str, cfg: Config, state: State, paperless: Paperless | None,
                     *, interactive: bool, dry_run: bool = False,
                     kinds: list[str] | None = None) -> dict:
    inst, ov = effective(get(slug), cfg)
    kinds = kinds or cfg.kinds_for(slug)
    stats = {"found": 0, "new": 0, "uploaded": 0, "duplicates": 0, "skipped": 0, "failed": 0}
    print(f"== {inst.name} ==")
    if not inst.verified:
        print(f"  note: {inst.slug} setup is unverified. {inst.notes}")
    with browser_page(cfg, slug, headless=None if not interactive else False) as page:
        if not open_statements(inst, ov, cfg, page, interactive):
            stats["failed"] += 1
            return stats
        debug = save_debug(cfg, slug, page)
        refs = inst.find_statements(page, kinds=kinds)
        stats["found"] = len(refs)
        by_kind = ", ".join(f"{sum(r.kind == k for r in refs)} {k}" for k in kinds)
        print(f"  found {by_kind} (page snapshot in {debug})")
        todo = [r for r in refs if not state.seen_key(slug, r.key)][: ov.max_new_per_run]
        list_url = page.url
        for ref in todo:
            if page.url != list_url:  # a click navigated away: go back and re-scan
                page.goto(list_url, wait_until="domcontentloaded")
                inst.prepare_statements_page(page)
                fresh = {r.key: r for r in inst.find_statements(page, kinds=kinds)}
                if ref.key not in fresh:
                    stats["failed"] += 1
                    continue
                ref = fresh[ref.key]
            label = ref.label[:80]
            if dry_run:
                print(f"  would download [{ref.kind}]: {label}")
                continue
            tmp = inst.download(page, ref, cfg.downloads_dir / slug)
            if not tmp:
                if ref.kind == "disclosure":
                    # Many disclosure links are web pages, not PDFs. Remember and move on.
                    state.record(slug, ref.key, None, None, "", uploaded=True, ref="not-a-pdf")
                    stats["skipped"] += 1
                else:
                    stats["failed"] += 1
                continue
            sha, md5 = file_hashes(tmp)
            dest = tmp.with_name(final_name(inst, ref, sha))
            tmp.replace(dest)
            stats["new"] += 1
            if state.seen_hash(sha) or (paperless and paperless.cfg.mode == "api"
                                        and paperless.exists_by_md5(md5)):
                print(f"  already in Paperless: {label}")
                state.record(slug, ref.key, sha, md5, dest, uploaded=True, ref="duplicate")
                stats["duplicates"] += 1
                continue
            if paperless is None:
                state.record(slug, ref.key, sha, md5, dest, uploaded=False)
                print(f"  saved {dest.name} (no upload)")
                continue
            try:
                task = paperless.upload(
                    dest,
                    title=title_for(inst, ref),
                    correspondent=inst.correspondent or inst.name,
                    created=ref.statement_date if ref.kind != "tax" else None,
                    **upload_args(paperless, ref.kind, ov.tags),
                )
                state.record(slug, ref.key, sha, md5, dest, uploaded=True, ref=task)
                stats["uploaded"] += 1
                print(f"  uploaded {dest.name}")
            except Exception as e:
                state.record(slug, ref.key, sha, md5, dest, uploaded=False)
                stats["failed"] += 1
                print(f"  upload failed for {dest.name}: {e}")
    return stats


def retry_pending(cfg: Config, state: State, paperless: Paperless) -> int:
    n = 0
    for slug, key, path in state.pending_uploads():
        p = Path(path)
        if not p.exists():
            continue
        inst = effective(get(slug), cfg)[0]
        sha, md5 = file_hashes(p)
        if paperless.cfg.mode == "api" and paperless.exists_by_md5(md5):
            state.record(slug, key, sha, md5, p, uploaded=True, ref="duplicate")
            continue
        parts = p.stem.split("_")
        kind = next((k for k in DOC_KINDS if k in parts), "statement")
        task = paperless.upload(p, title=p.stem, correspondent=inst.correspondent or inst.name,
                                **upload_args(paperless, kind, []))
        state.record(slug, key, sha, md5, p, uploaded=True, ref=task)
        n += 1
    return n

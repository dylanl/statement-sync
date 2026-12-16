"""Command line entry point."""
from __future__ import annotations

import argparse
import getpass
import sys

from .config import KEYRING_SERVICE, load_config, validate_kinds
from .institutions.base import DOC_KINDS
from .institutions import INSTITUTIONS, get
from .paperless import Paperless
from .state import State
from .sync import browser_page, effective, open_statements, retry_pending, save_debug, sync_institution


def _kinds(text: str) -> list[str]:
    kinds = [k.strip() for k in text.split(",") if k.strip()]
    validate_kinds(kinds)
    return kinds


def _enabled(cfg, only: list[str]) -> list[str]:
    if only:
        return only
    if cfg.institutions:
        return [s for s, ov in cfg.institutions.items() if ov.enabled]
    return list(INSTITUTIONS)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="statement-sync")
    ap.add_argument("-c", "--config", default="config.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="show supported institutions")

    p = sub.add_parser("login", help="open a browser so you can log in once (saves the session)")
    p.add_argument("slug")

    p = sub.add_parser("discover", help="log in if needed and list documents found on the page")
    p.add_argument("slug")
    p.add_argument("--kinds", default=",".join(DOC_KINDS),
                   help="comma list (default: all kinds, so you see everything)")

    p = sub.add_parser("sync", help="download new statements and upload to Paperless")
    p.add_argument("slugs", nargs="*")
    p.add_argument("--no-upload", action="store_true", help="download only")
    p.add_argument("--dry-run", action="store_true", help="list, don't download")
    p.add_argument("--kinds", help="comma list overriding config: statement,tax,confirmation,disclosure")
    p.add_argument("--unattended", action="store_true",
                   help="never wait for a manual login (for cron); skip sites that need one")

    sub.add_parser("check-paperless", help="test the Paperless connection")
    sub.add_parser("retry-uploads", help="upload files that downloaded but failed to upload")

    p = sub.add_parser("set-secret", help="store a secret in the OS keyring")
    p.add_argument("name", help="e.g. paperless:token, schwab:username, schwab:password")

    a = ap.parse_args(argv)
    cfg = load_config(a.config)

    if a.cmd == "list":
        for s, i in INSTITUTIONS.items():
            flag = "verified" if i.verified else "UNVERIFIED"
            print(f"{s:14} {i.name:34} [{flag}] {i.notes}")
        return 0

    if a.cmd == "set-secret":
        import keyring

        keyring.set_password(KEYRING_SERVICE, a.name, getpass.getpass(f"{a.name}: "))
        print("saved to keyring")
        return 0

    if a.cmd == "check-paperless":
        Paperless(cfg.paperless).ping()
        print(f"Paperless OK at {cfg.paperless.url}")
        return 0

    if a.cmd == "login":
        inst, ov = effective(get(a.slug), cfg)
        with browser_page(cfg, a.slug, headless=False) as page:
            page.goto(inst.login_url)
            print(f"Log in to {inst.name} in the browser window (tick 'remember this device'"
                  f" if offered). Waiting up to {cfg.login_timeout_seconds}s...")
            ok = inst.wait_for_login(page, cfg.login_timeout_seconds)
            print("logged in, session saved" if ok else "timed out")
            return 0 if ok else 1

    if a.cmd == "discover":
        inst, ov = effective(get(a.slug), cfg)
        with browser_page(cfg, a.slug, headless=False) as page:
            if not open_statements(inst, ov, cfg, page, interactive=True):
                return 1
            d = save_debug(cfg, a.slug, page)
            refs = inst.find_statements(page, kinds=_kinds(a.kinds))
            print(f"URL: {page.url}\nSnapshot: {d}\nFound {len(refs)} candidates:")
            for r in refs:
                print(f"  {r.kind:12} {r.statement_date or '????-??-??'}  {r.label[:100]}")
            input("Press Enter to close the browser...")
        return 0

    if a.cmd in ("sync", "retry-uploads"):
        state = State(cfg.state_db)
        paperless = None
        if a.cmd == "retry-uploads" or not a.no_upload:
            paperless = Paperless(cfg.paperless)
            paperless.ping()
        if a.cmd == "retry-uploads":
            print(f"uploaded {retry_pending(cfg, state, paperless)} files")
            return 0
        totals = {}
        for slug in _enabled(cfg, a.slugs):
            try:
                st = sync_institution(slug, cfg, state, paperless,
                                      interactive=not a.unattended, dry_run=a.dry_run,
                                      kinds=_kinds(a.kinds) if a.kinds else None)
            except Exception as e:
                print(f"  [{slug}] error: {e.__class__.__name__}: {e}")
                st = {"failed": 1}
            totals[slug] = st
        print("\nSummary:")
        for slug, st in totals.items():
            print(f"  {slug:14} " + ", ".join(f"{k}={v}" for k, v in st.items()))
        return 1 if any(st.get("failed") for st in totals.values()) else 0
    return 2


if __name__ == "__main__":
    sys.exit(main())

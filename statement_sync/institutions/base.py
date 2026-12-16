"""Generic browser-driven statement fetcher.

Each institution is described by an `Institution` spec (login page, statements
page, what a logged-in page looks like). The generic code then:

1. opens the statements page in a persistent browser profile, so you only
   log in and pass MFA by hand once in a while;
2. scans the page (and its iframes) for links or buttons that look like
   statement downloads;
3. downloads each one it has not seen before, whether the site serves it as a
   direct link, a browser download, or a PDF opened in a new tab.

Sites that need clicks before statements show up (picking an account, a year,
"Statements" vs "Tax documents") override `prepare_statements_page`.
"""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from playwright.sync_api import BrowserContext, Download, Frame, Page, Response

MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
DATE_PATTERNS = [
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "ymd"),
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b"), "mdy"),
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2})\b"), "mdy2"),
    (re.compile(rf"\b({MONTHS})[a-z]*\.?\s+(\d{{1,2}}),?\s+(\d{{4}})\b", re.I), "mon_d_y"),
    (re.compile(rf"\b({MONTHS})[a-z]*\.?\s+(\d{{4}})\b", re.I), "mon_y"),
]
MONTH_NUM = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}


def parse_date(text: str) -> date | None:
    """Pull the most recent date out of a row of text (statement period end)."""
    found: list[date] = []
    for rx, kind in DATE_PATTERNS:
        for m in rx.finditer(text or ""):
            try:
                if kind == "ymd":
                    d = date(int(m[1]), int(m[2]), int(m[3]))
                elif kind == "mdy":
                    d = date(int(m[3]), int(m[1]), int(m[2]))
                elif kind == "mdy2":
                    d = date(2000 + int(m[3]), int(m[1]), int(m[2]))
                elif kind == "mon_d_y":
                    d = date(int(m[3]), MONTH_NUM[m[1][:3].lower()], int(m[2]))
                else:
                    d = date(int(m[2]), MONTH_NUM[m[1][:3].lower()], 1)
            except (ValueError, KeyError):
                continue
            if 1990 <= d.year <= datetime.now().year + 1:
                found.append(d)
    return max(found) if found else None


@dataclass
class StatementRef:
    key: str            # stable id used for dedupe across runs
    label: str          # human-readable text from the page
    href: str | None
    frame_index: int
    element_index: int
    statement_date: date | None = None
    kind: str = "statement"     # statement | tax | confirmation | disclosure


DOC_KINDS = ("statement", "tax", "confirmation", "disclosure")
_TAX_RX = re.compile(
    r"\b(tax|1099(?:-[a-z]{1,4})?|w-?2|w-?8\w*|5498(?:-[a-z]+)?|1098(?:-[a-z]+)?|k-?1|8949|1042-?s|"
    r"composite form|cost basis)\b", re.I)
_CONFIRM_RX = re.compile(r"\b(trade confirm\w*|confirmations?|confirms?)\b", re.I)
_DISCLOSURE_RX = re.compile(
    r"\b(prospectus\w*|privacy|disclosures?|agreements?|terms|fee schedule|notices?|annual report|"
    r"semi-?annual report|shareholder report|form crs|relationship summary|important information|"
    r"proxy|amendment)\b", re.I)
_FORM_RX = re.compile(r"\b(1099(?:-[a-z]{1,4})?|w-?2|5498(?:-[a-z]+)?|1098(?:-[a-z]+)?|k-?1|1042-?s)\b", re.I)


def classify(text: str) -> str:
    """Guess what kind of document a row/link is from its text."""
    if _TAX_RX.search(text or ""):
        return "tax"
    if _CONFIRM_RX.search(text or ""):
        return "confirmation"
    if _DISCLOSURE_RX.search(text or ""):
        return "disclosure"
    return "statement"


def tax_form_name(text: str) -> str | None:
    m = _FORM_RX.search(text or "")
    return m.group(1).upper() if m else None


def tax_year(text: str) -> int | None:
    years = [int(y) for y in re.findall(r"\b(19\d{2}|20\d{2})\b", text or "")
             if int(y) <= datetime.now().year]
    # Forms are issued the year after the tax year, so the earliest year is the tax year.
    return min(years) if years else None


# JavaScript run in each frame: tag candidate elements and return their info.
_SCAN_JS = r"""
(selector) => {
  const out = [];
  const els = selector
    ? Array.from(document.querySelectorAll(selector))
    : Array.from(document.querySelectorAll('a, button, [role="button"], [role="link"]'));
  // Anything that might be a document. Python decides the kind and filters.
  const want = /(statement|\.pdf|pdf|download|view document|e-?document|tax|1099|w-?2|5498|1098|prospectus|disclosure|notice|agreement|confirm|report)/i;
  // Site navigation that is never a document.
  const avoid = /(help|faq|sign ?out|log ?out|settings|go paperless|paperless settings|delivery preferences|contact us|learn more)/i;
  els.forEach((el, i) => {
    const href = el.getAttribute('href') || '';
    const own = [el.innerText, el.getAttribute('aria-label'), el.getAttribute('title'), href]
      .filter(Boolean).join(' ');
    const row = el.closest('tr, li, [role="row"], [class*="row" i], [class*="item" i]');
    const rowText = (row ? row.innerText : el.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 300);
    if (!selector) {
      if (!want.test(own) && !want.test(rowText)) return;
      if (avoid.test(own + ' ' + rowText)) return;
      const r = el.getBoundingClientRect();
      if (r.width === 0 && r.height === 0) return;
    }
    el.setAttribute('data-statement-sync-idx', String(i));
    out.push({ idx: i, href: el.href || href || null, text: (own || '').trim().slice(0, 200), rowText });
  });
  return out;
}
"""


@dataclass
class Institution:
    slug: str
    name: str
    login_url: str
    statements_url: str
    correspondent: str | None = None
    # Regexes on the URL meaning "you are on a login / MFA page".
    login_url_patterns: list[str] = field(default_factory=lambda: [r"login", r"logon", r"sign-?in", r"auth"])
    # CSS selector that only appears when logged in (optional, more reliable).
    logged_in_selector: str | None = None
    # CSS selector that matches exactly the statement download links (optional).
    statement_link_selector: str | None = None
    # True once the URLs/selectors have been checked against the real site.
    verified: bool = False
    notes: str = ""

    # ---------------------------------------------------------------- login
    def is_logged_in(self, page: Page) -> bool:
        if self.logged_in_selector:
            try:
                return page.locator(self.logged_in_selector).first.is_visible(timeout=1500)
            except Exception:
                return False
        url = page.url.lower()
        if any(re.search(p, url) for p in self.login_url_patterns):
            return False
        try:
            if page.locator("input[type=password]:visible").count() > 0:
                return False
        except Exception:
            pass
        return True

    def autofill_login(self, page: Page, username: str, password: str) -> None:
        """Best-effort: fill the first visible username + password fields and submit.
        MFA is always left to you."""
        pw = page.locator("input[type=password]:visible").first
        user = page.locator(
            "input[type=email]:visible, input[autocomplete=username]:visible, "
            "input[name*=user i]:visible, input[id*=user i]:visible, input[type=text]:visible"
        ).first
        try:
            user.fill(username, timeout=5000)
            if pw.count() == 0:  # two-step sign-in: username first
                page.keyboard.press("Enter")
                page.locator("input[type=password]:visible").first.wait_for(timeout=15000)
                pw = page.locator("input[type=password]:visible").first
            pw.fill(password, timeout=5000)
            pw.press("Enter")
        except Exception as e:  # leave it to the human
            print(f"  [{self.slug}] autofill did not finish ({e.__class__.__name__}); finish logging in by hand")

    def wait_for_login(self, page: Page, timeout_s: int) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if self.is_logged_in(page):
                return True
            page.wait_for_timeout(2000)
        return False

    # ----------------------------------------------------------- statements
    def prepare_statements_page(self, page: Page) -> None:
        """Hook for sites that need extra clicks. Default: wait for things to settle."""
        try:
            page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass
        page.wait_for_timeout(2000)

    def find_statements(self, page: Page, selector: str | None = None,
                        kinds: tuple[str, ...] | list[str] = ("statement",)) -> list[StatementRef]:
        """Find downloadable documents of the given kinds on the page."""
        selector = selector or self.statement_link_selector
        refs: list[StatementRef] = []
        seen: set[str] = set()
        for fi, frame in enumerate(page.frames):
            try:
                items = frame.evaluate(_SCAN_JS, selector)
            except Exception:
                continue
            for it in items:
                label = it["rowText"] or it["text"]
                href = it["href"] if it["href"] and not it["href"].startswith("javascript") else None
                key = self.statement_key(label, href)
                if key in seen:
                    continue
                seen.add(key)
                kind = classify(f"{label} {it['text']}")
                if kind not in kinds:
                    continue
                refs.append(StatementRef(key, label, href, fi, it["idx"], parse_date(label), kind))
        return refs

    def statement_key(self, label: str, href: str | None) -> str:
        # Row text is usually stable; hrefs often carry session tokens.
        basis = re.sub(r"\s+", " ", label or "").strip().lower()
        if not basis and href:
            basis = re.sub(r"[?#].*$", "", href)
        return hashlib.sha1(basis.encode()).hexdigest()[:16]

    def download(self, page: Page, ref: StatementRef, dest_dir: Path, timeout_s: int = 45) -> Path | None:
        """Get the PDF for one statement. Returns the saved path, or None."""
        ctx: BrowserContext = page.context
        dest_dir.mkdir(parents=True, exist_ok=True)
        tmp = dest_dir / f".{self.slug}-{ref.key}.part"

        # 1. Direct link: fetch with the browser's cookies.
        if ref.href and ref.href.startswith("http"):
            try:
                r = ctx.request.get(ref.href, timeout=timeout_s * 1000)
                body = r.body()
                if r.ok and body[:4] == b"%PDF":
                    tmp.write_bytes(body)
                    return tmp
                ct = r.headers.get("content-type", "")
                if ref.kind == "disclosure" and r.ok and "html" in ct:
                    return None  # an ordinary web page, not a document; don't wait on a click
            except Exception:
                pass

        # 2. Click it and catch whatever happens: a download, a popup, or a PDF response.
        got: dict[str, object] = {}

        def on_download(d: Download):
            got.setdefault("download", d)

        def on_page(p: Page):
            got.setdefault("popup", p)
            p.on("download", on_download)  # PDFs opened in a new tab often arrive as downloads

        def on_response(resp: Response):
            ct = (resp.headers or {}).get("content-type", "")
            if "pdf" in ct.lower():
                got.setdefault("response", resp)

        page.on("download", on_download)
        ctx.on("page", on_page)
        ctx.on("response", on_response)
        try:
            frame: Frame = page.frames[ref.frame_index]
            frame.locator(f'[data-statement-sync-idx="{ref.element_index}"]').first.click(timeout=10000)
            deadline = time.time() + timeout_s
            while time.time() < deadline and not got:
                page.wait_for_timeout(500)
            if got and "download" not in got:
                page.wait_for_timeout(1500)  # a download event can trail the PDF response
            if "popup" in got and "download" not in got and "response" not in got:
                popup_deadline = time.time() + 10
                while time.time() < popup_deadline and not ("download" in got or "response" in got):
                    page.wait_for_timeout(500)
            if "download" in got:
                d: Download = got["download"]  # type: ignore[assignment]
                d.save_as(tmp)
            else:
                if "popup" in got and "response" not in got:
                    popup: Page = got["popup"]  # type: ignore[assignment]
                    if popup.url.startswith("http"):
                        r = ctx.request.get(popup.url)
                        if r.ok and r.body()[:4] == b"%PDF":
                            tmp.write_bytes(r.body())
                if "popup" in got:
                    got["popup"].close()  # type: ignore[union-attr]
                if "response" in got and not tmp.exists():
                    resp: Response = got["response"]  # type: ignore[assignment]
                    try:
                        body = resp.body()
                    except Exception:  # body gone after navigation: fetch it again
                        body = ctx.request.get(resp.url).body()
                    if body[:4] == b"%PDF":
                        tmp.write_bytes(body)
        except Exception as e:
            print(f"  [{self.slug}] could not download {ref.label[:60]!r}: {e.__class__.__name__}: {e}")
        finally:
            page.remove_listener("download", on_download)
            ctx.remove_listener("page", on_page)
            ctx.remove_listener("response", on_response)

        if tmp.exists() and tmp.read_bytes()[:4] == b"%PDF":
            return tmp
        tmp.unlink(missing_ok=True)
        return None

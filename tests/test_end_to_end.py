"""Drive a real (headless) Chromium against a fake bank site and fake Paperless."""
import glob
import os

import pytest

from statement_sync import institutions
from statement_sync.config import Config, PaperlessConfig
from statement_sync.institutions.base import Institution
from statement_sync.paperless import Paperless
from statement_sync.state import State
from statement_sync.sync import browser_page, sync_institution

CHROME = (glob.glob("/opt/pw-browsers/chromium-*/chrome-linux64/chrome") or [None])[0]


@pytest.mark.skipif(not CHROME and not os.environ.get("E2E"), reason="no chromium")
def test_sync_twice(server, tmp_path):
    institutions.INSTITUTIONS["fakebank"] = Institution(
        slug="fakebank", name="Fake Bank",
        login_url=server.url + "/login", statements_url=server.url + "/statements")
    cfg = Config(home=tmp_path, headless=True, browser_channel=None, browser_executable=CHROME,
                 paperless=PaperlessConfig(url=server.url, token="testtoken"),
                 login_timeout_seconds=5)
    state = State(cfg.state_db)
    pl = Paperless(cfg.paperless)

    # Not logged in yet and unattended: should report, not hang.
    st = sync_institution("fakebank", cfg, state, pl, interactive=False)
    assert st["failed"] == 1 and not server.documents

    # "Log in": visiting /login sets the session cookie in the saved profile.
    with browser_page(cfg, "fakebank", headless=True) as page:
        page.goto(server.url + "/login")

    st = sync_institution("fakebank", cfg, state, pl, interactive=False)
    assert st["found"] == 3, st             # jan, feb, mar; tax form and privacy skipped
    assert st["uploaded"] == 3, st
    titles = sorted(d["title"] for d in server.documents)
    assert titles == ["Fake Bank statement 2026-01 (…1234)",
                      "Fake Bank statement 2026-02 (…1234)",
                      "Fake Bank statement 2026-03 (…1234)"]
    assert {d["created"] for d in server.documents} == {"2026-01-31", "2026-02-28", "2026-03-01"}

    # Second run: nothing new.
    st = sync_institution("fakebank", cfg, state, pl, interactive=False)
    assert st["uploaded"] == 0 and len(server.documents) == 3

    # Lost local state: Paperless checksum check still prevents duplicates.
    os.remove(cfg.state_db)
    st = sync_institution("fakebank", cfg, State(cfg.state_db), pl, interactive=False)
    assert st["duplicates"] == 3 and len(server.documents) == 3


@pytest.mark.skipif(not CHROME and not os.environ.get("E2E"), reason="no chromium")
def test_tax_and_disclosures(server, tmp_path):
    institutions.INSTITUTIONS["fakebank"] = Institution(
        slug="fakebank", name="Fake Bank",
        login_url=server.url + "/login", statements_url=server.url + "/statements")
    cfg = Config(home=tmp_path, headless=True, browser_channel=None, browser_executable=CHROME,
                 paperless=PaperlessConfig(url=server.url, token="testtoken"),
                 login_timeout_seconds=5, document_kinds=["tax", "disclosure"])
    with browser_page(cfg, "fakebank", headless=True) as page:
        page.goto(server.url + "/login")
    state = State(cfg.state_db)
    st = sync_institution("fakebank", cfg, state, Paperless(cfg.paperless), interactive=False)
    # 1099 + privacy notice PDF uploaded; "notice of changes" is a web page: skipped, not a failure.
    assert st["uploaded"] == 2 and st["skipped"] == 1 and st["failed"] == 0, st
    docs = {d["title"]: d for d in server.documents}
    assert set(docs) == {"Fake Bank Form 1099-B 2025", "Fake Bank disclosure: Annual privacy notice Dec 1, 2025"}
    types = {o["id"]: o["name"] for o in server.objects["document_types"]}
    tags = {str(o["id"]): o["name"] for o in server.objects["tags"]}
    tax = docs["Fake Bank Form 1099-B 2025"]
    assert types[int(tax["document_type"])] == "Tax Form"
    assert {tags[t] for t in tax["tags"]} == {"auto-imported", "tax"}
    assert "created" not in tax
    # Statements were not touched.
    assert not any("statement" in t for t in docs)
    # Re-run: nothing new, skipped page not retried.
    st = sync_institution("fakebank", cfg, state, Paperless(cfg.paperless), interactive=False)
    assert st["uploaded"] == 0 and st["skipped"] == 0 and len(server.documents) == 2

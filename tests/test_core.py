from datetime import date
from pathlib import Path

import pytest

from statement_sync.config import Config, PaperlessConfig, load_config
from statement_sync.institutions.base import classify, parse_date, tax_form_name, tax_year
from statement_sync.paperless import Paperless, file_hashes


@pytest.mark.parametrize("text,expected", [
    ("Statement for January 31, 2026", date(2026, 1, 31)),
    ("Period 01/01/2026 - 01/31/2026", date(2026, 1, 31)),
    ("Dec 2025 statement", date(2025, 12, 1)),
    ("2025-11-30.pdf", date(2025, 11, 30)),
    ("Sept. 30, 2025", date(2025, 9, 30)),
    ("no date here", None),
])
def test_parse_date(text, expected):
    assert parse_date(text) == expected


def test_config_refuses_secrets(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("paperless:\n  token: abc\n")
    with pytest.raises(ValueError):
        load_config(p)
    p.write_text("institutions:\n  schwab:\n    password: x\n")
    with pytest.raises(ValueError):
        load_config(p)


def test_upload_and_dedupe(server, tmp_path):
    pl = Paperless(PaperlessConfig(url=server.url, token="testtoken"))
    f = tmp_path / "s.pdf"
    f.write_bytes(b"%PDF-1.4 hello %%EOF")
    _, md5 = file_hashes(f)
    assert not pl.exists_by_md5(md5)
    task = pl.upload(f, title="Schwab statement 2026-01", correspondent="Charles Schwab",
                     tags=["statement", "statement", "auto-imported"], created=date(2026, 1, 31))
    assert task == "task-1"
    assert pl.exists_by_md5(md5)
    doc = server.documents[0]
    assert doc["title"] == "Schwab statement 2026-01"
    assert doc["created"] == "2026-01-31"
    assert len(doc["tags"]) == 2
    # second upload reuses existing correspondent/tags
    pl2 = Paperless(PaperlessConfig(url=server.url, token="testtoken"))
    pl2.upload(f, title="x", correspondent="charles schwab", tags=["statement"])
    assert len(server.objects["correspondents"]) == 1
    assert len(server.objects["tags"]) == 2


@pytest.mark.parametrize("text,kind", [
    ("Brokerage ...1234 January 31, 2026 PDF", "statement"),
    ("2025 Form 1099-B Composite", "tax"),
    ("IRA Form 5498 2025", "tax"),
    ("Year-end tax summary", "tax"),
    ("Trade confirmation 03/02/2026", "confirmation"),
    ("Annual privacy notice", "disclosure"),
    ("Fund prospectus", "disclosure"),
    ("Client agreement update", "disclosure"),
])
def test_classify(text, kind):
    assert classify(text) == kind


def test_tax_helpers():
    assert tax_form_name("2025 Form 1099-b Tax document") == "1099-B"
    assert tax_year("2025 Form 1099-B, issued Feb 14, 2026") == 2025
    assert tax_year("no year") is None


def test_kinds_config(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("document_kinds: [statement, tax]\ninstitutions:\n  schwab:\n    document_kinds: [tax]\n  citi: {}\n")
    cfg = load_config(p)
    assert cfg.kinds_for("schwab") == ["tax"]
    assert cfg.kinds_for("citi") == ["statement", "tax"]
    p.write_text("document_kinds: [taxes]\n")
    with pytest.raises(ValueError):
        load_config(p)

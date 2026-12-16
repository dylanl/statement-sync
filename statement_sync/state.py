"""Local record of what has already been downloaded and uploaded."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS statements (
    institution   TEXT NOT NULL,
    statement_key TEXT NOT NULL,
    sha256        TEXT,
    md5           TEXT,
    path          TEXT,
    uploaded      INTEGER NOT NULL DEFAULT 0,
    paperless_ref TEXT,
    created_at    REAL NOT NULL,
    PRIMARY KEY (institution, statement_key)
);
CREATE INDEX IF NOT EXISTS idx_statements_sha ON statements(sha256);
"""


class State:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)

    def seen_key(self, institution: str, key: str) -> bool:
        row = self.db.execute(
            "SELECT uploaded FROM statements WHERE institution=? AND statement_key=?",
            (institution, key),
        ).fetchone()
        return bool(row and row[0])

    def seen_hash(self, sha256: str) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM statements WHERE sha256=? AND uploaded=1", (sha256,)
        ).fetchone()
        return row is not None

    def record(self, institution, key, sha256, md5, path, uploaded, ref=None):
        self.db.execute(
            """INSERT INTO statements VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(institution, statement_key) DO UPDATE SET
                 sha256=excluded.sha256, md5=excluded.md5, path=excluded.path,
                 uploaded=excluded.uploaded, paperless_ref=excluded.paperless_ref""",
            (institution, key, sha256, md5, str(path), int(uploaded), ref, time.time()),
        )
        self.db.commit()

    def pending_uploads(self):
        return self.db.execute(
            "SELECT institution, statement_key, path FROM statements WHERE uploaded=0"
        ).fetchall()

"""Paperless-ngx client: upload documents, look up/create tags and correspondents,
and check for duplicates by checksum."""
from __future__ import annotations

import hashlib
import shutil
from datetime import date
from pathlib import Path

import requests

from .config import PaperlessConfig


def file_hashes(path: Path) -> tuple[str, str]:
    sha, md5 = hashlib.sha256(), hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            sha.update(chunk)
            md5.update(chunk)
    return sha.hexdigest(), md5.hexdigest()


class PaperlessError(RuntimeError):
    pass


class Paperless:
    def __init__(self, cfg: PaperlessConfig, session: requests.Session | None = None):
        self.cfg = cfg
        self.s = session or requests.Session()
        self.s.verify = cfg.verify_tls
        if cfg.mode == "api":
            if not cfg.token:
                raise PaperlessError(
                    "No Paperless API token. Set PAPERLESS_TOKEN or run "
                    "`statement-sync set-secret paperless:token`."
                )
            self.s.headers["Authorization"] = f"Token {cfg.token}"
        self.s.headers["Accept"] = "application/json; version=5"
        self._cache: dict[tuple[str, str], int] = {}

    # --- lookups -------------------------------------------------------
    def _api(self, method: str, path: str, **kw) -> requests.Response:
        r = self.s.request(method, f"{self.cfg.url}/api/{path.lstrip('/')}", timeout=60, **kw)
        if r.status_code >= 400:
            raise PaperlessError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        return r

    def ping(self) -> None:
        self._api("GET", "documents/", params={"page_size": 1})

    def _get_or_create(self, endpoint: str, name: str) -> int:
        key = (endpoint, name.lower())
        if key in self._cache:
            return self._cache[key]
        r = self._api("GET", f"{endpoint}/", params={"name__iexact": name})
        results = r.json().get("results", [])
        if results:
            obj_id = results[0]["id"]
        else:
            obj_id = self._api(
                "POST", f"{endpoint}/", json={"name": name, "matching_algorithm": 0}
            ).json()["id"]
        self._cache[key] = obj_id
        return obj_id

    def correspondent_id(self, name: str) -> int:
        return self._get_or_create("correspondents", name)

    def tag_id(self, name: str) -> int:
        return self._get_or_create("tags", name)

    def document_type_id(self, name: str) -> int:
        return self._get_or_create("document_types", name)

    def exists_by_md5(self, md5: str) -> bool:
        """Paperless stores the MD5 of each original file as `checksum`."""
        r = self._api("GET", "documents/", params={"checksum__iexact": md5, "page_size": 1})
        return r.json().get("count", 0) > 0

    # --- upload --------------------------------------------------------
    def upload(
        self,
        path: Path,
        *,
        title: str,
        correspondent: str,
        tags: list[str],
        created: date | None = None,
        document_type: str | None = None,
    ) -> str:
        """Upload a file. Returns the Paperless task id (or the consume path)."""
        if self.cfg.mode == "consume_dir":
            if not self.cfg.consume_dir:
                raise PaperlessError("paperless.mode is consume_dir but consume_dir is not set")
            dest_dir = Path(self.cfg.consume_dir).expanduser()
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / path.name
            shutil.copy2(path, dest)
            return str(dest)

        data: list[tuple[str, str]] = [
            ("title", title),
            ("correspondent", str(self.correspondent_id(correspondent))),
        ]
        for t in dict.fromkeys(tags):  # de-dup, keep order
            data.append(("tags", str(self.tag_id(t))))
        if document_type:
            data.append(("document_type", str(self.document_type_id(document_type))))
        if created:
            data.append(("created", created.isoformat()))
        with open(path, "rb") as f:
            r = self._api(
                "POST",
                "documents/post_document/",
                data=data,
                files={"document": (path.name, f, "application/pdf")},
            )
        return r.text.strip().strip('"')

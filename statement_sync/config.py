"""Load settings from config.yaml plus environment variables.

Secrets are never stored in the YAML file. The Paperless token comes from the
PAPERLESS_TOKEN environment variable or the OS keyring; bank passwords (only
needed if you turn on autofill) come from the OS keyring or environment.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_HOME = Path(os.environ.get("STATEMENT_SYNC_HOME", Path.home() / ".statement-sync"))
KEYRING_SERVICE = "statement-sync"


@dataclass
class PaperlessConfig:
    url: str = "http://localhost:8000"
    token: str | None = None
    # "api" uploads through the REST API. "consume_dir" copies files into
    # Paperless's consume folder instead (no token needed).
    mode: str = "api"
    consume_dir: str | None = None
    document_type: str | None = "Statement"
    tags: list[str] = field(default_factory=lambda: ["statement", "auto-imported"])
    verify_tls: bool = True


@dataclass
class InstitutionOverride:
    enabled: bool = True
    statements_url: str | None = None
    statement_link_selector: str | None = None
    correspondent: str | None = None
    tags: list[str] = field(default_factory=list)
    autofill_login: bool = False
    max_new_per_run: int = 50


@dataclass
class Config:
    home: Path = DEFAULT_HOME
    paperless: PaperlessConfig = field(default_factory=PaperlessConfig)
    institutions: dict[str, InstitutionOverride] = field(default_factory=dict)
    # Use the real Chrome install ("chrome") rather than Playwright's bundled
    # Chromium: banks are much less likely to flag it as a bot.
    browser_channel: str | None = "chrome"
    browser_executable: str | None = None
    headless: bool = False
    login_timeout_seconds: int = 300

    @property
    def profiles_dir(self) -> Path:
        return self.home / "profiles"

    @property
    def downloads_dir(self) -> Path:
        return self.home / "statements"

    @property
    def debug_dir(self) -> Path:
        return self.home / "debug"

    @property
    def state_db(self) -> Path:
        return self.home / "state.sqlite3"


def _get_secret(name: str, env_var: str) -> str | None:
    value = os.environ.get(env_var)
    if value:
        return value
    try:
        import keyring

        return keyring.get_password(KEYRING_SERVICE, name)
    except Exception:
        return None


def get_bank_credentials(slug: str) -> tuple[str | None, str | None]:
    """Username/password for optional login autofill. Env vars win over keyring."""
    prefix = f"STATEMENT_SYNC_{slug.upper()}"
    user = _get_secret(f"{slug}:username", f"{prefix}_USERNAME")
    pw = _get_secret(f"{slug}:password", f"{prefix}_PASSWORD")
    return user, pw


def load_config(path: str | Path | None) -> Config:
    raw: dict[str, Any] = {}
    if path and Path(path).exists():
        raw = yaml.safe_load(Path(path).read_text()) or {}

    cfg = Config()
    if "home" in raw:
        cfg.home = Path(os.path.expanduser(raw["home"]))
    for key in ("browser_channel", "browser_executable", "headless", "login_timeout_seconds"):
        if key in raw:
            setattr(cfg, key, raw[key])

    p = raw.get("paperless", {}) or {}
    if "token" in p:
        raise ValueError(
            "Don't put the Paperless token in config.yaml. Set PAPERLESS_TOKEN "
            "or run: statement-sync set-secret paperless:token"
        )
    cfg.paperless = PaperlessConfig(**{k: v for k, v in p.items()})
    cfg.paperless.url = os.environ.get("PAPERLESS_URL", cfg.paperless.url).rstrip("/")
    cfg.paperless.token = _get_secret("paperless:token", "PAPERLESS_TOKEN")

    for slug, override in (raw.get("institutions") or {}).items():
        override = override or {}
        if "password" in override or "username" in override:
            raise ValueError(
                f"Don't put credentials for {slug} in config.yaml. Use "
                f"statement-sync set-secret {slug}:username / {slug}:password"
            )
        cfg.institutions[slug] = InstitutionOverride(**override)
    return cfg

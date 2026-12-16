# statement-sync

Downloads statements from your bank and brokerage websites and files them in
Paperless-ngx, tagged and assigned a correspondent per institution, without
importing the same statement twice.

## How it works

- **Real browser, your logins.** Each institution gets its own saved Chrome
  profile under `~/.statement-sync/profiles/`. You log in (and do MFA) by hand
  the first time; later runs reuse that session for as long as the bank allows.
- **Finds documents generically.** On each page it looks for links or buttons
  that look like document PDFs, sorts them into kinds (statements, tax forms,
  trade confirmations, disclosures), and handles direct links, browser
  downloads and PDFs opened in a new tab.
- **Uploads to Paperless** via `POST /api/documents/post_document/` with title
  (e.g. `Charles Schwab statement 2026-01 (…1234)` or `Charles Schwab Form 1099-B 2025`),
  correspondent, tags, a document type per kind (Statement, Tax Form, Trade
  Confirmation, Disclosure) and the statement date. Correspondents and tags are
  created if missing. Or set `mode: consume_dir` to drop files in the consume folder.
- **No duplicates.** A local SQLite db remembers each statement, and before
  uploading it checks Paperless for a document with the same MD5 checksum.
  Every PDF is also kept in `~/.statement-sync/statements/<bank>/`.

## Status of each institution

The framework is tested end to end against a fake bank site and fake Paperless.
**The bank URLs are best guesses and none are verified yet** (`statement-sync list`
shows notes). Expect to tune each site once with `discover` below. Smith Barney
(now Morgan Stanley), Charter Oak and Capital One need you to point
`statements_url` at the right page.

## Setup (macOS / Linux)

```bash
cd statement-sync
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
playwright install chromium        # fallback; Google Chrome is used if installed
cp config.example.yaml config.yaml
statement-sync set-secret paperless:token   # token from Paperless: profile > API auth token
statement-sync check-paperless
```

## First run per institution

```bash
statement-sync login schwab      # browser opens; log in, tick "remember this device"
statement-sync discover schwab   # lists every document it finds, with its kind
```

If `discover` finds nothing or the wrong things, navigate to the real statements
page in that window, copy the URL into `config.yaml` as `statements_url`, and if
needed add a `statement_link_selector`. The page HTML and a screenshot are saved
in `~/.statement-sync/debug/<bank>/` to help.

## Choosing what to download

Statements only by default. To also get tax forms and disclosures, set
`document_kinds: [statement, tax, disclosure]` in `config.yaml` (globally or per
institution), or pass `--kinds` for one run:

```bash
statement-sync sync --kinds tax            # e.g. every February for 1099s
statement-sync sync schwab --kinds statement,tax,disclosure
```

Kinds are guessed from the link text (1099, 5498, W-2, "tax" → tax; prospectus,
privacy notice, agreement, disclosure → disclosure; trade confirmation →
confirmation; anything else → statement). Tax forms and disclosures often live on
a different page from statements (e.g. a "Tax documents" tab): point
`statements_url` at a page that lists everything, or tell me and I'll add a
second page per bank. Disclosure links that turn out to be ordinary web pages
are skipped, not counted as failures.

## Syncing

```bash
statement-sync sync --dry-run          # show what would be downloaded
statement-sync sync                    # all institutions in config.yaml
statement-sync sync schwab fidelity    # just these
statement-sync sync --no-upload        # download only
statement-sync retry-uploads           # upload anything that downloaded but failed to upload
```

For a schedule (cron / launchd), use `statement-sync sync --unattended`: it skips
any site whose session has expired and tells you to run `login` for it, instead
of waiting. Most banks expire sessions within hours to days, so expect to log in
again from time to time. Optional `autofill_login: true` fills your username and
password from the keyring; MFA is always left to you.

## Security notes

- Passwords and the Paperless token never go in `config.yaml` (it refuses to
  load if you try). They come from env vars or the OS keyring.
- `~/.statement-sync/profiles/` holds live bank sessions. Treat it like a
  password: keep it on an encrypted disk, and don't sync it to the cloud.

## Tests

```bash
pip install -e '.[test]' && pytest
```

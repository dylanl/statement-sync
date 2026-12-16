"""Registry of supported institutions.

IMPORTANT: every URL below is a best guess and is marked verified=False. Bank
sites move pages around often. Run `statement-sync discover <slug>` after
logging in to check what the tool finds, and override `statements_url` or
`statement_link_selector` in config.yaml without touching code.
"""
from __future__ import annotations

from .base import Institution

INSTITUTIONS: dict[str, Institution] = {
    i.slug: i
    for i in [
        Institution(
            slug="betterment",
            name="Betterment",
            login_url="https://wwws.betterment.com/app/login",
            statements_url="https://wwws.betterment.com/app/documents",
            notes="Guess: Documents page lists monthly/quarterly statements.",
        ),
        Institution(
            slug="wealthfront",
            name="Wealthfront",
            login_url="https://www.wealthfront.com/login",
            statements_url="https://www.wealthfront.com/documents",
            notes="Guess: Documents section, statements filter.",
        ),
        Institution(
            slug="schwab",
            name="Charles Schwab",
            login_url="https://client.schwab.com/Areas/Access/Login",
            statements_url="https://client.schwab.com/app/accounts/statements/",
            notes="Guess: Statements & Reports page. May need an account/date-range pick.",
        ),
        Institution(
            slug="fidelity",
            name="Fidelity",
            login_url="https://digital.fidelity.com/prgw/digital/login/full-page",
            statements_url="https://digital.fidelity.com/ftgw/digital/portfolio/documents/dochub",
            notes="Guess: Documents hub. Statements tab may need a click.",
        ),
        Institution(
            slug="smith_barney",
            name="Morgan Stanley (Smith Barney)",
            correspondent="Morgan Stanley",
            login_url="https://login.morganstanleyclientserv.com/",
            statements_url="https://www.morganstanleyclientserv.com/",
            notes="Smith Barney accounts are now Morgan Stanley Online. Statements page URL unknown: "
            "set statements_url in config after finding it.",
        ),
        Institution(
            slug="vanguard",
            name="Vanguard",
            login_url="https://logon.vanguard.com/logon",
            statements_url="https://statements.web.vanguard.com/",
            notes="Guess: Statements page under Documents.",
        ),
        Institution(
            slug="charter_oak",
            name="Charter Oak Federal Credit Union",
            login_url="https://charteroak.org/ebanking",
            statements_url="https://charteroak.org/ebanking",
            notes="Charter Oak Federal Credit Union (Waterford, CT), confirmed. Online banking runs on a "
            "separate platform; set statements_url to its eStatements page after logging in.",
        ),
        Institution(
            slug="coinbase",
            name="Coinbase",
            login_url="https://login.coinbase.com/signin",
            statements_url="https://accounts.coinbase.com/statements",
            notes="Guess. Coinbase statements may need to be generated per period before download.",
        ),
        Institution(
            slug="capital_one",
            name="Capital One",
            login_url="https://verified.capitalone.com/auth/signin",
            statements_url="https://myaccounts.capitalone.com/",
            notes="Statements live under each card's page (View Statements). Needs a per-account click; "
            "set statements_url to that page once known.",
        ),
        Institution(
            slug="citi",
            name="Citibank",
            correspondent="Citi",
            login_url="https://online.citi.com/US/login.do",
            statements_url="https://online.citi.com/US/ag/accounts/statements",
            notes="Guess: Statements & Documents page.",
        ),
    ]
}


def get(slug: str) -> Institution:
    try:
        return INSTITUTIONS[slug]
    except KeyError:
        raise SystemExit(f"Unknown institution {slug!r}. Known: {', '.join(INSTITUTIONS)}")

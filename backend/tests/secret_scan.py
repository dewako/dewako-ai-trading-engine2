"""Shared by the evidence tests: fake secrets, the forms a validator or an exchange might turn them into, and a scan of every table
and of captured logs for any fragment of any form. Every fake secret contains FAKE (the repository's secret-scan stopword)."""
import base64
import codecs
import json
import urllib.parse

API_KEY = "FAKE-apikey-AKIA0000EXAMPLE9"
SECRET = "FAKE-secret-sk_live_FAKE51HxQpLEAK"     # FAKE inside the part a Stripe-key rule matches
SIGNATURE = "FAKE-signature-9f8e7d6c5b4a3210"
TOKEN = "FAKE-token-eyJhbGciOiJIUzI1NiJ9"
PASSWORD = "FAKE-password-hunter2hunter2"
NUMERIC = 987654321123456                                  # a non-string value that must not appear either
SECRETS = (API_KEY, SECRET, SIGNATURE, TOKEN, PASSWORD, str(NUMERIC))


def variants(s: str) -> set:
    """The secret, and what a validator or adapter might make of it before writing it into a message."""
    b = s.encode()
    return {s, s.upper(), s.lower(), s[::-1], codecs.encode(s, "rot13"), base64.b64encode(b).decode(), base64.urlsafe_b64encode(b).decode(),
            base64.b32encode(b).decode(), b.hex(), b.hex().upper(), urllib.parse.quote(s, safe=""), json.dumps(s), repr(b), " ".join(s),
            "-".join(s), ",".join(s)}


def tail(s: str) -> str:
    """The random part of a fake secret (after 'FAKE-<label>-'): the label words themselves (secret, password, ...) are ordinary text."""
    return s.split("-", 2)[2] if s.startswith("FAKE-") else s


def _fragments(form: str, size: int) -> set:
    return {form[i:i + size] for i in range(max(1, len(form) - size + 1))}


# Any 8 characters of any form of the random part, or any 10 characters of the whole secret that reach into it: a partial or
# truncated copy is a leak too.
_FORMS = {s: set().union(*(_fragments(v.strip("\"'"), 8) for v in variants(tail(s)))) for s in SECRETS}
_PLAIN = {s: {f for f in _fragments(s, 10) if len(f) - len(s) + len(tail(s)) >= 4 or f in _fragments(tail(s), 10)} for s in SECRETS}


def leaked(text: str) -> list:
    """Which secrets have any fragment, in any form, in `text`."""
    return [s for s in SECRETS if any(f in text for f in _PLAIN[s] | _FORMS[s] if len(set(f) - {" ", "-", ","}) > 3)]


def stored_text(db) -> str:
    """Every value in every table of the database."""
    with db.read() as c:
        if db.is_pg:
            tables = [r[0] for r in c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() "
                                              "AND table_type = 'BASE TABLE'")]
        else:
            tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        out = []
        for t in tables:
            out += [str(v) for r in c.execute(f'SELECT * FROM "{t}"') for v in tuple(r) if v is not None]
    assert len(tables) > 20
    return "\n".join(out)

"""Shared by the evidence tests: fake secrets, the forms a validator or an exchange might turn them into, and a scan of every table
and of captured logs for any fragment of any form. Every fake secret contains FAKE (the repository's secret-scan stopword)."""
import base64
import codecs
import json
import urllib.parse

API_KEY = "FAKE-apikey-AKIA0000EXAMPLE9"
SECRET = "FAKE-secret-sk_live_FAKEq7Rm3TzWvN"     # FAKE inside the part a Stripe-key rule matches
SIGNATURE = "FAKE-signature-3c1a5e7b2d4f6a80"
TOKEN = "FAKE-token-eyJhbGciOiJIUzI1NiJ9"
PASSWORD = "FAKE-password-hunter2hunter2"
NUMERIC = 987654321123456                                  # a non-string value that must not appear either
SECRETS = (API_KEY, SECRET, SIGNATURE, TOKEN, PASSWORD, str(NUMERIC))
# Reports name a secret by this label, never by any part of its value
LABELS = {API_KEY: "API_KEY", SECRET: "SECRET", SIGNATURE: "SIGNATURE", TOKEN: "TOKEN", PASSWORD: "PASSWORD", str(NUMERIC): "NUMERIC"}


def named_variants(s: str) -> dict:
    """The secret, and what a validator or adapter might make of it before writing it into a message, by form name."""
    b = s.encode()
    return {"plain": s, "upper": s.upper(), "lower": s.lower(), "reversed": s[::-1], "rot13": codecs.encode(s, "rot13"),
            "base64": base64.b64encode(b).decode(), "base64url": base64.urlsafe_b64encode(b).decode(), "base32": base64.b32encode(b).decode(),
            "hex": b.hex(), "HEX": b.hex().upper(), "url": urllib.parse.quote(s, safe=""), "json": json.dumps(s), "bytes-repr": repr(b),
            "spaced": " ".join(s), "dashed": "-".join(s), "commas": ",".join(s)}


def variants(s: str) -> set:
    return set(named_variants(s).values())


def tail(s: str) -> str:
    """The random part of a fake secret (after 'FAKE-<label>-'): the label words themselves (secret, password, ...) are ordinary text."""
    return s.split("-", 2)[2] if s.startswith("FAKE-") else s


def _fragments(form: str, size: int) -> set:
    return {form[i:i + size] for i in range(max(1, len(form) - size + 1))}


# Any 8 characters of any form of the random part, or any 10 characters of the whole secret that reach into it: a partial or
# truncated copy is a leak too. EXCEPT fragments made only of hex digits (digits-only included): those must be at least
# HEX_FRAGMENT characters. The database holds thousands of random hex characters (audit hashes, event and correlation ids), and an
# 8-character hex fragment matched one of them by chance about 2 times in 10,000 database scans (measured: 3,361 hex windows
# against 277 hex fragments), which is how a docker CI job failed once on 14 Dec and passed on re-run. 12 characters puts that at
# about 3 in a billion. The cost: a partial hex- or digit-encoded copy shorter than 12 characters is not detected.
HEX_FRAGMENT = 12
_HEX = set("0123456789abcdefABCDEF")


def _scan_fragments(form: str, size: int) -> set:
    return {f for f in _fragments(form, size) if not set(f) <= _HEX} | {f for f in _fragments(form, max(size, HEX_FRAGMENT)) if set(f) <= _HEX}


_FORMS = {s: set().union(*(_scan_fragments(v.strip("\"'"), 8) for v in variants(tail(s)))) for s in SECRETS}
_PLAIN = {s: {f for f in _scan_fragments(s, 10) if len(f) - len(s) + len(tail(s)) >= 4 or f in _fragments(tail(s), len(f))} for s in SECRETS}
# which form each fragment comes from (reports give the form's name, not the fragment)
# A fragment can occur in several forms: the first form in named_variants() order wins, and plain before all
_FORM_OF = {s: {**{f: name for name, v in reversed(list(named_variants(tail(s)).items())) for f in _scan_fragments(v.strip("\"'"), 8)},
                **{f: "plain" for f in _PLAIN[s]}} for s in SECRETS}


class ScanText(str):
    """Text gathered from the database, with where each value came from: (start, end, table, column, row number)."""
    spans: list = []


def _where(text: str, i: int) -> str:
    for start, end, table, column, row in getattr(text, "spans", ()):
        if start <= i < end:
            return f"{table}.{column}, row {row}"
    return f"offset {i}"


def leaked(text: str) -> list:
    """For each secret with any fragment, in any form, in `text`: the secret's LABEL, the form, the length of the match and where it
    is (table.column and row for database text, else the offset). Never the fragment or any text around it, so a report is safe to
    print. Empty when nothing matched."""
    out = []
    for s in SECRETS:
        hits = [(text.index(f), -len(f), f) for f in _PLAIN[s] | _FORMS[s] if len(set(f) - {" ", "-", ","}) > 3 and f in text]
        if hits:
            i, _, f = min(hits)                 # the earliest match, and of those the longest
            out.append(f"{LABELS[s]} ({_FORM_OF[s].get(f, 'plain')} form, {len(f)} chars) at {_where(text, i)}")
    return out


def stored_text(db) -> str:
    """Every value in every table of the database."""
    with db.read() as c:
        if db.is_pg:
            tables = [r[0] for r in c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() "
                                              "AND table_type = 'BASE TABLE'")]
        else:
            tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        parts, spans, pos = [], [], 0
        for t in sorted(tables):
            for n, r in enumerate(c.execute(f'SELECT * FROM "{t}"'), 1):
                for col, v in dict(r).items():
                    if v is not None:
                        v = str(v)
                        spans.append((pos, pos + len(v), t, col, n))
                        parts.append(v)
                        pos += len(v) + 1
    assert len(tables) > 20
    text = ScanText("\n".join(parts))
    text.spans = spans
    return text

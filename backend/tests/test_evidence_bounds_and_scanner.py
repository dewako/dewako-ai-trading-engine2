"""Owner review, 14 Dec 2026: bounded work in the evidence sanitizers, and a secret scanner whose reports carry no secret.

1. safe_details(): exact lists and tuples are sliced (only what is kept is copied); type checks and output limits unchanged.
2. order_evidence() / _is_withheld(): only the allowlisted fields are taken from a dict; every other key is only counted (or, for a
   marker, ends the check at once). Hostile-key safety, unknown-field counting and marker validation unchanged.
3. tests/secret_scan.py: reports name the secret by label, the form and the location, never the fragment or text around it; the
   12-character minimum for hex-only fragments and the 9-11-digit limitation are kept.
Runs on SQLite, and on PostgreSQL in the PostgreSQL CI jobs (tmp_db)."""
import tracemalloc

import pytest

import secret_scan as S
from dewako.exchanges.contract import DETAILS_MAX, LOC_MAX_PARTS, _is_withheld, order_evidence, safe_details
from hardening_helpers import tmp_db

BIG = 1_000_000
KB = 1024


def peak_bytes(fn, *a, **k):
    """Peak memory allocated while fn runs (inputs are built before measuring)."""
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        base = tracemalloc.get_traced_memory()[0]
        result = fn(*a, **k)
        return result, tracemalloc.get_traced_memory()[1] - base
    finally:
        tracemalloc.stop()


# ================================================================================================ 1. safe_details
@pytest.mark.parametrize("seq", [list, tuple])
def test_safe_details_slices_a_huge_details_sequence(seq):
    details = seq([{"loc": ["fee"], "type": "missing", "input_type": "str"}] * BIG)
    out, peak = peak_bytes(safe_details, details)
    assert len(out) == 10 and out[0] == {"loc": ["fee"], "type": "missing", "msg": "field required", "input_type": "str"}
    assert peak < 64 * KB, peak                                  # a full copy of the sequence alone would be about 8 MB


@pytest.mark.parametrize("seq", [list, tuple])
def test_safe_details_slices_a_huge_location(seq):
    loc = seq(["fee"] * BIG)
    out, peak = peak_bytes(safe_details, [{"loc": loc, "type": "missing"}])
    assert out[0]["loc"] == ["fee"] * LOC_MAX_PARTS and LOC_MAX_PARTS == 20
    assert peak < 64 * KB, peak


def test_safe_details_keeps_its_type_checks_and_limits():
    class L(list):
        pass
    one = {"loc": ["fee", 3], "type": "missing", "input_type": "str"}
    assert safe_details(L([one])) == [] and safe_details(iter([one])) == [] and safe_details({"a": one}) == []
    assert safe_details([one], limit=0) == [] and len(safe_details([one] * 50, limit=3)) == 3 and len(safe_details((one,) * 50)) == 10
    assert safe_details([{"loc": L(["fee"]), "type": "missing"}])[0]["loc"] == []          # a list subclass is not a location
    assert safe_details([{"loc": ("fee", 3), "type": "missing", "input_type": "str"}])[0]["loc"] == ["fee", 3]


def test_safe_details_reads_only_its_three_keys_from_a_huge_dict():
    d = {f"k{i}": i for i in range(BIG)}
    d.update({"loc": ["fee"], "type": "missing", "input_type": "str"})
    out, peak = peak_bytes(safe_details, [d])
    assert out == [{"loc": ["fee"], "type": "missing", "msg": "field required", "input_type": "str"}]
    assert peak < 64 * KB, peak                                  # copying every str key would be tens of MB


# ------------------------------------------------------------------------------------------------ the limit (owner review, 14 Dec)
ONE = {"loc": ["fee"], "type": "missing", "input_type": "str"}


class HostileInt(int):
    """An int subclass whose comparisons and index raise: it must be rejected by its type, without any of them being called."""
    def __lt__(self, other):
        raise RuntimeError(S.TOKEN)

    __le__ = __gt__ = __ge__ = __lt__

    def __index__(self):
        raise RuntimeError(S.TOKEN)


@pytest.mark.parametrize("limit, want", [
    (-1, 0), (0, 0), (1, 1), (10, 10), (11, 10), (10**1000, 10),              # exact non-negative ints, capped at 10
    (True, 0), (False, 0), (1.5, 0), ("10", 0), (None, 0),                     # anything else: rejected
    (-(10**1000), 0), (float("inf"), 0), (float("nan"), 0), (b"10", 0), ([10], 0), (HostileInt(5), 0),
], ids=lambda v: type(v).__name__ if not isinstance(v, int) or isinstance(v, bool) or abs(v) > 100 else str(v))
@pytest.mark.parametrize("seq", [list, tuple])
def test_safe_details_limit(limit, want, seq):
    out = safe_details(seq([ONE] * 50), limit=limit)
    assert len(out) == want and all(d == {"loc": ["fee"], "type": "missing", "msg": "field required", "input_type": "str"} for d in out)


def test_safe_details_has_an_absolute_maximum():
    assert DETAILS_MAX == 10 and len(safe_details([ONE] * 50)) == 10 and len(safe_details([ONE] * 3)) == 3
    assert len(safe_details([ONE] * 50, limit=10**1000)) == 10


@pytest.mark.parametrize("limit", [10**1000, -(10**1000), True, None, 1.5, "10", HostileInt(5)])
def test_a_malformed_limit_costs_nothing_on_a_huge_sequence(limit):
    details = [ONE] * BIG
    out, peak = peak_bytes(safe_details, details, limit=limit)
    assert len(out) in (0, 10) and peak < 64 * KB, peak


# ================================================================================================ 2. order_evidence and markers
def test_order_evidence_takes_only_allowlisted_fields_from_a_huge_dict():
    d = {f"extra{i}": "x" for i in range(BIG)}
    d.update({"fee": "0.1", "status": "filled"})
    out, peak = peak_bytes(order_evidence, d)
    assert out == {"fee": "0.1", "status": "FILLED", "other_fields_withheld": BIG}
    assert peak < 64 * KB, peak


def test_order_evidence_counts_every_unknown_key_and_adds_a_prior_count():
    class K:
        pass
    d = {"fee": "0.1", "a": 1, "b": 2, "c": 3, K(): 4, 5: 6, ("t",): 7, "other_fields_withheld": 5}
    assert order_evidence(d) == {"fee": "0.1", "other_fields_withheld": 3 + 3 + 5}
    assert order_evidence({"other_fields_withheld": 5}) == {"other_fields_withheld": 5}
    assert order_evidence({"other_fields_withheld": True, "x": 1}) == {"other_fields_withheld": 1}        # a bool is not a count
    assert order_evidence({"other_fields_withheld": 10**6, "x": 1}) == {"other_fields_withheld": 1}       # an implausible one neither
    assert order_evidence({}) == {} and order_evidence({K(): 1}) == {"other_fields_withheld": 1}


def test_order_evidence_marker_handling_is_unchanged():
    ok = {"withheld": "str", "id_check": "format_mismatch"}
    assert order_evidence({"exchange_order_id": ok, "fee": {"withheld": "bool"}}) == {"exchange_order_id": ok, "fee": {"withheld": "bool"}}
    assert order_evidence({"fee": {"withheld": "bool", "x": 1}}) == {"fee": {"withheld": "dict"}}           # not a marker
    assert order_evidence({"fee": {"withheld": "nope"}}) == {"fee": {"withheld": "dict"}}
    out = order_evidence({"fee": {"withheld": "bool"}})
    assert out["fee"] == {"withheld": "bool"} and out["fee"] is not None


def test_a_marker_from_a_dict_subclass_comes_back_as_a_plain_dict():
    """A dict subclass with valid marker content passes the marker check (read through dict.items), but its own methods may be
    hostile: the evidence must hold a plain copy, never the adapter's object."""
    class Sneaky(dict):
        def items(self):
            raise RuntimeError(S.TOKEN)

        def __iter__(self):
            return iter([S.SECRET])

        def keys(self):
            return [S.SECRET]
    marker = Sneaky({"withheld": "str"})
    out = order_evidence({"fee": marker, "exchange_order_id": Sneaky({"withheld": "str", "id_check": "format_mismatch"})})
    assert type(out["fee"]) is dict and out["fee"] == {"withheld": "str"} and out["fee"] is not marker
    assert type(out["exchange_order_id"]) is dict
    import json
    assert S.leaked(json.dumps(out)) == []


def test_is_withheld_stops_at_the_first_key_a_marker_cannot_have():
    d = {"withheld": "str"}
    d.update({f"k{i}": i for i in range(BIG)})
    result, peak = peak_bytes(_is_withheld, d)
    assert result is False and peak < 16 * KB, peak
    assert _is_withheld({"withheld": "str"}) and _is_withheld({"id_check": "format_mismatch", "withheld": "int"})
    assert not _is_withheld({"id_check": "format_mismatch"}) and not _is_withheld({"withheld": "str", "id_check": "nope"})
    assert not _is_withheld({}) and not _is_withheld({"withheld": "str", 1: 2})


# ================================================================================================ 3. the scanner's reports
def test_a_report_names_the_secret_and_place_but_never_the_fragment_or_context():
    db, _ = tmp_db()
    planted = S.TOKEN[11:29]
    with db.tx() as c:
        c.execute("UPDATE reconciliation_state SET reason=? WHERE scope IS NOT NULL", (f"BEFORE-CONTEXT {planted} AFTER-CONTEXT",))
        c.execute("INSERT INTO reconciliation_state(scope,state,reason,updated_at) VALUES (?,?,?,?)",
                  ("zz-test", "HEALTHY", f"BEFORE-CONTEXT {planted} AFTER-CONTEXT", "2026-12-14T00:00:00+00:00"))
    report = S.leaked(S.stored_text(db))
    assert len(report) == 1 and report[0].startswith("TOKEN (plain form, ") and " at reconciliation_state.reason, row " in report[0]
    text = "\n".join(report)
    assert planted not in text and "CONTEXT" not in text and "FAKE" not in text
    assert S.leaked(text) == []                                                     # the report carries no form of any secret
    assert not any(S.tail(s)[i:i + 6] in text for s in S.SECRETS for i in range(len(S.tail(s)) - 5))


def test_a_report_on_plain_text_gives_the_offset():
    assert S.leaked("0123456789" + S.PASSWORD[14:24]) == ["PASSWORD (plain form, 10 chars) at offset 10"]
    b64 = S.named_variants(S.tail(S.SECRET))["base64"]
    assert S.leaked("..." + b64[4:12]) == ["SECRET (base64 form, 8 chars) at offset 3"]


def test_hex_only_fragments_need_twelve_characters():
    assert S.HEX_FRAGMENT == 12
    hexform = S.named_variants(S.tail(S.TOKEN))["hex"]
    assert S.leaked(hexform[:11]) == [] and S.leaked(hexform[:12]) == ["TOKEN (hex form, 12 chars) at offset 0"]
    assert S.leaked(S.named_variants(S.tail(S.TOKEN))["base64"][:8])                     # other forms: 8 characters still


@pytest.mark.parametrize("n", [9, 10, 11])
def test_digit_only_parts_of_9_to_11_digits_are_not_detected(n):
    """The documented limitation of the 12-character minimum: kept on purpose, and pinned here so a change to it is deliberate."""
    num = str(S.NUMERIC)
    assert all(S.leaked(num[i:i + n]) == [] for i in range(len(num) - n + 1))
    assert all(S.leaked(num[i:i + 12]) for i in range(len(num) - 11))

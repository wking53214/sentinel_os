"""docs/ledger_format_v1.md is what somebody writes a checker from, so what it says of each kind of row is what the
code hashes. The tables came from a checker written without this code; here the code is held to them."""
import hashlib
import json
import re
from pathlib import Path

import pytest

import canonical_fields as cf
import twin_custody as tc
from governance import authorized_by_attestation as att

DOC = (Path(__file__).resolve().parents[2] / "docs" / "ledger_format_v1.md").read_text()
KINDS = {m[0]: (re.findall(r"`([^`]+)`", m[1]), m[2]) for m in re.findall(r"^\| `(\w+)` \| (.+) \| (all|none) \|$", DOC, re.M)}
OPTIONAL = re.findall(r"`(\w+)`", re.search(r"each optional column that is filled: (.+?)\. Filled", DOC, re.S)[1])
OLD = re.findall(r"`(\w+)`", re.search(r"`legacy` included: (.+?) and `previous_hash`", DOC, re.S)[1])


def _row(kind):
    """Every column and every key holds its own name, so the source of each value shows."""
    def body(column):
        return {k.split(".")[1]: k for keys, _ in KINDS.values() for k in (x.split(" = ")[-1] for x in keys)
                if k.startswith(column + ".")}
    row = {c: c for c in tc.SHIPPED_COLUMNS}
    return {**row, "record_kind": kind, "data": {**body("data"), "other": 1}, "input_data": {**body("input_data"), "other": 1}}


def _as_written(kind):
    row, (keys, optional) = _row(kind), KINDS.get(kind, (OLD, "none"))
    out = {"previous_hash": "previous_hash", **({"record_kind": kind} if kind in KINDS else {})}
    for key, _, source in (k.partition(" = ") for k in keys):
        column, _, inner = (source or key).partition(".")
        out[key] = row[column][inner] if inner else row[column]
    if kind == "governance_decision":
        out["parameter_changed"] = True
    return {**out, **({c: c for c in OPTIONAL} if optional == "all" else {})}


@pytest.mark.parametrize("kind", [*KINDS, "legacy", "a kind nobody heard of"])
def test_each_kind_hashes_what_the_document_lists(kind):
    wanted = _as_written(kind)
    assert tc.canonical_form(_row(kind)) == wanted
    spaced = json.dumps(wanted, sort_keys=True, separators=(", ", ": "), ensure_ascii=True)
    assert tc.recompute_current_hash(_row(kind)) == hashlib.sha256(spaced.encode()).hexdigest()


def test_the_document_lists_every_kind_and_every_optional_column():
    known = {v for n, v in vars(cf).items() if n.endswith("RECORD_KIND") and isinstance(v, str)}
    assert len(known) > 10 and known - {"legacy"} <= set(KINDS) and len(KINDS) == 26
    assert OPTIONAL == list(cf.OPTIONAL_HASHED_FIELDS)


def test_the_kinds_that_need_a_name_are_those_listed():
    listed = set(re.findall(r"`(\w+)`", re.search(r"^\| `attestation_policy` \| row that .+?: (.+) \|$", DOC, re.M)[1]))
    found = {k for k in KINDS if tc.nameless_row({"record_kind": k, "authorized_by": None}, 1)}
    assert listed == found


def test_a_signature_is_made_as_the_document_says():
    import hmac
    key, compact = b"k" * 40, lambda v: json.dumps(v, sort_keys=True, separators=(",", ":")).encode()
    fp = hashlib.sha256(b"sentinel_os.authorized_by.keyid.v1\0" + key).hexdigest()[:16]
    named = {"authorized_by": "ann", "previous_hash": "p", "record_kind": "floor_policy"}
    by_name = hmac.new(key, b"sentinel_os.authorized_by.v1\0" + compact(named), hashlib.sha256).hexdigest()
    by_content = hmac.new(key, b"sentinel_os.authorized_by.v3\0" + compact({**named, "content_prehash": "c" * 64}),
                          hashlib.sha256).hexdigest()
    assert att.sign_authorized_by("ann", "p", "floor_policy", key, None) == f"abv2.{fp}.{by_name}"
    assert att.sign_authorized_by("ann", "p", "floor_policy", key, "c" * 64) == f"abv3.{fp}.{by_content}"

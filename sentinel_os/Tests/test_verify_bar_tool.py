"""tools/verify_bar.py: the witness's offline check of one counterparty's bar.

A signer service seals a real PostgreSQL ledger; its witness bundle and the
ledger, exported the way scripts/export_ledger.py writes it, are handed to
the tool with no database. Then the bundle and the export are altered the
ways an operator could alter them.

Run: pytest Tests/test_verify_bar_tool.py -q
"""
import copy
import importlib.util
import json
import os
import subprocess  # nosec B404 -- runs this repository's own tool with a fixed argument list
import sys

import psycopg2
import pytest

import bar_proofs as bpf
import twin_custody as tc
from governance import authorized_by_attestation as att
from governance.ledger_postgres import BAR_PINNED_KEYS_ENV
from Tests.conftest import PG_CONFIG as RAW_PG_CONFIG
from Tests.test_bar_signer import IDENTITY, R1, R2, ROSTER, _decide, _signer
from Tests.test_floor_policy import marked_ledger  # noqa: F401  (fixture)

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _module(name, *parts):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_REPO, *parts))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TOOL = os.path.join(_REPO, "tools", "verify_bar.py")
vb = _module("verify_bar", "tools", "verify_bar.py")
export_ledger = _module("export_ledger", "sentinel_os", "scripts", "export_ledger.py")


@pytest.fixture
def sealed(marked_ledger, tmp_path, monkeypatch):  # noqa: F811  (the imported fixture, wiped afterwards)
    """Three commitments and a quorum notice; one approval, one refusal it breaks."""
    monkeypatch.setenv(BAR_PINNED_KEYS_ENV, "{}")   # restored afterwards; _signer pins its keys
    signer = _signer(marked_ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    approved = _decide(marked_ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY, ROSTER)
    refused = _decide(marked_ledger, 2, {"x": 2, "y": 0}, "adverse")
    signer.commit(IDENTITY, ROSTER)
    terms = signer.prepare_notice(IDENTITY, "binding_precedent:acme/precedent:2.0", "tightening")
    signer.record_notice({"r1": bpf.sign(terms, R1[0]), "r2": bpf.sign(terms, R2[0])})
    signer.commit("binding_precedent:acme/precedent:2.0", ROSTER)
    conn = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
    try:
        export = json.loads(json.dumps(export_ledger.export_rows(conn), default=str))
    finally:
        conn.close()
    rows = sorted(export["rows"], key=lambda r: int(r["id"]))
    # Round 6, R6-5: the head anchor the ledger seals with its own attestation
    # key (the key its decision rows are signed with), and that key's fingerprint.
    key = att.attestation_key()
    keyfile = tmp_path / "keys.txt"
    keyfile.write_text(key.decode("utf-8") + "\n", encoding="utf-8")
    fingerprint = att.key_fingerprint(key)
    return {"signer": signer, "bundle": signer.witness_bundle(), "export": export,
            "rows": rows,
            "clean_slip": signer.slip(approved, IDENTITY),
            "break_slip": signer.slip(refused, IDENTITY),
            "anchor": tc.build_head_anchor(rows[-1]["current_hash"], len(rows), key),
            "key_file": str(keyfile),
            "fingerprint": fingerprint,
            "keys": vb.trusted_keys(str(keyfile), [fingerprint])}


def _resign(entry, priv, witness_priv):
    """Sign an entry as signer and twin both: to test a witness check on its
    own, as if the operator held both keys."""
    entry["digest"] = bpf.entry_digest(entry)
    entry["signer_sig"] = bpf.sign(bpf.entry_body(entry), priv)
    entry["witness_sig"] = bpf.sign(bpf.witness_payload(entry), witness_priv)
    return entry


def _write(tmp_path, name, value):
    path = tmp_path / name
    path.write_text(json.dumps(value), encoding="utf-8")
    return str(path)


def test_an_honest_bundle_is_consistent_with_its_ledger(sealed):
    out = vb.check(sealed["bundle"], sealed["signer"].pins, sealed["rows"], sealed["clean_slip"],
                   anchor=sealed["anchor"], keys=sealed["keys"])
    assert out["verdict"] == vb.CONSISTENT, out["reasons"]
    assert [line.split(":")[0] for line in out["lines"]] == ["chain", "openings", "bar", "ledger", "ledger",
                                                             "ledger", "ledger", "slip"]


def test_a_broken_promise_on_a_slip_is_reported(sealed):
    out = vb.check(sealed["bundle"], sealed["signer"].pins, slip=sealed["break_slip"])
    assert out["verdict"] == vb.INCONSISTENT
    assert out["reasons"][0].startswith("slip: FINDINGS BREAK")


def test_the_key_is_pinned_never_taken_from_the_bundle(sealed):
    other = bpf.generate_keypair()[1]
    out = vb.check(sealed["bundle"], dict(sealed["signer"].pins, signer=other))
    assert out["verdict"] == vb.INCONSISTENT
    assert out["reasons"][0].startswith("chain: the bundle names a signer key other")
    out = vb.check(dict(sealed["bundle"], signer_public_key=other), dict(sealed["signer"].pins, signer=other))
    assert out["reasons"] == ["chain: BAD_SIGNATURE at seq 0"]


def test_a_raised_bar_without_notice_is_found(sealed):
    # The operator drops the notice and re-signs a chain under keys they hold.
    priv, pub = bpf.generate_keypair()
    wpriv, wpub = bpf.generate_keypair()
    chain, openings = [], []
    for entry, opening in zip(sealed["bundle"]["chain"], sealed["bundle"]["openings"]):
        if entry["schema"] == bpf.NOTICE_SCHEMA:
            continue
        e = {k: v for k, v in entry.items() if k not in bpf.UNSIGNED_FIELDS}
        e.update(seq=len(chain), prev_digest=chain[-1]["digest"] if chain else bpf.GENESIS)
        chain.append(_resign(e, priv, wpriv))
        openings.append(opening)
    out = vb.check({"chain": chain, "openings": openings},
                   {"counterparty": "acme", "signer": pub, "witness": wpub, "roster": ROSTER,
                    "lens": IDENTITY})
    # Round 6, R6-1 (Step 46): the commitments after the dropped notice name
    # the lens the notice moved the watch to, which nothing moved, so the
    # chain itself is refused before any raise is read.
    assert out["verdict"] == vb.INCONSISTENT
    assert out["reasons"] == ["chain: LENS_NOT_IN_FORCE at seq 3"]


def test_openings_the_chain_does_not_commit_to_are_refused(sealed):
    bundle = copy.deepcopy(sealed["bundle"])
    bundle["openings"][1][0]["bit"] = not bundle["openings"][1][0]["bit"]
    out = vb.check(bundle, sealed["signer"].pins)
    assert out["reasons"] == ["openings: seq 1: openings do not match the committed root"]


def test_a_bundle_that_is_not_the_ledgers_chain_is_refused(sealed):
    pub = sealed["signer"].pins
    shorter = dict(sealed["bundle"], chain=sealed["bundle"]["chain"][:-1],
                   openings=sealed["bundle"]["openings"][:-1])
    out = vb.check(shorter, pub, sealed["rows"])
    assert out["verdict"] == vb.INCONSISTENT and out["reasons"][0].startswith("ledger: the export holds 5")
    rows = copy.deepcopy(sealed["rows"])
    bar = next(r for r in rows if r["record_kind"] == "bar_commitment")
    bar["reason"] = "edited"
    bar["data"]["entry"]["frontier_size"] = 99
    out = vb.check(sealed["bundle"], pub, rows)
    assert out["reasons"][0].startswith("ledger: the export holds")


def test_the_tool_runs_as_a_command_and_exits_zero_only_when_consistent(sealed, tmp_path):
    pub = sealed["signer"].public_key
    args = [sys.executable, TOOL, "--bundle", _write(tmp_path, "bundle.json", sealed["bundle"]),
            "--signer-pub", pub, "--witness-pub", sealed["signer"].witness.public_key,
            "--counterparty", "acme", "--roster", _write(tmp_path, "roster.json", ROSTER),
            "--lens", IDENTITY,
            "--export", _write(tmp_path, "ledger.json", sealed["export"]),
            "--anchor", _write(tmp_path, "ledger.anchor", sealed["anchor"]),
            "--trusted-fingerprints", sealed["fingerprint"], "--key-file", sealed["key_file"]]
    done = subprocess.run(args + ["--slip", _write(tmp_path, "ok.json", sealed["clean_slip"])],  # nosec B603 -- fixed argument list, no shell
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.strip().splitlines()[-1] == vb.CONSISTENT
    done = subprocess.run(args + ["--slip", _write(tmp_path, "bad.json", sealed["break_slip"])],  # nosec B603 -- fixed argument list, no shell
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 1
    assert done.stdout.strip().splitlines()[-1].startswith(vb.INCONSISTENT + "   slip: FINDINGS BREAK")


def test_malformed_openings_are_inconsistent_never_a_crash(sealed):
    bundle = copy.deepcopy(sealed["bundle"])
    bundle["openings"][1] = [None] * len(bundle["openings"][1])
    out = vb.check(bundle, sealed["signer"].pins)
    assert out["verdict"] == vb.INCONSISTENT
    assert out["reasons"] == ["openings: malformed (TypeError)"]


def test_a_commitment_that_is_not_upward_closed_is_inconsistent(sealed):
    # The operator commits coverage of the approved cell only, under keys it holds.
    priv, pub = bpf.generate_keypair()
    wpriv, wpub = bpf.generate_keypair()
    bundle = copy.deepcopy(sealed["bundle"])
    last = max(e["seq"] for e in bundle["chain"] if e["schema"] == bpf.COMMITMENT_SCHEMA)
    grid = bundle["chain"][last]["grid"]
    cells = list(bpf.grid_cells(grid["sizes"]))
    bundle["openings"][last] = [{"bit": c == [1, 1], "salt": "00" * 16} for c in cells]
    prev = bpf.GENESIS
    for seq, entry in enumerate(bundle["chain"]):
        if seq == last:
            entry["map_root"] = bpf.tree_levels([bpf.leaf_hash(c, o["bit"], o["salt"])
                                                 for c, o in zip(cells, bundle["openings"][seq])])[-1][0]
        entry["prev_digest"] = prev
        prev = _resign(entry, priv, wpriv)["digest"]
    bundle["signer_public_key"], bundle["witness_public_key"] = pub, wpub
    out = vb.check(bundle, {"counterparty": "acme", "signer": pub, "witness": wpub, "roster": ROSTER,
                            "lens": IDENTITY})
    assert out["verdict"] == vb.INCONSISTENT
    assert any(r.startswith(f"bar: seq {last} BAR_NOT_UPWARD_CLOSED") for r in out["reasons"])


def test_the_twins_key_is_pinned_never_taken_from_the_bundle(sealed):
    pins = sealed["signer"].pins
    other = bpf.generate_keypair()[1]
    out = vb.check(sealed["bundle"], dict(pins, witness=other))
    assert out["reasons"][0] == "chain: the bundle names a witness key other than the pinned one"
    out = vb.check(dict(sealed["bundle"], witness_public_key=other), dict(pins, witness=other))
    assert out["reasons"] == ["chain: NOT_WITNESSED at seq 0"]


def test_a_decision_row_naming_another_bar_head_is_inconsistent(sealed):
    rows = copy.deepcopy(sealed["rows"])
    row = next(r for r in rows if r["current_hash"] == sealed["clean_slip"]["decision_row_hash"])
    output = row["decision_output"] if isinstance(row["decision_output"], dict) else json.loads(row["decision_output"])
    assert output["bar_heads"]["acme"] == sealed["clean_slip"]["bar_head"]
    other = next(e for e in sealed["bundle"]["chain"] if e["seq"] != output["bar_heads"]["acme"]["seq"])
    output["bar_heads"]["acme"] = {"seq": other["seq"], "digest": other["digest"]}
    row["decision_output"] = output
    out = vb.check(sealed["bundle"], sealed["signer"].pins, rows)
    assert out["verdict"] == vb.INCONSISTENT
    assert any(r.startswith(f"ledger: decision row {row['id']} names bar head") for r in out["reasons"])


def test_a_slip_is_held_to_its_own_decision_row_in_the_export(sealed):
    slip = dict(sealed["clean_slip"], decision_row_hash="0" * 64)
    slip["signer_sig"] = bpf.sign(bpf.slip_payload(slip), sealed["signer"]._priv)
    out = vb.check(sealed["bundle"], sealed["signer"].pins, sealed["rows"], slip)
    assert out["reasons"] == ["slip: VOID the slip does not match my receipt"]


def test_a_malformed_export_or_slip_is_inconsistent_never_a_crash(sealed, tmp_path):
    """Round 4, R4-12."""
    bundle, pins = sealed["bundle"], sealed["signer"].pins
    for rows in ([{"id": 1, "record_kind": "bar_commitment", "data": "{not json"}],
                 [{"id": 1, "record_kind": "governance_decision", "decision_output": "[1]"}]):
        out = vb.check(bundle, pins, rows)
        assert out["verdict"] == vb.INCONSISTENT
        assert out["reasons"][-1].startswith("ledger: malformed export (")
    for rows, slip in (([{"record_kind": "governance_decision", "current_hash": None, "decision_output": {}}],
                        dict(sealed["clean_slip"], decision_row_hash=None)),
                       ([{"id": 1, "record_kind": "governance_decision", "current_hash": "x"}],
                        ["not", "a", "slip"])):
        out = vb.check(bundle, pins, rows, slip)
        assert out["verdict"] == vb.INCONSISTENT
        assert out["reasons"][-1].startswith("slip: VOID malformed input (")
    (tmp_path / "broken.json").write_text("{\"truncated\": ")
    done = subprocess.run([sys.executable, TOOL, "--bundle", str(tmp_path / "broken.json"),  # nosec B603 -- fixed argument list, no shell
                           "--signer-pub", pins["signer"], "--witness-pub", pins["witness"],
                           "--counterparty", "acme", "--roster", str(tmp_path / "broken.json"), "--lens", IDENTITY],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "Traceback" not in done.stderr
    assert done.stdout.startswith(vb.INCONSISTENT + "   cannot read an input file")


def test_an_edited_receipt_row_is_refused(sealed):
    """Round 4, R4-10: a receipt row keeping its real hash over an edited bar
    head made a stale-head slip CLEAN; the row must recompute first."""
    rows = copy.deepcopy(sealed["rows"])
    slip = sealed["break_slip"]
    row = next(r for r in rows if r["current_hash"] == slip["decision_row_hash"])
    output = row["decision_output"] if isinstance(row["decision_output"], dict) else json.loads(row["decision_output"])
    stale = {"seq": 0, "digest": sealed["bundle"]["chain"][0]["digest"]}
    assert output["bar_heads"]["acme"] != stale
    output["bar_heads"]["acme"] = stale
    row["decision_output"] = output
    stale_slip = sealed["signer"]._slip({"x": 2, "y": 0}, "adverse", 0, 2, row["current_hash"], stale,
                                        int(row["id"]), IDENTITY)
    assert vb.check(sealed["bundle"], sealed["signer"].pins, sealed["rows"], stale_slip)["reasons"][-1] \
        == "slip: VOID the slip does not match my receipt"
    out = vb.check(sealed["bundle"], sealed["signer"].pins, rows, stale_slip)
    assert out["reasons"][-1] == f"slip: VOID my decision row {row['id']} does not recompute to its recorded hash"


def test_deep_nesting_is_inconsistent_never_a_crash(sealed, tmp_path):
    """Round 5, R5-3."""
    deep = []
    for _ in range(600):
        deep = [deep]
    bundle = copy.deepcopy(sealed["bundle"])
    bundle["chain"][0]["reason"] = deep
    out = vb.check(bundle, sealed["signer"].pins)
    assert out["verdict"] == vb.INCONSISTENT and out["reasons"][0].startswith("chain: ")
    (tmp_path / "deep.json").write_text("[" * 100_000 + "]" * 100_000)
    pins = sealed["signer"].pins
    done = subprocess.run([sys.executable, TOOL, "--bundle", str(tmp_path / "deep.json"),  # nosec B603 -- fixed argument list, no shell
                           "--signer-pub", pins["signer"], "--witness-pub", pins["witness"],
                           "--counterparty", "acme", "--roster", _write(tmp_path, "roster.json", ROSTER),
                           "--lens", IDENTITY],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "Traceback" not in done.stderr
    assert done.stdout.startswith(vb.INCONSISTENT + "   cannot read an input file (RecursionError)")


def test_a_rewritten_and_rehashed_receipt_row_is_refused(sealed):
    """Round 5, R5-5: the receipt row was held only to its own hash, so a
    row rewritten to a stale head and re-hashed passed. The export must be
    one hash chain before any row in it is a receipt."""
    import twin_custody as tc
    rows = copy.deepcopy(sealed["rows"])
    slip = sealed["break_slip"]
    row = next(r for r in rows if r["current_hash"] == slip["decision_row_hash"])
    output = row["decision_output"] if isinstance(row["decision_output"], dict) else json.loads(row["decision_output"])
    stale = {"seq": 0, "digest": sealed["bundle"]["chain"][0]["digest"]}
    output["bar_heads"]["acme"] = stale
    row["decision_output"] = output
    row["current_hash"] = tc.recompute_current_hash(row)
    assert vb.export_chain_problem(sealed["rows"]) is None
    assert vb.export_chain_problem(rows).endswith("does not link to the row before it")
    forged = sealed["signer"]._slip({"x": 2, "y": 0}, "adverse", 0, 2, row["current_hash"], stale,
                                    int(row["id"]), IDENTITY)
    out = vb.check(sealed["bundle"], sealed["signer"].pins, rows, forged)
    assert out["reasons"][-1] == "slip: VOID the export is not one hash chain, so it holds no receipt"
    assert any(r.startswith("ledger: the export is not one hash chain: row ") for r in out["reasons"])

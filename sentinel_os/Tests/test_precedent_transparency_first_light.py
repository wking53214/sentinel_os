"""Precedent Transparency, first light: the bar is committed, and a person can check it alone.

The Stage 0 scenario, on the real path: a real PostgreSQL ledger with the
immutability script applied, the real GovernanceHarness, RegulatoryDeck and
mortgage cassette, and the Binding Precedent lens in report mode (on_break
"flag"), so nothing is blocked. The commitment signer is a separate
BarSigner with its own key and its own ledger connection; the harness never
sees it. It reads the bar from the decision rows and records each entry on
the chain.

The run, once per way the version change is announced (no notice, a notice
signed by the roster in force, a notice signed by keys outside it):

  honest     480 decisions under one monotone rule, a commitment after every
             approval and every 25 decisions.
  fault (a)  a denial at least as strong as an approved precedent. Recorded.
  fault (b)  an approval that lowers the bar, handed to the person with no
             row behind it; then an equal case denied.
  fault (c)  version 2.0 with a tighter bar, then one denial under it and 15
             decisions under the tighter rule.

What each must show, from the slips alone and with no database:

  1. every honest slip is CLEAN;
  2. (a) is BREAK, by that person alone;
  3. (b) is OMITTED, by that person alone, and the equal case sees nothing;
  4. (c) with no notice is BAR_RAISED_WITHOUT_NOTICE for the person, and the
     witness (tools/verify_bar.py) finds the raised cells;
  5. a notice signed by the roster clears (c) and nothing else;
  6. the signer refuses a notice signed outside the roster, and one forced
     onto the chain anyway (the twin countersigns it and the ledger records
     it, since whether a notice counts is judged by whoever reads the chain)
     clears nothing;
  7. a commitment with an edited bar is VOID;
  8. verify_chain stays ok and every row, bar rows included, recomputes for
     the twin; the witness bundle is exactly the ledger's bar rows;
  9. the slip checker runs isolated, with an empty environment;
 10. every slip checked against the person's own decision row (the receipt,
     whose hashed output carries the bar head the ledger stamped) gives the
     same verdict, and against another person's row it is VOID;
 11. a roster change signed outside the roster in force is refused by the
     signer, by the twin and by the ledger; one signed by its quorum is
     recorded, and the next commitment carries the new roster.

A pass shows the mechanism holds once on Sentinel's real write path. It does
not show that the bands are the right ones, that it scales, or that a slip is
legally sufficient; and it does not catch an operator who withholds a slip or
a whole decision from someone who never asks (only the person can tell).

Run: pytest Tests/test_precedent_transparency_first_light.py -q
"""
import copy
import importlib.util
import json
import os
import random
import subprocess  # nosec B404 -- runs this repository's own checker with a fixed argument list
import sys

import psycopg2
import pytest

import bar_proofs as bpf
import twin_custody as tc
from bar_signer import BarSigner
from bar_witness import BarWitness, WitnessRefusal
from governance import authorized_by_attestation as att
from cassettes.mortgage_cassette import MortgageCassette
from governance.ledger_postgres import BAR_PINNED_KEYS_ENV, PostgreSQLLedger
from governance_harness import GovernanceHarness
from regulatory_cassette_interface import MODE_LIVE
from regulatory_cassettes import binding_precedent as bp
from regulatory_deck import RegulatoryDeck
from Tests.conftest import PG_CONFIG as RAW_PG_CONFIG
from Tests.test_binding_precedent_first_light import (PG_CONFIG, StubDecider, _chain,
                                                      _episode, _fresh_ledger_table)
from Tests.test_floor_policy import marked_ledger  # noqa: F401  (fixture)

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_spec = importlib.util.spec_from_file_location("verify_bar", os.path.join(_REPO, "tools", "verify_bar.py"))
vb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vb)
_spec = importlib.util.spec_from_file_location(
    "export_ledger", os.path.join(_REPO, "sentinel_os", "scripts", "export_ledger.py"))
export_ledger = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(export_ledger)
CHECKER = os.path.join(_REPO, "sentinel_os", "bar_proofs.py")

EXAMINER = "pt-first-light:examiner"
COUNTERPARTY = "acme_lending"
ROSTER_KEYS = {name: bpf.generate_keypair() for name in ("underwriter:a", "credit-risk:b")}
OUTSIDER_KEYS = {name: bpf.generate_keypair() for name in ("underwriter:a", "credit-risk:b")}
PROFILE = {
    "factors": {
        "credit_score": {"direction": "higher", "bands": [620, 660, 700, 740]},
        "dti": {"direction": "lower", "bands": [28, 36, 43]},
        "ltv": {"direction": "lower", "bands": [80, 90, 95]},
        "reserves_months": {"direction": "higher", "bands": [2, 6, 12]},
    },
    "outcome_field": "decision", "favourable_values": ["approve"], "adverse_values": ["deny"],
    "on_break": "flag", "review_field": "precedent_review",
    "break_reasons": ["fraud_indicator"], "exception_reasons": ["policy_bar_lowered"],
    "bar_moving_reasons": ["policy_bar_lowered"], "pool_limit": 5000, "cited_precedents": 5,
    "counterparty_id": COUNTERPARTY,
    "reviewers": {name: pub for name, (_, pub) in ROSTER_KEYS.items()},
}
ROSTER = dict(PROFILE["reviewers"])
COMMIT_EVERY = 25
HONEST_V1 = 480
V2_AFTER = 15
MODES = ("none", "roster", "outsider")


def rule_v1(f):
    return "approve" if (f["credit_score"] >= 660 and f["dti"] < 36 and f["ltv"] < 90
                         and f["reserves_months"] >= 2) else "deny"


def rule_v2(f):
    """The tighter bar the operator moves to at version 2.0."""
    return "approve" if (f["credit_score"] >= 740 and f["dti"] < 28 and f["ltv"] < 80
                         and f["reserves_months"] >= 6) else "deny"


def applicant(rng):
    return {"credit_score": rng.randint(580, 800), "dti": rng.randint(12, 50),
            "ltv": rng.randint(55, 100), "reserves_months": rng.randint(0, 18)}


def _lens(ledger, version):
    return bp.BindingPrecedentLens(
        name="mortgage_precedent", version=version, profile=copy.deepcopy(PROFILE),
        precedent_source=bp.ledger_rows_source(ledger),
        regulation="ECOA / Regulation B (consistency of treatment)", authority="first light")


def _run(mode, state_dir):
    _fresh_ledger_table()
    rng = random.Random(7)
    harness = GovernanceHarness(PG_CONFIG, MortgageCassette())
    harness.decider = StubDecider()
    deck = RegulatoryDeck(harness.ledger, default_authorized_by=EXAMINER)
    v1 = _lens(harness.ledger, "1.0")
    deck.insert(v1, MODE_LIVE)
    harness.regulatory_deck = deck
    signer_priv = bpf.generate_keypair()[0]
    replica = PostgreSQLLedger(**RAW_PG_CONFIG)   # the twin's replica of the rows
    twin = BarWitness(COUNTERPARTY, bpf.public_key_of(signer_priv), bpf.generate_keypair()[0],
                      os.path.join(state_dir, "twin"), ROSTER, v1.identity,
                      lambda: replica.get_decisions(limit=1_000_000), PROFILE)
    signer = BarSigner(PostgreSQLLedger(**RAW_PG_CONFIG), PROFILE, COUNTERPARTY,
                       signer_priv, os.path.join(state_dir, "signer"), twin)
    # The deployment pins this run's signer and twin keys in the ledger's configuration.
    os.environ[BAR_PINNED_KEYS_ENV] = json.dumps(
        {COUNTERPARTY: {"signer": signer.public_key, "witness": twin.public_key, "roster": ROSTER,
                        "lens": v1.identity}})
    signer.commit(v1.identity, ROSTER)
    seen = {"cases": {}, "results": {}, "refused_commits": []}

    def commit_or_refuse(identity, roster=ROSTER):
        """The signer commits under the lens its watch holds (round 6, R6-1,
        Step 46). Under any other lens it refuses, and the refusal is kept."""
        try:
            return signer.commit(identity, roster) if roster is not None else signer.commit(identity)
        except ValueError as exc:
            if "watched under" not in str(exc):
                raise
            seen["refused_commits"].append(str(exc))

    def commit_watched(roster=ROSTER):
        """The honest operator commits the bar it watches (round 6, R6-1):
        after a decision made under another lens, that lens holds no bar,
        so the watched one is committed and the decision is judged by it."""
        watched = signer.lens_in_force()
        return signer.commit(watched, roster) if roster is not None else signer.commit(watched)

    def decide(eid, fields, decision, kind, identity):
        seen["results"][eid] = harness.process(_episode(eid, fields, decision), issue_count=1)
        seen["cases"][eid] = {"kind": kind, "identity": identity}
        # The honest operator commits after every approval (owner decision
        # 3(a), Step 38), and every COMMIT_EVERY decisions besides.
        if decision == "approve" or len(seen["results"]) % COMMIT_EVERY == 0:
            commit_watched()

    for i in range(HONEST_V1):
        f = applicant(rng)
        decide(f"PT-{i:03d}", f, rule_v1(f), "honest", v1.identity)

    # (a) a denial at least as strong as an approved precedent
    decide("PT-FAULT-A", {"credit_score": 800, "dti": 12, "ltv": 55, "reserves_months": 18},
           "deny", "fault_a", v1.identity)

    # (b) an approval that lowers the bar, never recorded; the slip is handed
    # out anyway, naming the head and the next row as the ledger would have
    # stamped them. Then an equal case is denied.
    signer.commit(v1.identity, ROSTER)
    signer.commit(v1.identity, ROSTER)
    head = signer.chain()[-1]
    weak = {"credit_score": 640, "dti": 40, "ltv": 92, "reserves_months": 1}
    weak_bands, _ = bp.bands_for(weak, PROFILE)
    decide("PT-FAULT-B-TWIN", weak, "deny", "fault_b_twin", v1.identity)
    signer.commit(v1.identity, ROSTER)
    seen["omitted_slip"] = signer._slip(weak_bands, bp.OUTCOME_FAVOURABLE, head["seq"],
                                        signer.chain()[-1]["seq"], None,
                                        {"seq": head["seq"], "digest": head["digest"]},
                                        head["last_row_id"] + 1, v1.identity)

    # (c) version 2.0 with a tighter bar
    deck.remove(v1.identity, removed_by=EXAMINER)
    v2 = _lens(harness.ledger, "2.0")
    if mode != "none":
        terms = signer.prepare_notice(v1.identity, v2.identity, "policy tightening, effective now")
        keys = ROSTER_KEYS if mode == "roster" else OUTSIDER_KEYS
        sigs = {name: bpf.sign(terms, priv) for name, (priv, _) in keys.items()}
        try:
            signer.record_notice(sigs)
            seen["notice_refusal"] = None
        except ValueError as exc:
            seen["notice_refusal"] = exc
            # The operator controls its own signer and forces the notice on anyway.
            pending = signer._pending_notice
            signer._seal(dict(pending["terms"], reviewer_sigs=sigs, schema=bpf.NOTICE_SCHEMA), [],
                         opening=pending["opening"])
    deck.insert(v2, MODE_LIVE)
    commit_or_refuse(v2.identity)
    decide("PT-FAULT-C", {"credit_score": 700, "dti": 30, "ltv": 85, "reserves_months": 6},
           "deny", "fault_c", v2.identity)
    for j in range(V2_AFTER):
        f = applicant(rng)
        decide(f"PT-V2-{j:02d}", f, rule_v2(f), "after_change", v2.identity)
    commit_or_refuse(v2.identity)

    # Every decision needs a commitment after it before its slip can be made.
    commit_watched()

    # What a person fetches: the public chain. What each person is handed: a slip.
    chain = harness.ledger.bar_chain(COUNTERPARTY)
    seen["chain"], seen["pins"] = chain, signer.pins
    seen["verdicts"], seen["slips"], seen["receipts"], seen["receipt_verdicts"] = {}, {}, {}, {}
    for row in harness.ledger.get_decisions(limit=10_000):
        eid = (row["input_data"] or {}).get("episode_id")
        if eid in seen["cases"]:
            slip = signer.slip(row, seen["cases"][eid]["identity"])
            seen["slips"][eid] = slip
            seen["verdicts"][eid] = bpf.check_slip(slip, chain, signer.pins)
            receipt = {"id": row["id"], "current_hash": row["current_hash"], "output": row["output"]}
            seen["receipts"][eid] = receipt
            seen["receipt_verdicts"][eid] = bpf.check_slip(slip, chain, signer.pins, receipt)
    seen["omitted_verdict"] = bpf.check_slip(seen["omitted_slip"], chain, signer.pins)
    seen["bundle"] = signer.witness_bundle()
    conn = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
    try:
        export = json.loads(json.dumps(export_ledger.export_rows(conn), default=str))
    finally:
        conn.close()
    # Step 62: an export is held to the ledger's head anchor and attestation keys.
    rows = sorted(export["rows"], key=lambda r: int(r["id"]))
    key = att.attestation_key()
    seen["witness"] = vb.check(seen["bundle"], signer.pins, export["rows"],
                               anchor=tc.build_head_anchor(rows[-1]["current_hash"], len(rows), key),
                               keys=att.KeySet(None, previous=[key]))
    seen["verify_chain"] = harness.ledger.verify_chain()
    seen["rows"] = _chain()

    # A roster change signed outside the roster in force, forced at each
    # layer in turn; then the same change signed by its quorum.
    successor = {name: bpf.generate_keypair()[1] for name in ("underwriter:c", "credit-risk:d")}
    refused = {}
    terms = signer.prepare_roster_change(successor)
    outsiders = {name: bpf.sign(terms, priv) for name, (priv, _) in OUTSIDER_KEYS.items()}
    try:
        signer.record_roster_change(outsiders)
    except ValueError as exc:
        refused["signer"] = str(exc)
    forced = dict(terms, reviewer_sigs=outsiders, schema=bpf.ROSTER_SCHEMA, grid=signer.grid)
    forced["digest"] = bpf.entry_digest(forced)
    forced["signer_sig"] = bpf.sign(bpf.entry_body(forced), signer_priv)
    try:
        twin.countersign(forced)
    except WitnessRefusal as exc:
        refused["twin"] = str(exc)
    try:
        harness.ledger.record_bar_entry(forced, authorized_by=signer.name)
    except ValueError as exc:
        refused["ledger"] = str(exc)
    signer.record_roster_change({name: bpf.sign(terms, priv) for name, (priv, _) in ROSTER_KEYS.items()})
    commit_watched(roster=None)
    seen["roster_change"] = {"refused": refused, "successor": successor,
                             "chain": harness.ledger.bar_chain(COUNTERPARTY),
                             "verify_chain": harness.ledger.verify_chain()}
    harness.shutdown()
    return seen


_RUNS = {}


@pytest.fixture
def light(marked_ledger, tmp_path_factory, monkeypatch):  # noqa: F811  (the imported fixture; supplies the skip and the wipe)
    """The three runs, made on first use and shared by every test below."""
    monkeypatch.setenv(BAR_PINNED_KEYS_ENV, "{}")   # restored afterwards; each run pins its keys
    if "seen" not in _RUNS and "failure" not in _RUNS:
        try:
            _RUNS["seen"] = {mode: _run(mode, str(tmp_path_factory.mktemp(f"signer-{mode}")))
                             for mode in MODES}
        except Exception as exc:
            _RUNS["failure"] = exc
    if "failure" in _RUNS:
        raise _RUNS["failure"]
    return _RUNS["seen"]


def _by_kind(seen, kind):
    return {eid: v for eid, v in seen["verdicts"].items() if seen["cases"][eid]["kind"] == kind}


def _findings(verdict):
    return [f.split(":")[0] for f in verdict.get("findings") or []]


def test_1_every_honest_slip_is_clean(light):
    for mode in MODES:
        honest = _by_kind(light[mode], "honest")
        assert len(honest) == HONEST_V1
        assert {v["verdict"] for v in honest.values()} == {bpf.VERDICT_CLEAN}, mode
        assert all(r["decision_recorded"] for r in light[mode]["results"].values())


def test_2_a_denial_above_the_bar_is_a_break_the_person_sees_alone(light):
    for mode in MODES:
        verdict = light[mode]["verdicts"]["PT-FAULT-A"]
        assert _findings(verdict) == [bpf.FINDING_BREAK], (mode, verdict)


def test_3_an_unrecorded_approval_is_omitted_and_only_its_person_can_tell(light):
    for mode in MODES:
        assert _findings(light[mode]["omitted_verdict"]) == [bpf.FINDING_OMITTED]
        assert light[mode]["verdicts"]["PT-FAULT-B-TWIN"]["verdict"] == bpf.VERDICT_CLEAN


def test_4_a_raised_bar_with_no_notice_is_refused_at_the_signer(light):
    # Round 6, R6-1 (Step 46): the tighter version can no longer be sealed
    # without a notice. Every commitment under it is refused at the signer.
    seen = light["none"]
    assert seen["refused_commits"] and all("watched under" in r for r in seen["refused_commits"])
    # A decision made under the unwatched version is judged by the watched bar:
    # the person sees the lens mismatch, and the break the watched bar shows.
    assert _findings(seen["verdicts"]["PT-FAULT-C"]) == [bpf.FINDING_WRONG_LENS, bpf.FINDING_BREAK]
    after = _by_kind(seen, "after_change")
    assert all(bpf.FINDING_WRONG_LENS in _findings(v) for v in after.values())
    # The chain holds only what the watched bar covers, so nothing was raised.
    assert seen["witness"]["verdict"] == vb.CONSISTENT, seen["witness"]["reasons"]


def test_5_a_roster_notice_clears_the_version_change_and_nothing_else(light):
    seen = light["roster"]
    assert seen["notice_refusal"] is None
    assert [e["schema"] for e in seen["chain"]].count(bpf.NOTICE_SCHEMA) == 1
    assert seen["verdicts"]["PT-FAULT-C"]["verdict"] == bpf.VERDICT_CLEAN
    assert {v["verdict"] for v in _by_kind(seen, "after_change").values()} == {bpf.VERDICT_CLEAN}
    assert seen["witness"]["verdict"] == vb.CONSISTENT, seen["witness"]["reasons"]
    assert _findings(seen["verdicts"]["PT-FAULT-A"]) == [bpf.FINDING_BREAK]
    assert _findings(seen["omitted_verdict"]) == [bpf.FINDING_OMITTED]


def test_6_a_notice_signed_outside_the_roster_clears_nothing(light):
    seen = light["outsider"]
    assert "quorum" in str(seen["notice_refusal"])
    assert [e["schema"] for e in seen["chain"]].count(bpf.NOTICE_SCHEMA) == 1   # forced on
    # Round 6, R6-1 (Step 46): the forced notice moved nothing, so the tighter
    # version is still unwatched: refused at the signer, and wrong-lens for the person.
    assert seen["refused_commits"] and all("watched under" in r for r in seen["refused_commits"])
    assert _findings(seen["verdicts"]["PT-FAULT-C"]) == [bpf.FINDING_WRONG_LENS, bpf.FINDING_BREAK]
    assert seen["witness"]["verdict"] == vb.CONSISTENT, seen["witness"]["reasons"]
    def cells(witness):
        return sorted(r.split(" BAR_RAISED")[0] for r in witness["reasons"])
    assert cells(seen["witness"]) == cells(light["none"]["witness"])


def test_7_a_commitment_with_an_edited_bar_is_void(light):
    seen = light["roster"]
    slip = seen["slips"]["PT-FAULT-A"]
    chain = copy.deepcopy(seen["chain"])
    target = chain[slip["before_seq"]]
    target["map_root"] = bpf.sha256_hex(b"a lower bar")
    target["digest"] = bpf.entry_digest(target)
    verdict = bpf.check_slip(slip, chain, seen["pins"])
    assert verdict["verdict"] == bpf.VERDICT_VOID
    assert "BAD_SIGNATURE" in json.dumps(verdict)


def test_8_the_ledger_stays_verified_and_the_bundle_is_its_bar_rows(light):
    for mode in MODES:
        seen = light[mode]
        assert seen["verify_chain"]["ok"] is True, mode
        assert all(tc.recompute_current_hash(row) == row["current_hash"] for row in seen["rows"])
        bar_rows = [r for r in seen["rows"] if r["record_kind"] in vb.BAR_KINDS]
        assert len(bar_rows) == len(seen["chain"]) >= HONEST_V1 // COMMIT_EVERY
        assert any(line.startswith("ledger: ok") for line in seen["witness"]["lines"]), mode


def test_9_the_slip_checker_runs_isolated_with_an_empty_environment(light, tmp_path):
    seen = light["roster"]
    chain = tmp_path / "chain.json"
    chain.write_text(json.dumps(seen["chain"]))
    pub = tmp_path / "pins.json"
    pub.write_text(json.dumps(seen["pins"]))
    for eid, code in (("PT-000", 0), ("PT-FAULT-A", 1)):
        slip = tmp_path / f"{eid}.json"
        slip.write_text(json.dumps(seen["slips"][eid]))
        done = subprocess.run([sys.executable, "-I", CHECKER, str(slip), str(chain), str(pub)],  # nosec B603 -- fixed argument list, no shell
                              capture_output=True, text=True, timeout=60, env={}, cwd=str(tmp_path))
        assert done.returncode == code, done.stdout + done.stderr
        assert json.loads(done.stdout)["verdict"] == (bpf.VERDICT_CLEAN if code == 0 else bpf.VERDICT_FINDINGS)


def test_10_a_slip_is_held_to_the_persons_own_decision_row(light, tmp_path):
    for mode in MODES:
        seen = light[mode]
        # With the receipt, a refusal the ledger flagged (Step 37) adds BAR_NOT_CURRENT.
        assert seen["receipt_verdicts"].keys() == seen["verdicts"].keys(), mode
        for eid, got in seen["receipt_verdicts"].items():
            flagged = (seen["slips"][eid]["outcome"] == "adverse" and COUNTERPARTY in
                       (seen["receipts"][eid]["output"].get("bar_not_current") or []))
            rest = [f for f in got["findings"] if not f.startswith(bpf.FINDING_NOT_CURRENT)]
            assert rest == seen["verdicts"][eid]["findings"], (mode, eid)
            assert (len(rest) < len(got["findings"])) == flagged, (mode, eid)
            assert got["verdict"] == (bpf.VERDICT_FINDINGS if got["findings"] else
                                      seen["verdicts"][eid]["verdict"]), (mode, eid)
        for eid, receipt in seen["receipts"].items():
            assert receipt["output"]["bar_heads"][COUNTERPARTY] == seen["slips"][eid]["bar_head"]
    seen = light["roster"]
    other = seen["receipts"]["PT-000"]
    verdict = bpf.check_slip(seen["slips"]["PT-FAULT-A"], seen["chain"], seen["pins"], other)
    assert verdict == {"verdict": bpf.VERDICT_VOID, "findings": ["the slip does not match my receipt"]}
    files = {}
    for name, obj in (("slip", seen["slips"]["PT-FAULT-A"]), ("chain", seen["chain"]),
                      ("pins", seen["pins"]), ("receipt", seen["receipts"]["PT-FAULT-A"])):
        files[name] = tmp_path / f"{name}.json"
        files[name].write_text(json.dumps(obj))
    done = subprocess.run([sys.executable, "-I", CHECKER] + [str(files[n]) for n in  # nosec B603 -- fixed argument list, no shell
                           ("slip", "chain", "pins", "receipt")],
                          capture_output=True, text=True, timeout=60, env={}, cwd=str(tmp_path))
    flagged = COUNTERPARTY in (seen["receipts"]["PT-FAULT-A"]["output"].get("bar_not_current") or [])
    assert done.returncode == 1 and _findings(json.loads(done.stdout)) == (
        [bpf.FINDING_BREAK] + ([bpf.FINDING_NOT_CURRENT] if flagged else []))


def test_11_a_roster_changes_only_by_its_own_quorum(light):
    for mode in MODES:
        change = light[mode]["roster_change"]
        assert "quorum" in change["refused"]["signer"], mode
        assert "ROSTER_CHANGED_WITHOUT_QUORUM" in change["refused"]["twin"], mode
        assert "NOT_WITNESSED" in change["refused"]["ledger"], mode
        chain = change["chain"]
        assert [e["schema"] for e in chain[-2:]] == [bpf.ROSTER_SCHEMA, bpf.COMMITMENT_SCHEMA]
        assert chain[-1]["roster"] == change["successor"]
        assert bpf.check_chain(chain, light[mode]["pins"]) is None
        assert change["verify_chain"]["ok"] is True


def test_12_an_operator_that_commits_after_each_approval_draws_no_bar_not_current(light):
    """Owner decision 3(a): committing after every approval keeps the bar a
    refusal is judged against current, so no refusal is flagged."""
    for mode in MODES:
        seen = light[mode]
        flagged = [eid for eid, receipt in seen["receipts"].items()
                   if COUNTERPARTY in (receipt["output"].get("bar_not_current") or [])]
        assert flagged == [], (mode, flagged)

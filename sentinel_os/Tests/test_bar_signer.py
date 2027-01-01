"""bar_signer: the commitment signer service, on a real PostgreSQL ledger.

Decision rows are written through append_decision with a Binding Precedent
entry in their hashed output, the shape the deck seals; the full harness and
deck path is the first light (test_precedent_transparency_first_light.py).
"""
import fcntl
import json
import os
import stat
import threading

import pytest

import bar_proofs as bpf
from regulatory_cassettes import binding_precedent as bp
import precedent_transparency as pt
from bar_signer import BarSigner, SignerContinuityError
from bar_witness import BarWitness, WitnessRefusal
from governance.ledger_postgres import BAR_PINNED_KEYS_ENV, GovernanceDecisionRecord
from Tests.test_floor_policy import marked_ledger  # noqa: F401  (fixture)

IDENTITY = "binding_precedent:acme/precedent:1.0"
PROFILE = {"factors": {"x": {"direction": "higher", "bands": [10, 20]},
                       "y": {"direction": "lower", "bands": [5, 50]}}}
R1, R2 = bpf.generate_keypair(), bpf.generate_keypair()
ROSTER = {"r1": R1[1], "r2": R2[1]}


@pytest.fixture
def ledger(marked_ledger, monkeypatch):  # noqa: F811  (the imported fixture, wiped afterwards)
    monkeypatch.setenv(BAR_PINNED_KEYS_ENV, "{}")   # restored afterwards; _pin adds to it
    return marked_ledger


def _pin(signer):
    """Pin the signer's and its twin's keys in the ledger's configuration, the
    way a deployment does, unless keys are already pinned for its
    counterparty: a second signer key is then one the ledger does not trust."""
    pinned = json.loads(os.environ.get(BAR_PINNED_KEYS_ENV) or "{}")
    pinned.setdefault(signer.counterparty, {"signer": signer.public_key,
                                            "witness": signer.witness.public_key,
                                            "roster": signer.witness.genesis_roster,
                                            "lens": signer.witness.genesis_lens})
    os.environ[BAR_PINNED_KEYS_ENV] = json.dumps(pinned)
    return signer


def _decide(ledger, n, bands, outcome, identity=IDENTITY):
    record = GovernanceDecisionRecord(
        action_type="governance_decision", node="mortgage", cassette_version="mortgage:t:1",
        input_data={"episode_id": f"E{n}"}, policy_parameters={"governance_trigger": 1},
        reasoning="test", output={"approved": outcome == "favourable", "live_lenses": {identity: {
            "bands": bands, "outcome": outcome, "binding": True, "status": "consistent"}}})
    ledger.append_decision(record)
    return ledger.get_decisions(limit=1)[0]


TWIN_PRIV = bpf.generate_keypair()[0]


def _twin(tmp_path, signer_priv, state="twin", ledger=None, profile=None):
    """The customer's twin for counterparty acme, bound to one signer key. Its
    replica of the rows is the ledger's own rows here."""
    rows = (lambda: ledger.get_decisions(limit=1_000_000)) if ledger is not None else (lambda: [])
    return BarWitness("acme", bpf.public_key_of(signer_priv), TWIN_PRIV, str(tmp_path / state), ROSTER,
                      IDENTITY, rows, profile or PROFILE)


def _signer(ledger, tmp_path, key=None, state="state", profile=None):
    key = key or bpf.generate_keypair()[0]
    return _pin(BarSigner(ledger, profile or PROFILE, "acme", key, str(tmp_path / state),
                          _twin(tmp_path, key, state="twin-" + state, ledger=ledger, profile=profile)))


def test_refuses_to_start_without_a_key_or_a_state_directory(ledger, tmp_path):
    with pytest.raises(RuntimeError, match="no key configured"):
        BarSigner.from_env(ledger, PROFILE, "acme", _twin(tmp_path, TWIN_PRIV), env={})
    with pytest.raises(RuntimeError, match="no state directory"):
        BarSigner.from_env(ledger, PROFILE, "acme", _twin(tmp_path, TWIN_PRIV),
                           env={"ICEBERG_BAR_SIGNER_KEY": bpf.generate_keypair()[0]})


def test_key_comes_from_a_file_and_the_name_is_its_fingerprint(ledger, tmp_path):
    priv, pub = bpf.generate_keypair()
    (tmp_path / "key").write_text(priv)
    (tmp_path / "key").chmod(0o600)
    signer = BarSigner.from_env(ledger, PROFILE, "acme", _twin(tmp_path, priv), env={
        "ICEBERG_BAR_SIGNER_KEY_FILE": str(tmp_path / "key"),
        "ICEBERG_BAR_SIGNER_STATE_DIR": str(tmp_path / "s")})
    assert signer.public_key == pub
    assert signer.name.startswith("bar-signer:") and len(signer.name) == len("bar-signer:") + 16


def test_commitments_seal_what_the_rows_hold_and_slips_check(ledger, tmp_path):
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    approved = _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY, ROSTER)
    refused = _decide(ledger, 2, {"x": 2, "y": 0}, "adverse")
    clean_refusal = _decide(ledger, 3, {"x": 0, "y": 2}, "adverse")
    signer.commit(IDENTITY, ROSTER)

    bundle = signer.witness_bundle()
    assert bpf.check_chain(bundle["chain"], signer.pins) is None
    covered = {tuple(c) for c, o in zip(bpf.grid_cells([3, 3]), bundle["openings"][2]) if o["bit"]}
    assert covered == {(x, y) for x in (1, 2) for y in (0, 1)}
    assert pt.raised_cells(bundle["chain"], bundle["openings"]) == []

    chain = ledger.bar_chain("acme")
    assert bpf.check_slip(signer.slip(approved, IDENTITY), chain, signer.pins)["verdict"] == "CLEAN"
    assert bpf.check_slip(signer.slip(clean_refusal, IDENTITY), chain, signer.pins)["verdict"] == "CLEAN"
    out = bpf.check_slip(signer.slip(refused, IDENTITY), chain, signer.pins)
    assert out["findings"][0].startswith("BREAK")
    assert ledger.verify_chain()["ok"] is True


def test_state_is_owner_only(ledger, tmp_path):
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    state = tmp_path / "state" / "acme"
    assert stat.S_IMODE(os.stat(state).st_mode) == 0o700
    for name in os.listdir(state):
        assert stat.S_IMODE(os.stat(state / name).st_mode) == 0o600


def test_refuses_to_sign_past_an_entry_another_key_wrote(ledger, tmp_path):
    mine = _signer(ledger, tmp_path, state="mine")
    mine.commit(IDENTITY, ROSTER)
    intruder = _signer(ledger, tmp_path, state="intruder")
    with pytest.raises(SignerContinuityError):   # the intruder cannot vouch for my entry
        intruder.commit(IDENTITY, ROSTER)
    assert len(ledger.bar_chain("acme")) == 1


def test_refuses_when_the_ledger_head_is_not_the_one_it_last_sealed(ledger, tmp_path):
    priv = bpf.generate_keypair()[0]
    first = _signer(ledger, tmp_path, key=priv, state="a")
    first.commit(IDENTITY, ROSTER)
    restarted_without_state = _signer(ledger, tmp_path, key=priv, state="b")
    with pytest.raises(SignerContinuityError, match="last sealed"):
        restarted_without_state.commit(IDENTITY, ROSTER)


def test_a_notice_needs_a_quorum_of_the_roster_in_force(ledger, tmp_path):
    signer = _signer(ledger, tmp_path)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY, ROSTER)
    terms = signer.prepare_notice(IDENTITY, "binding_precedent:acme/precedent:2.0", "tightening")
    with pytest.raises(ValueError, match="quorum"):
        signer.record_notice({"r1": bpf.sign(terms, R1[0])})
    signer.record_notice({"r1": bpf.sign(terms, R1[0]), "r2": bpf.sign(terms, R2[0])})
    signer.commit("binding_precedent:acme/precedent:2.0", ROSTER)
    bundle = signer.witness_bundle()
    assert [e["schema"] for e in bundle["chain"]] == [bpf.COMMITMENT_SCHEMA, bpf.NOTICE_SCHEMA,
                                                     bpf.COMMITMENT_SCHEMA]
    assert pt.raised_cells(bundle["chain"], bundle["openings"]) == []


def test_without_a_notice_the_witness_sees_the_raise(ledger, tmp_path):
    # Round 6, R6-1 (Step 46): the watch moves only by a valid notice, so the
    # signer will not commit under a second lens without one. The raise this
    # test once built cannot be sealed any more; the signer refuses it.
    signer = _signer(ledger, tmp_path)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY, ROSTER)
    with pytest.raises(ValueError, match="watched under"):
        signer.commit("binding_precedent:acme/precedent:2.0", ROSTER)
    bundle = signer.witness_bundle()
    assert pt.raised_cells(bundle["chain"], bundle["openings"]) == []


def test_refuses_to_seal_a_different_grid_onto_the_chain(ledger, tmp_path):
    priv = bpf.generate_keypair()[0]
    _signer(ledger, tmp_path, key=priv).commit(IDENTITY, ROSTER)
    wider = {"factors": dict(PROFILE["factors"], z={"direction": "higher", "bands": [1]})}
    signer = _signer(ledger, tmp_path, key=priv, profile=wider)
    with pytest.raises(ValueError, match="one grid"):
        signer.commit(IDENTITY, ROSTER)
    assert len(ledger.bar_chain("acme")) == 1


def test_refuses_to_seal_moved_cut_points_under_the_same_identity(ledger, tmp_path):
    priv = bpf.generate_keypair()[0]
    _signer(ledger, tmp_path, key=priv).commit(IDENTITY, ROSTER)
    tighter = {"factors": dict(PROFILE["factors"], x={"direction": "higher", "bands": [30, 40]})}
    with pytest.raises(ValueError, match="one grid"):
        _signer(ledger, tmp_path, key=priv, profile=tighter).commit(IDENTITY, ROSTER)
    assert len(ledger.bar_chain("acme")) == 1


def test_a_notice_signed_for_one_place_cannot_be_recorded_at_another(ledger, tmp_path):
    signer = _signer(ledger, tmp_path)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY, ROSTER)
    terms = signer.prepare_notice(IDENTITY, "binding_precedent:acme/precedent:2.0", "tightening")
    assert (terms["seq"], terms["prev_digest"]) == (1, ledger.bar_chain("acme")[0]["digest"])
    sigs = {"r1": bpf.sign(terms, R1[0]), "r2": bpf.sign(terms, R2[0])}
    signer.commit(IDENTITY, ROSTER)              # the chain moves on
    with pytest.raises(ValueError, match="moved"):
        signer.record_notice(sigs)
    assert [e["schema"] for e in ledger.bar_chain("acme")] == [bpf.COMMITMENT_SCHEMA] * 2


def test_refuses_a_roster_that_lists_one_key_twice(ledger, tmp_path):
    with pytest.raises(ValueError, match="one key under two names"):
        _signer(ledger, tmp_path).commit(IDENTITY, {"r1": R1[1], "r2": R1[1]})
    assert ledger.bar_chain("acme") == []


def test_a_commitment_publishes_no_count_of_the_approvals_behind_it(ledger, tmp_path):
    signer = _signer(ledger, tmp_path)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    entry = signer.commit(IDENTITY, ROSTER)
    published = ledger.bar_chain("acme")[0]
    assert "frontier_size" not in published and "frontier_size" not in entry
    assert signer._openings(0)["frontier_size"] == 1    # kept by the signer only


def test_the_roster_changes_only_by_the_quorum_of_the_roster_in_force(ledger, tmp_path):
    signer = _signer(ledger, tmp_path)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY, ROSTER)
    r3, r4 = bpf.generate_keypair(), bpf.generate_keypair()
    mine = {"r3": r3[1], "r4": r4[1]}
    # the operator's own roster, named on a commitment: refused
    with pytest.raises(ValueError, match="not the roster in force"):
        signer.commit(IDENTITY, mine)
    # a change signed by the new reviewers, or by one old one: refused
    terms = signer.prepare_roster_change(mine)
    for sigs in ({"r3": bpf.sign(terms, r3[0]), "r4": bpf.sign(terms, r4[0])},
                 {"r1": bpf.sign(terms, R1[0])}):
        with pytest.raises(ValueError, match="quorum"):
            signer.record_roster_change(sigs)
    assert signer.roster_in_force() == ROSTER
    # signed by the old roster's quorum: recorded, and in force from there
    signer.record_roster_change({"r1": bpf.sign(terms, R1[0]), "r2": bpf.sign(terms, R2[0])})
    assert signer.roster_in_force() == mine
    signer.commit(IDENTITY)
    chain = ledger.bar_chain("acme")
    assert [e["schema"] for e in chain] == [bpf.COMMITMENT_SCHEMA, bpf.ROSTER_SCHEMA,
                                            bpf.COMMITMENT_SCHEMA]
    assert bpf.check_chain(chain, signer.pins) is None and chain[2]["roster"] == mine
    # a notice now needs the new roster
    terms = signer.prepare_notice(IDENTITY, "binding_precedent:acme/precedent:2.0", "tightening")
    with pytest.raises(ValueError, match="quorum"):
        signer.record_notice({"r1": bpf.sign(terms, R1[0]), "r2": bpf.sign(terms, R2[0])})
    signer.record_notice({"r3": bpf.sign(terms, r3[0]), "r4": bpf.sign(terms, r4[0])})
    signer.commit("binding_precedent:acme/precedent:2.0")
    bundle = signer.witness_bundle()
    assert bundle["openings"][1] == []
    assert pt.raised_cells(bundle["chain"], bundle["openings"]) == []
    assert ledger.verify_chain()["ok"] is True


def test_the_first_commitment_must_name_the_genesis_roster(ledger, tmp_path):
    with pytest.raises(ValueError, match="genesis roster"):
        _signer(ledger, tmp_path).commit(IDENTITY)


def test_every_entry_carries_the_twins_countersignature(ledger, tmp_path):
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    signer.commit(IDENTITY, ROSTER)
    chain = ledger.bar_chain("acme")
    assert bpf.check_chain(chain, signer.pins) is None
    assert signer.witness.chain() == chain
    unwitnessed = [dict(e) for e in chain]
    del unwitnessed[1]["witness_sig"]
    assert bpf.check_chain(unwitnessed, signer.pins) == "NOT_WITNESSED at seq 1"


def test_the_twin_never_countersigns_two_entries_at_one_position(ledger, tmp_path):
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    # The operator seals a second seq 1 to show one person, and asks the twin.
    other = dict(signer.chain()[0])
    opening = [[b, "11" * 16] for b, _ in signer._openings(0)["opening"]]
    cells = list(bpf.grid_cells(signer.grid["sizes"]))
    root = bpf.tree_levels([bpf.leaf_hash(c, b, s) for c, (b, s) in zip(cells, opening)])[-1][0]
    other.update(seq=1, prev_digest=other["digest"], map_root=root)
    other["digest"] = bpf.entry_digest(other)
    other["signer_sig"] = bpf.sign(bpf.entry_body(other), signer._priv)
    signer.witness.countersign(other, opening)
    with pytest.raises(WitnessRefusal, match="BROKEN_CHAIN"):
        signer.commit(IDENTITY, ROSTER)       # the honest seq 1 is now refused: a fork is visible
    assert len(ledger.bar_chain("acme")) == 1


def test_an_entry_the_twin_countersigned_is_retried_not_replaced(ledger, tmp_path, monkeypatch):
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    real = ledger.record_bar_entry

    def refuse_once(entry, authorized_by):
        monkeypatch.setattr(ledger, "record_bar_entry", real)
        raise RuntimeError("ledger unavailable")
    monkeypatch.setattr(ledger, "record_bar_entry", refuse_once)
    with pytest.raises(RuntimeError, match="unavailable"):
        signer.commit(IDENTITY, ROSTER)
    assert len(ledger.bar_chain("acme")) == 1 and len(signer.witness.chain()) == 2
    signer.commit(IDENTITY, ROSTER)            # first records the countersigned seq 1, then seq 2
    chain = ledger.bar_chain("acme")
    assert [e["seq"] for e in chain] == [0, 1, 2]
    assert chain[1] == signer.witness.chain()[1]
    assert bpf.check_chain(chain, signer.pins) is None


def test_refuses_to_start_without_a_witness(ledger, tmp_path):
    with pytest.raises(RuntimeError, match="no witness"):
        BarSigner(ledger, PROFILE, "acme", bpf.generate_keypair()[0], str(tmp_path / "s"), None)


def test_the_ledger_stamps_the_bar_head_each_decision_was_made_against(ledger, tmp_path):
    """RT-1: the head rides in the hashed output, read under the append lock."""
    assert "bar_heads" not in _decide(ledger, 0, {"x": 1, "y": 1}, "favourable")["output"]
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    head = signer.chain()[-1]
    row = _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    assert row["output"]["bar_heads"] == {"acme": {"seq": head["seq"], "digest": head["digest"]}}
    with pytest.raises(ValueError, match="bar_heads"):
        ledger.append_decision(GovernanceDecisionRecord(
            action_type="governance_decision", node="mortgage", cassette_version="mortgage:t:1",
            input_data={"episode_id": "E9"}, policy_parameters={"governance_trigger": 1},
            reasoning="test", output={"approved": True, "bar_heads": {"acme": {"seq": 0}}}))


def test_a_slip_must_use_the_commitments_the_decision_falls_between(ledger, tmp_path):
    """RT-1: the signer cannot pick an older commitment, from before an
    approval, to hide a refusal the bar at decision time covered."""
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY, ROSTER)
    refused = _decide(ledger, 2, {"x": 2, "y": 0}, "adverse")
    signer.commit(IDENTITY, ROSTER)
    chain, pins = ledger.bar_chain("acme"), signer.pins
    honest = signer.slip(refused, IDENTITY)
    assert (honest["before_seq"], honest["after_seq"]) == (1, 2)
    assert bpf.check_slip(honest, chain, pins)["findings"][0].startswith("BREAK")
    older = signer._slip({"x": 2, "y": 0}, "adverse", 0, 2, refused["current_hash"],
                         honest["bar_head"], refused["id"], IDENTITY)
    out = bpf.check_slip(older, chain, pins)
    assert out == {"verdict": "VOID", "findings": [
        "slip names commitments other than the ones my decision falls between"]}
    stale = signer._slip({"x": 2, "y": 0}, "adverse", 0, 2, refused["current_hash"],
                         {"seq": 0, "digest": chain[0]["digest"]}, refused["id"], IDENTITY)
    # Recorded gap: without the person's receipt, a head the signer names
    # falsely goes unseen. The receipt (below) and the witness's export
    # check (verify_bar) are what hold it to the row.
    assert bpf.check_slip(stale, chain, pins)["verdict"] == "CLEAN"
    receipt = {"id": refused["id"], "current_hash": refused["current_hash"], "output": refused["output"]}
    assert bpf.check_slip(honest, chain, pins, receipt)["findings"][0].startswith("BREAK")
    assert bpf.check_slip(stale, chain, pins, receipt)["findings"] == ["the slip does not match my receipt"]


def test_refuses_a_lens_of_another_counterparty(ledger, tmp_path):
    signer = _signer(ledger, tmp_path)
    with pytest.raises(ValueError, match="not a lens of 'acme'"):
        signer.commit("binding_precedent:zenith/precedent:1.0", ROSTER)
    with pytest.raises(ValueError, match="not a lens of 'acme'"):
        signer.commit("acme/precedent:1.0", ROSTER)


@pytest.mark.parametrize("name", ["", " acme", "../acme", "a/b", "a\\b", ".hidden", "/abs", "..", 7])
def test_a_counterparty_that_could_name_another_directory_is_refused(ledger, tmp_path, name):
    """RT-14: the name is a directory name on the signer's and twin's disks."""
    priv = bpf.generate_keypair()[0]
    with pytest.raises(ValueError, match="not a counterparty name"):
        BarSigner(ledger, PROFILE, name, priv, str(tmp_path / "s"), _twin(tmp_path, priv))
    with pytest.raises(ValueError, match="not a counterparty name"):
        BarWitness(name, bpf.public_key_of(priv), TWIN_PRIV, str(tmp_path / "t"), ROSTER,
                   IDENTITY, lambda: [], PROFILE)
    entry = {"schema": bpf.COMMITMENT_SCHEMA, "counterparty": name, "seq": 0}
    entry["digest"] = bpf.entry_digest(entry)
    with pytest.raises(ValueError, match="not a counterparty name"):
        ledger.record_bar_entry(entry, authorized_by="bar-signer:test")
    assert not (tmp_path / "s").exists() and not (tmp_path / "t").exists()


def test_a_key_file_others_can_read_is_refused(ledger, tmp_path):
    (tmp_path / "key").write_text(bpf.generate_keypair()[0])
    (tmp_path / "key").chmod(0o640)
    with pytest.raises(RuntimeError, match="readable by others"):
        BarSigner.from_env(ledger, PROFILE, "acme", _twin(tmp_path, TWIN_PRIV), env={
            "ICEBERG_BAR_SIGNER_KEY_FILE": str(tmp_path / "key"),
            "ICEBERG_BAR_SIGNER_STATE_DIR": str(tmp_path / "s")})


def test_state_left_open_is_closed_and_a_planted_link_is_never_followed(ledger, tmp_path):
    (tmp_path / "state" / "acme").mkdir(parents=True)
    (tmp_path / "state" / "acme").chmod(0o755)
    outside = tmp_path / "outside.json"
    outside.write_text("untouched")
    (tmp_path / "state" / "acme" / "head.json.tmp").symlink_to(outside)
    signer = _signer(ledger, tmp_path)
    assert stat.S_IMODE(os.stat(tmp_path / "state" / "acme").st_mode) == 0o700
    signer.commit(IDENTITY, ROSTER)
    assert outside.read_text() == "untouched"
    assert not os.path.lexists(tmp_path / "state" / "acme" / "head.json.tmp")
    assert json.loads((tmp_path / "state" / "acme" / "head.json").read_text())["seq"] == 0


@pytest.mark.parametrize("reason", ["tight\x00ening", "tight\ud800ening"])
def test_a_notice_that_could_not_be_stored_is_refused_before_anyone_signs_it(ledger, tmp_path, reason):
    """Round 4, R4-9: the twin countersigned a notice the ledger could not
    store, wedging both at that position for good."""
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    terms = signer.prepare_notice(IDENTITY, "binding_precedent:acme/precedent:2.0", reason)
    with pytest.raises(WitnessRefusal, match="BAD_VALUE at seq 1"):
        signer.record_notice({"r1": bpf.sign(terms, R1[0]), "r2": bpf.sign(terms, R2[0])})
    assert signer.witness.chain()[-1]["seq"] == 0 and len(ledger.bar_chain("acme")) == 1
    assert not (tmp_path / "state" / "acme" / "pending.json").exists()   # nothing left to retry
    terms = signer.prepare_notice(IDENTITY, "binding_precedent:acme/precedent:2.0", "tightening")
    signer.record_notice({"r1": bpf.sign(terms, R1[0]), "r2": bpf.sign(terms, R2[0])})
    assert len(ledger.bar_chain("acme")) == 2


@pytest.mark.parametrize("value", [-0.0, 1e16, float("inf"), float("nan")])
def test_a_float_jsonb_would_rewrite_is_refused(value):
    """Round 4, R4-8: JSONB gave -0.0 back as 0, so the stored entry no
    longer matched its digest and the chain was wedged for good."""
    assert bpf.unstorable({"grid": {"cut_points": {"a": [value, 20]}}})
    assert not bpf.unstorable({"grid": {"cut_points": {"a": [0.5, 20.25, 0.0, 3]}}})


def test_a_slip_must_be_the_case_my_row_sealed(ledger, tmp_path):
    """Round 4, R4-1: a slip for the right row but another cell or outcome
    read CLEAN with the receipt."""
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY, ROSTER)
    refused = _decide(ledger, 2, {"x": 2, "y": 0}, "adverse")
    signer.commit(IDENTITY, ROSTER)
    chain, pins = ledger.bar_chain("acme"), signer.pins
    receipt = {"id": refused["id"], "current_hash": refused["current_hash"], "output": refused["output"]}
    honest = signer.slip(refused, IDENTITY)
    assert bpf.check_slip(honest, chain, pins, receipt)["findings"][0].startswith("BREAK")
    for bands, outcome, identity in (({"x": 0, "y": 2}, "adverse", IDENTITY),
                                     ({"x": 2, "y": 0}, "favourable", IDENTITY),
                                     ({"x": 2, "y": 0}, "adverse", "binding_precedent:acme/other:1.0")):
        other = signer._slip(bands, outcome, 1, 2, refused["current_hash"], honest["bar_head"],
                             refused["id"], identity)
        assert bpf.check_slip(other, chain, pins, receipt) == {
            "verdict": "VOID", "findings": ["the slip does not match my receipt"]}
    elsewhere = signer._slip({"x": 2, "y": 0}, "adverse", 1, 2, refused["current_hash"],
                             honest["bar_head"], refused["id"], "binding_precedent:zenith/p:1.0")
    assert bpf.check_slip(elsewhere, chain, pins)["findings"] == [
        "the slip names no lens of the pinned counterparty"]


@pytest.mark.parametrize("identity", ["binding_precedent:acme/p:1.0", "acme/p:1.0", "a:b:c",
                                      "x:acme_lending/mortgage:2.0", "", None, "a:/b:c"])
def test_the_checker_reads_a_lens_identity_as_the_lens_does(identity):
    assert bpf.identity_counterparty(identity) == bp.counterparty_of(identity)


def test_an_acknowledged_exception_approval_is_no_omission(ledger, tmp_path):
    """Round 4, R4-7: an approval the lens recorded as not binding never
    joins the bar; its slip read OMITTED."""
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    record = GovernanceDecisionRecord(
        action_type="governance_decision", node="mortgage", cassette_version="mortgage:t:1",
        input_data={"episode_id": "E1"}, policy_parameters={"governance_trigger": 1},
        reasoning="test", output={"approved": True, "live_lenses": {IDENTITY: {
            "bands": {"x": 0, "y": 2}, "outcome": "favourable", "binding": False,
            "status": "exception_acknowledged", "reason": "hardship", "reviewer": "r1"}}})
    ledger.append_decision(record)
    approved = ledger.get_decisions(limit=1)[0]
    signer.commit(IDENTITY, ROSTER)
    chain, pins = ledger.bar_chain("acme"), signer.pins
    receipt = {"id": approved["id"], "current_hash": approved["current_hash"], "output": approved["output"]}
    slip = signer.slip(approved, IDENTITY)
    assert slip["binding"] is False
    assert bpf.check_slip(slip, chain, pins, receipt) == {"verdict": "CLEAN", "findings": []}
    # the operator cannot call a binding approval an exception: the receipt says which it was
    binding = signer._slip({"x": 0, "y": 2}, "favourable", 0, 1, approved["current_hash"],
                           slip["bar_head"], approved["id"], IDENTITY, True)
    assert bpf.check_slip(binding, chain, pins, receipt)["findings"] == ["the slip does not match my receipt"]


def test_reviewers_open_the_retracted_root_before_signing(ledger, tmp_path):
    """Round 4, R4-15: reviewers saw only the terms; the root behind them
    could retract every covered cell while the reason named one."""
    signer = _signer(ledger, tmp_path)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY, ROSTER)
    v2 = "binding_precedent:acme/precedent:2.0"
    terms = signer.prepare_notice(IDENTITY, v2, "retract cell (2, 2) only")
    opening = signer.notice_opening()
    shown = bpf.retracted_cells(terms, opening)
    assert [1, 1] in shown and len(shown) > 1          # the root retracts more than the reason says
    narrow = signer.prepare_notice(IDENTITY, v2, "retract cell (2, 2) only", retracted_cells=[(2, 2)])
    assert bpf.retracted_cells(narrow, signer.notice_opening()) == [[2, 2]]
    for bad in (opening, opening[:-1], [[1, s] for _, s in opening], "x"):
        with pytest.raises(ValueError):
            bpf.retracted_cells(narrow, bad)
    with pytest.raises(ValueError):
        bpf.retracted_cells(dict(narrow, grid={"sizes": "x"}), signer.notice_opening())


def test_an_honest_noticed_lowering_reads_no_finding(ledger, tmp_path):
    """Round 4, R4-5: three false findings around a valid notice."""
    v2 = "binding_precedent:acme/precedent:2.0"

    def notice(signer, **kw):
        terms = signer.prepare_notice(IDENTITY, v2, "tightening", **kw)
        return signer.record_notice({"r1": bpf.sign(terms, R1[0]), "r2": bpf.sign(terms, R2[0])})

    def verdict(signer, row, identity):
        receipt = {"id": row["id"], "current_hash": row["current_hash"], "output": row["output"]}
        return bpf.check_slip(signer.slip(row, identity), ledger.bar_chain("acme"), signer.pins, receipt)

    # (a) refused after a notice retracted the cell, before any commitment under 2.0: no BREAK
    signer = _signer(ledger, tmp_path / "a")
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY, ROSTER)
    notice(signer)
    refused = _decide(ledger, 2, {"x": 2, "y": 0}, "adverse", identity=v2)
    signer.commit(v2, ROSTER)
    assert verdict(signer, refused, v2) == {"verdict": "CLEAN", "findings": []}
    # (b) the old lens commits no more once a notice moved the bar off it
    with pytest.raises(ValueError, match="moved the bar off that lens"):
        signer.commit(IDENTITY, ROSTER)
    assert signer.witness_bundle()["chain"] == ledger.bar_chain("acme")


def test_an_approval_before_a_notice_is_sealed_under_its_own_lens(ledger, tmp_path):
    """Round 4, R4-5 (c): the approval is sealed under its lens before the
    notice, so its slip is CLEAN, and an approval a valid notice retracted
    before the bar after it was sealed is no omission."""
    v2 = "binding_precedent:acme/precedent:2.0"
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    approved = _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    terms = signer.prepare_notice(IDENTITY, v2, "tightening", retracted_cells=[(1, 1)])
    chain = ledger.bar_chain("acme")
    assert [e["schema"] for e in chain] == [bpf.COMMITMENT_SCHEMA] * 2 and terms["seq"] == 2
    signer.record_notice({"r1": bpf.sign(terms, R1[0]), "r2": bpf.sign(terms, R2[0])})
    signer.commit(v2, ROSTER)
    receipt = {"id": approved["id"], "current_hash": approved["current_hash"], "output": approved["output"]}
    assert bpf.check_slip(signer.slip(approved, IDENTITY), ledger.bar_chain("acme"), signer.pins,
                          receipt) == {"verdict": "CLEAN", "findings": []}


def test_the_genesis_roster_is_pinned_by_the_twin_not_chosen_by_the_operator(ledger, tmp_path):
    """Round 4, R4-6: the first commitment named whatever reviewers the
    operator chose, and every notice after was then its own call."""
    own = {"o1": bpf.generate_keypair()[1], "o2": bpf.generate_keypair()[1]}
    signer = _signer(ledger, tmp_path)
    with pytest.raises(WitnessRefusal, match="genesis roster is not the pinned one"):
        signer.commit(IDENTITY, own)
    assert ledger.bar_chain("acme") == []
    with pytest.raises(ValueError, match="no genesis roster pinned"):
        BarWitness("acme", signer.public_key, TWIN_PRIV, str(tmp_path / "t2"), {}, IDENTITY,
                   lambda: [], PROFILE)
    entry = signer.commit(IDENTITY, ROSTER)
    assert bpf.check_chain([entry], signer.pins) is None
    assert bpf.check_chain([entry], dict(signer.pins, roster=own)) == \
        "BAD_ROSTER at seq 0: the genesis roster is not the pinned one"
    assert bpf.check_chain([entry], {k: v for k, v in signer.pins.items() if k != "roster"}) \
        .startswith("BAD_PINS: the pins name no genesis roster")
    # the ledger holds its own copy of the pin, and refuses an entry without one
    pinned = json.loads(os.environ[BAR_PINNED_KEYS_ENV])
    del pinned["acme"]["roster"]
    os.environ[BAR_PINNED_KEYS_ENV] = json.dumps(pinned)
    with pytest.raises(ValueError, match="no genesis roster is pinned"):
        signer.commit(IDENTITY, ROSTER)


def test_a_quorum_is_a_majority_of_the_roster():
    """Round 4, R4-6: two names on a larger roster spoke for all of it."""
    keys = [bpf.generate_keypair() for _ in range(5)]
    roster = {f"r{i}": pub for i, (_, pub) in enumerate(keys)}
    terms = {"anything": 1}
    sigs = {f"r{i}": bpf.sign(terms, priv) for i, (priv, _) in enumerate(keys)}
    assert bpf.quorum_size(roster) == 3 and bpf.quorum_size(ROSTER) == 2
    assert not bpf.quorum_signed(terms, dict(list(sigs.items())[:2]), roster)
    assert bpf.quorum_signed(terms, dict(list(sigs.items())[:3]), roster)


def test_the_twin_recomputes_every_commitment_from_its_replica(ledger, tmp_path):
    """Round 4, R4-3 (owner decision 1(a)): the twin countersigned any bits
    and any last_row_id; an empty bar read "before" an approval it already
    held cleared a refusal the approval's bar covered."""
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    approved = _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    n = len(list(bpf.grid_cells(signer.grid["sizes"])))
    body = {"schema": bpf.COMMITMENT_SCHEMA, "lens_identity": IDENTITY, "roster": ROSTER}
    with pytest.raises(WitnessRefusal, match="the bar is not current"):
        signer._seal(dict(body, last_row_id=approved["id"] - 1), [False] * n)
    with pytest.raises(WitnessRefusal, match="not the bar my replica's rows give"):
        signer._seal(dict(body, last_row_id=approved["id"]), [False] * n)
    honest = pt.bar_bits(list(reversed(ledger.get_decisions(limit=100))), IDENTITY, PROFILE)["bits"]
    first = signer.chain()[-1]
    linked = dict(first, seq=1, prev_digest=first["digest"], last_row_id=approved["id"])
    linked["digest"] = bpf.entry_digest(linked)
    linked["signer_sig"] = bpf.sign(bpf.entry_body(linked), signer._priv)
    for opening in (None, [[b, "00" * 16] for b in honest]):
        with pytest.raises(WitnessRefusal, match="not the committed root"):
            signer.witness.countersign(linked, opening)
    # a replica that lags refuses, and the signer seals again once it caught up
    rows = signer.witness._replica_rows
    signer.witness._replica_rows = lambda: [r for r in rows() if r["id"] < approved["id"]]
    with pytest.raises(WitnessRefusal, match="has not reached row"):
        signer.commit(IDENTITY, ROSTER)
    signer.witness._replica_rows = rows
    entry = signer.commit(IDENTITY, ROSTER)
    assert [b for b, _ in signer._openings(entry["seq"])["opening"]] == honest
    assert len(ledger.bar_chain("acme")) == 2


def test_a_refusal_against_a_bar_missing_an_approval_is_flagged(ledger, tmp_path):
    """Round 4, R4-4 (owner decision 3(a)): refusals between an approval and
    the next commitment were never a finding, so the operator's cadence
    exempted them. The ledger flags them; it never blocks."""
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    refused = _decide(ledger, 2, {"x": 2, "y": 0}, "adverse")       # recorded, not blocked
    assert refused["output"]["bar_not_current"] == ["acme"]
    signer.commit(IDENTITY, ROSTER)
    later = _decide(ledger, 3, {"x": 2, "y": 0}, "adverse")
    assert "bar_not_current" not in later["output"]
    chain, pins = ledger.bar_chain("acme"), signer.pins

    def verdict(row):
        receipt = {"id": row["id"], "current_hash": row["current_hash"], "output": row["output"]}
        return bpf.check_slip(signer.slip(row, IDENTITY), chain + ledger.bar_chain("acme")[len(chain):],
                              pins, receipt)

    signer.commit(IDENTITY, ROSTER)
    chain = ledger.bar_chain("acme")
    assert verdict(refused)["findings"] == [
        "BAR_NOT_CURRENT: refused against the bar at seq 0 while an approval made since it was "
        "not yet committed"]
    assert verdict(later)["findings"][0].startswith("BREAK")
    # an exception approval (not binding) moves no bar and flags nothing
    record = GovernanceDecisionRecord(
        action_type="governance_decision", node="mortgage", cassette_version="mortgage:t:1",
        input_data={"episode_id": "E4"}, policy_parameters={"governance_trigger": 1},
        reasoning="test", output={"approved": True, "live_lenses": {IDENTITY: {
            "bands": {"x": 0, "y": 0}, "outcome": "favourable", "binding": False,
            "status": "exception_acknowledged"}}})
    ledger.append_decision(record)
    assert "bar_not_current" not in _decide(ledger, 5, {"x": 0, "y": 0}, "adverse")["output"]
    with pytest.raises(ValueError, match="'bar_not_current' entry"):
        ledger.append_decision(GovernanceDecisionRecord(
            action_type="governance_decision", node="mortgage", cassette_version="mortgage:t:1",
            input_data={"episode_id": "E6"}, policy_parameters={"governance_trigger": 1},
            reasoning="test", output={"approved": False, "bar_not_current": []}))


def test_a_commitment_under_a_decoy_lens_clears_nothing(ledger, tmp_path):
    """Round 5, R5-1, and round 6, R6-1 (Step 46): a commitment under another
    lens of the counterparty, one no decision uses, once sealed an empty bar
    the twin agreed with, so a refusal the real bar covered read CLEAN. Now
    the signer and the twin refuse the decoy, and the refusal the real bar
    covers is a BREAK, the finding it should be."""
    decoy = "binding_precedent:acme/decoy:1.0"
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    approved = _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    with pytest.raises(ValueError, match="watched under"):
        signer.commit(decoy)
    signer.commit(IDENTITY)
    refused = _decide(ledger, 2, {"x": 2, "y": 0}, "adverse")
    assert "bar_not_current" not in refused["output"]
    signer.commit(IDENTITY)
    chain, pins = ledger.bar_chain("acme"), signer.pins
    receipt = {"id": refused["id"], "current_hash": refused["current_hash"], "output": refused["output"]}
    slip = signer.slip(refused, IDENTITY)
    assert bpf.check_slip(slip, chain, pins, receipt)["findings"] == [
        "BREAK: refused, but the bar committed at seq 1 covers my case"]
    assert approved["id"] < refused["id"]


def test_the_lens_in_force_follows_valid_notices_only(ledger, tmp_path):
    """Round 5, R5-1: a refusal under the lens a valid notice moved the bar
    to is under the lens in force; a notice without quorum moves nothing."""
    v2 = "binding_precedent:acme/precedent:2.0"
    signer = _signer(ledger, tmp_path)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY, ROSTER)
    terms = signer.prepare_notice(IDENTITY, v2, "tightening")
    signer.record_notice({"r1": bpf.sign(terms, R1[0]), "r2": bpf.sign(terms, R2[0])})
    chain = ledger.bar_chain("acme")
    assert bpf.lens_in_force(chain, 0, 0) == IDENTITY and bpf.lens_in_force(chain, 0, 1) == v2
    unsigned = [dict(chain[0]), dict(chain[1], reviewer_sigs={})]
    assert bpf.lens_in_force(unsigned, 0, 1) == IDENTITY


def test_an_approval_sealed_consistent_but_not_binding_still_joins_the_bar(ledger, tmp_path):
    """Round 5, R5-2: the bar read each row's recorded binding, so an
    approval the rule makes binding, sealed with binding False, never joined
    it and a stronger refusal read CLEAN."""
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    record = GovernanceDecisionRecord(
        action_type="governance_decision", node="mortgage", cassette_version="mortgage:t:1",
        input_data={"episode_id": "E1"}, policy_parameters={"governance_trigger": 1},
        reasoning="test", output={"approved": True, "live_lenses": {IDENTITY: {
            "bands": {"x": 1, "y": 1}, "outcome": "favourable", "binding": False,
            "status": "consistent"}}})
    ledger.append_decision(record)
    refused = _decide(ledger, 2, {"x": 2, "y": 0}, "adverse")
    assert refused["output"]["bar_not_current"] == ["acme"]           # the ledger counts it too
    signer.commit(IDENTITY)
    later = _decide(ledger, 3, {"x": 2, "y": 0}, "adverse")
    signer.commit(IDENTITY)
    receipt = {"id": later["id"], "current_hash": later["current_hash"], "output": later["output"]}
    found = bpf.check_slip(signer.slip(later, IDENTITY), ledger.bar_chain("acme"), signer.pins, receipt)
    assert found["findings"][0].startswith("BREAK")
    profile = {"bar_moving_reasons": ["policy_bar_lowered"]}
    assert [pt.implied_binding(e, profile) for e in (
        {"status": "consistent", "binding": False},
        {"status": "exception_acknowledged", "reason": "policy_bar_lowered"},
        {"status": "exception_acknowledged", "reason": "hardship", "binding": True},
        {"status": "break_unexplained", "binding": True})] == [True, True, False, False]


def test_a_second_signer_on_the_same_state_waits_its_turn(ledger, tmp_path):
    """Step 63: the signer holds a file lock around read, seal and record, so a
    second process on one state directory cannot seal the same position."""
    signer = _signer(ledger, tmp_path)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    fd = os.open(os.path.join(signer._dir, "signer.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    done = []
    thread = threading.Thread(target=lambda: done.append(signer.commit(IDENTITY, roster=ROSTER)))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)              # another holder of this signer's state
        thread.start()
        thread.join(1.0)
        assert thread.is_alive() and not done, "the signer sealed while another held its state"
    finally:
        os.close(fd)
    thread.join(60)
    assert [e["seq"] for e in done] == [0]


def test_a_kept_tree_is_used_only_for_the_opening_on_disk(ledger, tmp_path, monkeypatch):
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    row = _decide(ledger, 1, {"x": 2, "y": 2}, "favourable")
    signer.commit(IDENTITY)
    chain = signer.chain()
    built = []
    real = bpf.tree_levels
    monkeypatch.setattr(bpf, "tree_levels", lambda leaves: built.append(1) or real(leaves))
    first = signer.slip(row, IDENTITY)
    assert len(built) == 2                       # one tree per entry
    assert signer.slip(row, IDENTITY) == first and len(built) == 2
    assert bpf.check_slip(first, chain, signer.pins)["verdict"] == "CLEAN"

    # An opening changed on disk decides the next slip, as it did before trees were kept.
    kept = signer._read("openings_0.json")
    signer._write("openings_0.json", dict(kept, opening=[[b, "00" * 16] for b, _ in kept["opening"]]))
    altered = signer.slip(row, IDENTITY)
    assert len(built) == 3 and altered["proofs"]["0"]["salt"] == "00" * 16
    assert bpf.check_slip(altered, chain, signer.pins)["verdict"] == "VOID"
    signer._write("openings_0.json", kept)
    assert signer.slip(row, IDENTITY) == first

    # With no room to keep a tree, the slip is the same one.
    monkeypatch.setattr("bar_signer.TREE_CACHE_CELLS", 0)
    fresh = _signer(ledger, tmp_path, key=signer._priv)
    assert fresh.slip(row, IDENTITY) == first and not fresh._trees

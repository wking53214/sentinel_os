"""witness_checks: the replay and the three floors, over rows a witness has
opened. No database: the rows are the chain-sealed Record the replay attack
tests use, and plain floor rows shaped as the ledger ships them.

Run: pytest Tests/test_witness_checks.py -q
"""
import copy

from governance import floor_policy as fp
from regulatory_cassettes import binding_precedent as bp
from Tests.test_floor_policy import marker
from Tests.test_precedent_replay_attacks import MIDDLE, PROFILE, STRONG, Record, _seal
from witness_checks import check_rows, floor_findings


def _record():
    record = Record()
    record.decide(MIDDLE, "approve")
    record.decide(STRONG, "deny")           # an unexplained break, recorded honestly
    return record


def test_an_honest_record_passes_and_its_replay_is_run():
    record = _record()
    result = check_rows(record.rows, [record.spec])
    assert result["ok"] is True and result["reasons"] == []
    [held] = result["lenses"]
    assert held["identity"] == record.identity and held["replay"]["ok"] is True
    assert held["replay"]["checked"] == 2


def test_a_rewritten_entry_fails_the_replay():
    record = _record()
    rows = copy.deepcopy(record.rows)
    record.entry(rows, -1)["status"] = bp.STATUS_CONSISTENT
    result = check_rows(_seal(rows), [record.spec])
    assert result["ok"] is False and result["reasons"][0].startswith("replay ")


def test_a_lens_not_yet_inserted_is_listed_and_fails_nothing():
    record = _record()
    later = dict(record.spec, version="2.0")
    result = check_rows(record.rows, [later])
    assert result["ok"] is True
    [held] = result["lenses"]
    assert held["sealed"]["inserted"] is False and held["replay"] is None


def test_a_lens_inserted_with_another_content_hash_fails():
    record = _record()
    other = dict(record.spec, profile=dict(PROFILE, pool_limit=999))
    result = check_rows(record.rows, [other])
    assert result["ok"] is False and "not the hash of the lens in hand" in result["reasons"][0]


def test_a_lens_in_hand_missing_a_part_fails():
    record = _record()
    spec = {k: v for k, v in record.spec.items() if k != "authority"}
    assert "missing ['authority']" in check_rows(record.rows, [spec])["reasons"][0]


def test_a_row_with_no_kind_carrying_a_decision_output_fails():
    record = _record()
    rows = copy.deepcopy(record.rows)
    del rows[-1]["record_kind"]
    result = check_rows(_seal(rows), [record.spec])
    assert result["ok"] is False and "names no record_kind" in result["reasons"][0]


def _decision(row_id, node="mortgage", mode=None, episode=None):
    output = {"approved": True}
    if mode is not None:
        output["reasoning_integrity"] = {"status": "pass", "terminal_gate": None,
                                         "gates": [], "mode": mode}
    return {"id": row_id, "record_kind": "governance_decision", "node": node,
            "authorized_by": None, "decision_output": output,
            "input_data": {"episode_id": episode or f"ep{row_id}"}}


def _event(row_id, episode):
    return {"id": row_id, "record_kind": "observed_event", "node": episode,
            "authorized_by": None, "input_data": {"episode_id": episode, "kind": "x"}}


def test_every_floor_is_reported_before_a_marker_and_fails_nothing():
    rows = [_decision(1, mode="strict", episode="e1"), _event(2, "e1"),
            _decision(3, mode="terminal")]
    result = check_rows(rows)
    assert result["ok"] is True
    assert [r[0] for r in result["floors"]["strictness"]["reported"]] == [3]
    assert [r[0] for r in result["floors"]["evidence"]["reported"]] == [3]


def test_an_enforced_strictness_floor_fails():
    rows = [marker(1, fp.LEVEL_ENFORCED, floor=fp.STRICTNESS_FLOOR),
            _decision(2, mode="strict"), _decision(3, mode="terminal")]
    result = check_rows(rows)
    assert result["ok"] is False
    assert result["reasons"] == [result["reasons"][0]]
    assert result["reasons"][0].startswith("strictness floor: entry 3 ")
    assert result["floors"]["strictness"]["enforced"][0][2] == 1


def test_an_enforced_evidence_floor_fails():
    rows = [marker(1, fp.LEVEL_ENFORCED, floor=fp.EVIDENCE_FLOOR),
            _decision(2, episode="e2"), _event(3, "e2"), _decision(4)]
    result = check_rows(rows)
    assert result["ok"] is False and result["reasons"][0].startswith("evidence floor: entry 4 ")


def test_an_enforced_lens_floor_fails():
    record = _record()
    rows = copy.deepcopy(record.rows)
    rows.insert(1, dict(marker(0, fp.LEVEL_ENFORCED), previous_hash=None))
    rows.append(_decision(len(rows) + 1))
    for number, row in enumerate(rows, 1):
        row["id"] = number
    result = floor_findings(rows)
    assert [r[0] for r in result["lens"]["enforced"]] == [len(rows)]
    assert check_rows(rows)["reasons"][0].startswith("lens floor: ")


def _tool_rows(floor, last_output):
    """A sealed export whose first decision raises a floor that a marker
    enforces and whose last decision falls below it."""
    record = _record()
    rows = copy.deepcopy(record.rows)
    rows.insert(1, dict(marker(2, fp.LEVEL_ENFORCED, floor=floor), output=None,
                        timestamp=None, action_type="floor_policy", previous_value=None,
                        applied_value=None, reason="", input_data=None,
                        policy_parameters=None, decision_output=None))
    for number, row in enumerate(rows, 1):
        row["id"] = number
    first, last = rows[2]["decision_output"], rows[3]["decision_output"]
    if floor == fp.STRICTNESS_FLOOR:
        first["reasoning_integrity"] = {"status": "pass", "terminal_gate": None,
                                        "gates": [], "mode": "strict"}
    else:
        rows.insert(3, _event(4, rows[2]["input_data"]["episode_id"]))
        rows[3].update(timestamp=None, action_type="observed_event", previous_value=None,
                       applied_value=None, reason="", data={}, cassette_version=None,
                       policy_parameters=None, decision_output=None)
        rows[4]["id"] = 5
    last.update(last_output)
    return record, _seal(rows)


def test_the_tool_fails_on_an_enforced_strictness_floor():
    """Step 40: the offline tool reads the strictness floor too."""
    import verify_precedent as vp
    record, rows = _tool_rows(fp.STRICTNESS_FLOOR, {"reasoning_integrity": {
        "status": "pass", "terminal_gate": None, "gates": [], "mode": "terminal"}})
    result = vp.check(rows, record.spec)
    assert result["rows"] is None, result["rows"]
    assert result["verdict"] == vp.INCONSISTENT
    # re-sealing moved the hashes the entries cite, so the replay differs too
    assert any(r.startswith("strictness floor: entry 4 ") for r in result["reasons"]), result["reasons"]
    assert any(line.startswith("strictness floor 1 downgraded") for line in vp.report(result))


def test_the_tool_fails_on_an_enforced_evidence_floor():
    """Step 40: the offline tool reads the evidence floor too."""
    import verify_precedent as vp
    record, rows = _tool_rows(fp.EVIDENCE_FLOOR, {})
    result = vp.check(rows, record.spec)
    assert result["rows"] is None, result["rows"]
    assert result["verdict"] == vp.INCONSISTENT
    # re-sealing moved the hashes the entries cite, so the replay differs too
    assert any(r.startswith("evidence floor: entry 5 ") for r in result["reasons"]), result["reasons"]
    assert any(line.startswith("evidence floor . 1 unevidenced") for line in vp.report(result))


# --- step 41: the customer's detector runs them ------------------------------

def _replica(rows, recipient_pub):
    import twin_custody as tc
    return [{"primary_id": row["id"], "previous_hash": row["previous_hash"],
             "current_hash": row["current_hash"], "call_sid": row.get("call_sid"),
             "envelope": tc.seal(tc.canonical_json(row), recipient_pub,
                                 {"replica_id": "r1", "primary_id": row["id"],
                                  "current_hash": row["current_hash"]})}
            for row in rows]


def _detect(rows, lens_specs=(), deep=True, replica_rows=None):
    """The customer's detector over a replica shipped from rows, with the
    primary's feed showing the same rows."""
    import twin_custody as tc
    from twin_detector import OptionADecryptor, run_detection
    priv, pub = tc.generate_recipient_keypair()
    feed = [{"id": row["id"], "previous_hash": row["previous_hash"],
             "current_hash": row["current_hash"], "call_sid": row.get("call_sid"),
             "t": None, "cassette_snapshot": row.get("cassette_snapshot")} for row in rows]
    return run_detection(_replica(rows if replica_rows is None else replica_rows, pub), feed, [],
                         sla_seconds=0, replica_id="r1",
                         decryptor=OptionADecryptor(priv) if deep else None,
                         lens_specs=list(lens_specs))


def test_the_detector_runs_the_replay_on_an_honest_replica():
    record = _record()
    report = _detect(record.rows, [record.spec])
    assert report["verdict"] == "CLEAN", report
    witness = report["witness_checks"]
    assert witness["ran"] is True and witness["ok"] is True
    assert witness["lenses"][0]["replay"]["checked"] == 2


def test_the_detector_catches_a_rewrite_made_before_the_rows_shipped():
    """Every hash matches on both sides, so only the replay can see it."""
    record = _record()
    rows = copy.deepcopy(record.rows)
    record.entry(rows, -1)["status"] = bp.STATUS_CONSISTENT
    rows = _seal(rows)
    report = _detect(rows, [record.spec])
    assert report["counts"]["diverge"] == 0 and report["chain_ok"] is True
    assert report["verdict"] == "FINDINGS"
    assert report["witness_checks"]["reasons"][0].startswith("replay ")


def test_the_detector_fails_an_enforced_floor_with_no_lens_in_hand():
    _, rows = _tool_rows(fp.STRICTNESS_FLOOR, {"reasoning_integrity": {
        "status": "pass", "terminal_gate": None, "gates": [], "mode": "terminal"}})
    report = _detect(rows)
    assert report["verdict"] == "FINDINGS"
    assert report["witness_checks"]["reasons"] == [
        r for r in report["witness_checks"]["reasons"] if r.startswith("strictness floor: ")]


def test_the_detector_says_why_when_the_rows_are_not_the_whole_chain():
    record = _record()
    report = _detect(record.rows, [record.spec], replica_rows=record.rows[1:])
    witness = report["witness_checks"]
    assert witness["ran"] is False and "first row" in witness["why"]
    assert report["verdict"] == "CLEAN"


def test_without_deep_verification_there_is_nothing_to_check():
    record = _record()
    report = _detect(record.rows, [record.spec], deep=False)
    assert report["witness_checks"] is None and report["verdict"] == "CLEAN"


# --- step 43: the opened row is the row its slot names ------------------------

def _detect_split(clear_rows, sealed_rows):
    """A replica whose clear columns and feed come from clear_rows but whose
    envelopes hold sealed_rows, as an operator holding the shipper could."""
    import twin_custody as tc
    from twin_detector import OptionADecryptor, run_detection
    priv, pub = tc.generate_recipient_keypair()
    replica = [{"primary_id": c["id"], "previous_hash": c["previous_hash"],
                "current_hash": c["current_hash"], "call_sid": None,
                "envelope": tc.seal(tc.canonical_json(r), pub,
                                    {"replica_id": "r1", "primary_id": c["id"],
                                     "current_hash": c["current_hash"]})}
               for c, r in zip(clear_rows, sealed_rows)]
    feed = [{"id": c["id"], "previous_hash": c["previous_hash"],
             "current_hash": c["current_hash"], "call_sid": None, "t": None,
             "cassette_snapshot": None} for c in clear_rows]
    return run_detection(replica, feed, [], sla_seconds=0, replica_id="r1",
                         decryptor=OptionADecryptor(priv))


def test_an_opened_row_with_its_own_hashes_is_not_the_slot_row():
    import twin_custody as tc
    record = _record()
    sealed = copy.deepcopy(record.rows)
    sealed[0]["previous_hash"] = "0" * 64
    sealed[0]["current_hash"] = tc.recompute_current_hash(sealed[0])
    report = _detect_split(record.rows, sealed)
    assert report["verdict"] == "FINDINGS"
    assert [d["sub"] for d in report["diverge"]] == ["plaintext_not_the_slot_row"]


def test_an_honest_chain_sealed_under_a_rewritten_chains_hashes_diverges():
    record = _record()
    rewritten = copy.deepcopy(record.rows)
    record.entry(rewritten, -1)["status"] = bp.STATUS_CONSISTENT
    report = _detect_split(_seal(rewritten), record.rows)
    assert report["verdict"] == "FINDINGS" and report["counts"]["diverge"] >= 1


def test_an_opened_row_that_names_no_id_diverges():
    record = _record()
    sealed = copy.deepcopy(record.rows)
    sealed[1]["id"] = None
    report = _detect_split(record.rows, sealed)
    assert [d["primary_id"] for d in report["diverge"]] == [2]


# --- step 44: nothing unhashed, unnumbered or unreadable passes ----------------

def test_a_row_with_no_kind_fails_whatever_column_it_carries():
    record = _record()
    rows = copy.deepcopy(record.rows)
    rows[-1]["output"] = rows[-1].pop("decision_output")
    del rows[-1]["record_kind"]
    result = check_rows(_seal(rows), [record.spec])
    assert result["ok"] is False and "names no record_kind" in result["reasons"][0]


def test_a_marker_that_names_no_id_fails_rather_than_releasing_its_floor():
    rows = [dict(marker(1, fp.LEVEL_ENFORCED, floor=fp.STRICTNESS_FLOOR), id=None),
            _decision(2, mode="strict"), _decision(3, mode="terminal")]
    result = check_rows(rows)
    assert result["ok"] is False and "no integer id" in result["reasons"][0]


def test_entries_under_a_lens_whose_insertion_was_left_out_fail():
    record = _record()
    rows = copy.deepcopy(record.rows[1:])
    for number, row in enumerate(rows, 1):
        row["id"] = number
    result = check_rows(_seal(rows), [record.spec])
    assert result["ok"] is False
    assert "carry entries under this identity but never insert it" in result["reasons"][0]


def test_a_row_the_floors_cannot_read_is_a_failure_not_a_crash():
    import verify_precedent as vp
    record = _record()
    rows = copy.deepcopy(record.rows)
    rows[-1]["node"] = ["mortgage"]
    rows = _seal(rows)
    result = check_rows(rows, [record.spec])
    assert result["ok"] is False and result["reasons"][0].startswith("floors: could not be read")
    assert vp.check(rows, record.spec)["verdict"] == vp.INCONSISTENT


# --- step 45: the opened rows are walked as a chain ----------------------------

def test_a_row_hidden_from_the_replica_and_the_feed_alike_is_a_finding():
    record = _record()
    rows = [record.rows[0], record.rows[2]]
    report = _detect(record.rows, [record.spec], replica_rows=rows)
    assert report["counts"]["missing"] == 1          # the feed still shows it: MISSING
    hidden = _detect_split(rows, rows)               # the feed hides it too
    assert hidden["verdict"] == "FINDINGS"
    assert hidden["witness_checks"]["reasons"][0].startswith("rows: entry 3 TAMPERED")


def test_a_row_still_awaited_inside_the_sla_does_not_fail_the_checks():
    import time

    import twin_custody as tc
    from twin_detector import OptionADecryptor, run_detection
    record = _record()
    priv, pub = tc.generate_recipient_keypair()
    feed = [{"id": r["id"], "previous_hash": r["previous_hash"],
             "current_hash": r["current_hash"], "call_sid": None, "t": time.time(),
             "cassette_snapshot": None} for r in record.rows]
    shipped = [record.rows[0], record.rows[2]]
    report = run_detection(_replica(shipped, pub), feed, [], sla_seconds=600,
                           replica_id="r1", decryptor=OptionADecryptor(priv),
                           lens_specs=[record.spec])
    assert report["verdict"] == "CLEAN" and report["counts"]["pending"] == 1
    assert report["witness_checks"]["ran"] is False
    assert "awaited" in report["witness_checks"]["why"]


def test_an_unsigned_floor_release_after_attestation_is_enforced_is_a_finding():
    def full(row):
        return dict({"action_type": row["record_kind"], "cassette_version": None,
                     "policy_parameters": None, "input_data": None, "reason": "",
                     "previous_value": None, "applied_value": None, "data": {},
                     "decision_output": None}, **{k: v for k, v in row.items() if k != "output"})
    rows = _seal([
        full(marker(1, fp.LEVEL_ENFORCED, floor=fp.STRICTNESS_FLOOR)),
        full(dict(_decision(2, mode="strict"), cassette_version="mortgage-1",
                  policy_parameters={})),
        full({"id": 3, "record_kind": "attestation_policy", "node": "ledger",
              "authorized_by": None,
              "data": {"key_fingerprint": "ab" * 8, "enforced_at": "2026-12-04T00:00:00+00:00"}}),
        full(marker(4, fp.LEVEL_REPORT, floor=fp.STRICTNESS_FLOOR, who="nobody")),
        full(dict(_decision(5, mode="record"), cassette_version="mortgage-1",
                  policy_parameters={})),
    ])
    report = _detect(rows)
    assert report["counts"]["deep_verified"] == 5
    assert report["verdict"] == "FINDINGS"
    assert report["witness_checks"]["reasons"][0].startswith("rows: entry 4 UNATTESTED")

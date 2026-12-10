"""Sentinel's copy of the custodian's checkpoints, on the ledger.

Step 3. Real PostgreSQL. A checkpoint row is hashed through the one shared
fixed form, so verify_chain and the twin recompute it with no per-kind
code. The ledger keeps only a checkpoint the pinned custodian log key
signed, keeps one that contradicts an earlier copy (that is the evidence),
and writes nothing for a repeat.
"""
import pytest

import twin_custody as tc
from canonical_fields import CONTRACT_CANONICAL_FIELDS, CUSTODIAN_CHECKPOINT_RECORD_KIND
from twin_custodian import CustodianState, checkpoint_payload
from Tests.test_floor_policy import _chain, marked_ledger  # noqa: F401  (marked_ledger: fixture)

RECORDER = "sentinel-ops:checkpoint-job"
REPLICA = "replica-ledger-copy"


@pytest.fixture
def custodian(tmp_path):
    state = CustodianState(str(tmp_path / "custodian"))
    state.log({"event": "decrypt", "replica_id": REPLICA, "granted": False})
    return state


def _rows():
    return [r for r in _chain() if r["record_kind"] == CUSTODIAN_CHECKPOINT_RECORD_KIND]


def test_the_record_kind_is_hashed_through_the_one_shared_list():
    assert CONTRACT_CANONICAL_FIELDS[CUSTODIAN_CHECKPOINT_RECORD_KIND] == (
        "custodian_chain", "checkpoint")


def test_a_checkpoint_is_kept_verified_and_recomputed_by_the_twin(marked_ledger, custodian):  # noqa: F811
    cp = custodian.checkpoint(REPLICA)
    result = marked_ledger.record_custodian_checkpoint(cp, custodian.keys["log_sign_pub"],
                                                       RECORDER)
    assert result["status"] == "created"
    assert marked_ledger.verify_chain()["ok"] is True
    rows = _rows()
    assert len(rows) == 1 and rows[0]["authorized_by"] == RECORDER
    assert rows[0]["data"]["custodian_chain"] == REPLICA
    assert rows[0]["data"]["checkpoint"] == cp
    assert tc.recompute_current_hash(rows[0]) == rows[0]["current_hash"]
    assert marked_ledger.get_contract_rows(REPLICA) == []


def test_a_repeat_writes_nothing_and_a_newer_head_is_kept(marked_ledger, custodian):  # noqa: F811
    key = custodian.keys["log_sign_pub"]
    first = custodian.checkpoint(REPLICA)
    marked_ledger.record_custodian_checkpoint(first, key, RECORDER)
    again = custodian.checkpoint(REPLICA)          # same head, later time
    assert marked_ledger.record_custodian_checkpoint(again, key, RECORDER)["status"] == "unchanged"
    custodian.log({"event": "decrypt", "replica_id": REPLICA, "granted": False})
    newer = custodian.checkpoint(REPLICA)
    assert marked_ledger.record_custodian_checkpoint(newer, key, RECORDER)["status"] == "created"
    assert [r["data"]["checkpoint"]["seq"] for r in _rows()] == [first["seq"], newer["seq"]]


def test_a_contradicting_checkpoint_is_kept_as_evidence(marked_ledger, custodian):  # noqa: F811
    key = custodian.keys["log_sign_pub"]
    cp = custodian.checkpoint(REPLICA)
    marked_ledger.record_custodian_checkpoint(cp, key, RECORDER)
    payload = checkpoint_payload(cp["chain"], cp["seq"], "e" * 64, cp["issued_at"] + 1)
    other = {**payload, "sig": tc.sign(payload, custodian.keys["log_sign_priv"])}
    assert marked_ledger.record_custodian_checkpoint(other, key, RECORDER)["status"] == "created"
    assert len(_rows()) == 2
    assert marked_ledger.verify_chain()["ok"] is True


@pytest.mark.parametrize("bad", ["other_key", "edited", "no_recorder", "no_pin"])
def test_a_checkpoint_the_pinned_key_did_not_sign_is_refused(marked_ledger, custodian, bad):  # noqa: F811
    key = custodian.keys["log_sign_pub"]
    cp = custodian.checkpoint(REPLICA)
    recorder = RECORDER
    if bad == "other_key":
        key = tc.generate_signing_keypair()[1]
    elif bad == "edited":
        cp = {**cp, "seq": cp["seq"] + 1}
    elif bad == "no_recorder":
        recorder = " "
    else:
        key = ""
    with pytest.raises(ValueError):
        marked_ledger.record_custodian_checkpoint(cp, key, recorder)
    assert _rows() == []

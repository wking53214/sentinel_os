"""Every self-heal adjustment records why, inside the hash-chained entry."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from governance.drift_core_v1 import DriftSignal
from governance.log_rotation_v1 import LocalDiskAdapter, LogRotationManager
from governance.self_heal_v1 import HealBand, HealRecord, InMemoryParameterStore, heal
from governance.why_explainer import Explanation, WhyExplainer


def _signals():
    return [
        DriftSignal(node="auth", baseline_value=20.0, current_value=500.0,
                    rel_change=24.0, breached=True, n_current=100, reason="auth spike"),
        DriftSignal(node="menu", baseline_value=12.0, current_value=13.0,
                    rel_change=0.08, breached=False, n_current=100, reason="stable"),
        DriftSignal(node="intent", baseline_value=15.0, current_value=30.0,
                    rel_change=1.0, breached=True, n_current=60, reason="intent drift"),
    ]


def _ledger():
    d = tempfile.mkdtemp()
    return LogRotationManager(LocalDiskAdapter(d), seed="815"), LocalDiskAdapter(d)


def test_each_record_carries_its_reason_and_the_ledger_entry_holds_the_same_reason():
    ledger, disk = _ledger()
    records = heal(_signals(), InMemoryParameterStore(), HealBand(4.0, 120.0), ledger)
    assert [r.node for r in records] == ["auth", "intent"]
    chunks = sorted(disk.list_chunks())
    assert len(chunks) == 2
    for rec, cid in zip(records, chunks):
        entry = json.loads(disk.read_chunk(cid))[0]
        assert entry["action"] == "self_heal" and entry["node"] == rec.node
        assert entry["why"] == rec.why
        assert rec.why["source"] == "rule"
        assert rec.why["evidence"]["node"] == rec.node
    assert "clamped" in records[0].why["narrative"]
    assert "clamped" not in records[1].why["narrative"]
    assert ledger.verify()["ok"] is True


def test_editing_a_stored_reason_breaks_the_chain():
    ledger, disk = _ledger()
    heal(_signals(), InMemoryParameterStore(), HealBand(4.0, 120.0), ledger)
    cid = sorted(disk.list_chunks())[0]
    entry = json.loads(disk.read_chunk(cid))
    entry[0]["why"]["narrative"] = "a nicer story"
    disk.write_chunk(cid, json.dumps(entry, sort_keys=True, separators=(",", ":")))
    assert ledger.verify()["ok"] is False


def test_a_supplied_explainer_is_used():
    class Fixed(WhyExplainer):
        def explain(self, **context):
            return Explanation(narrative=f"fixed {context['signal'].node}", factors=[],
                               evidence={}, policy_or_threshold="test")
    ledger, _ = _ledger()
    records = heal(_signals(), InMemoryParameterStore(), HealBand(4.0, 120.0), ledger,
                   explainer=Fixed())
    assert [r.why["narrative"] for r in records] == ["fixed auth", "fixed intent"]


def test_the_values_applied_are_unchanged_by_the_reason():
    ledger, _ = _ledger()
    store = InMemoryParameterStore()
    records = heal(_signals(), store, HealBand(4.0, 120.0), ledger)
    assert [(r.previous, r.proposed, r.applied, r.clamped) for r in records] == [
        (8.0, 500.0, 120.0, True), (8.0, 30.0, 30.0, False)]
    assert store.snapshot() == {("expected_wait", "auth"): 120.0, ("expected_wait", "intent"): 30.0}


def test_a_heal_record_built_the_old_way_still_works():
    r = HealRecord("expected_wait", "auth", 8.0, 50.0, 50.0, False, 1.5, "h")
    assert r.why is None

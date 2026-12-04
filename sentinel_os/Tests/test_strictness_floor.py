"""
Strictness floor: a decision sealed under a weaker epistemic mode than its
node's decisions had been held to is named, unless a named release sits
between them.

The decider names the mode each verdict was judged under and the harness
seals it in the decision's hashed output. The rule
(governance/strictness_floor.py) reads only that. Like the other floors it
is a report until a named floor_policy row says it is enforced.

Run: pytest Tests/test_strictness_floor.py -q
"""
import pytest

from cassettes.mortgage_cassette import MortgageCassette
from epistemic import dit_gate
from governance import floor_policy as fp
from governance.strictness_floor import (DOWNGRADED, MODE_ORDER, mode_of_output,
                                         strictness_floor_findings)
from governance_harness import GovernanceHarness
from Tests.test_floor_policy import (OFFICER, PG_CONFIG, _episode,  # noqa: F401  (marked_ledger: fixture)
                                     marked_ledger, marker)


def decision(row_id, mode, node="mortgage"):
    output = {"approved": True}
    if mode is not None:
        output["reasoning_integrity"] = {"status": "pass", "terminal_gate": None,
                                         "gates": [], "mode": mode}
    return {"id": row_id, "record_kind": "governance_decision", "node": node,
            "authorized_by": None, "output": output}


def found(rows):
    return [(row_id, since) for row_id, _, since in strictness_floor_findings(rows)]


# --- the rule ----------------------------------------------------------------

def test_the_order_is_the_gates_own_three_modes_weakest_first():
    assert MODE_ORDER == (dit_gate.MODE_RECORD, dit_gate.MODE_TERMINAL, dit_gate.MODE_STRICT)


def test_rows_that_name_no_mode_raise_no_floor_and_owe_none():
    assert found([decision(1, None), decision(2, None)]) == []
    assert mode_of_output({"reasoning_integrity": {"mode": "paranoid"}}) is None
    assert mode_of_output(5) is None


def test_a_weaker_mode_after_a_stricter_one_is_named():
    rows = [decision(1, "strict"), decision(2, "strict"), decision(3, "terminal"),
            decision(4, "record"), decision(5, "strict")]
    [(first, detail, since), (second, _, _)] = strictness_floor_findings(rows)
    assert (first, since, second) == (3, None, 4)
    assert "'terminal'" in detail and "held to mode 'strict' since entry 1" in detail


def test_getting_stricter_raises_the_floor_and_is_never_named():
    rows = [decision(1, "record"), decision(2, "terminal"), decision(3, "strict"),
            decision(4, "terminal")]
    assert found(rows) == [(4, None)]


def test_a_decision_naming_no_mode_on_a_node_that_named_one_is_the_weakest_case():
    [(row_id, detail, _)] = strictness_floor_findings([decision(1, "record"), decision(2, None)])
    assert row_id == 2 and "naming no mode" in detail


def test_a_refusal_that_names_no_mode_says_nothing_about_the_mode():
    """The governor failed (an outage, an unreadable answer) and the decision
    failed closed with no prose judged, so its output names no mode. That is
    not a weaker mode: it is not reported and does not lower the floor. An
    approval naming no mode is still the weakest case, and a refusal that
    does name a weaker mode is still reported."""
    failed = decision(2, None)
    failed["output"]["approved"] = False
    assert found([decision(1, "strict"), failed, decision(3, "strict")]) == []
    assert found([decision(1, "strict"), failed, decision(3, None)]) == [(3, None)]
    named = decision(2, "record")
    named["output"]["approved"] = False
    assert found([decision(1, "strict"), named]) == [(2, None)]


def test_the_floor_is_per_node():
    assert found([decision(1, "strict", "mortgage"), decision(2, "record", "banking")]) == []


def test_a_named_release_explains_what_follows_and_an_unnamed_one_does_not():
    release = marker(3, fp.LEVEL_REPORT, floor=fp.STRICTNESS_FLOOR)
    rows = [decision(1, "strict"), decision(2, "record"), release, decision(4, "record"),
            decision(5, "terminal"), decision(6, "record")]
    assert found(rows) == [(2, None), (6, None)]
    unnamed = marker(3, fp.LEVEL_REPORT, floor=fp.STRICTNESS_FLOOR, who="")
    assert found([decision(1, "strict"), unnamed, decision(4, "record")]) == [(4, None)]
    other = marker(3, fp.LEVEL_REPORT)                      # a lens release explains nothing here
    assert found([decision(1, "strict"), other, decision(4, "record")]) == [(4, None)]


def test_enforcement_starts_at_the_named_marker():
    arm = marker(2, fp.LEVEL_ENFORCED, floor=fp.STRICTNESS_FLOOR)
    rows = [decision(1, "strict"), arm, decision(3, "record")]
    assert found(rows) == [(3, 2)]


# --- the mode is sealed --------------------------------------------------------

@pytest.mark.parametrize("mode", list(MODE_ORDER))
def test_the_summary_seals_a_named_mode_and_nothing_else_new(mode):
    verdict = dit_gate.gate_reasoning("The amount is within the stated bound.")
    assert "mode" not in (dit_gate.integrity_summary(verdict) or {})
    verdict["mode"] = mode
    summary = dit_gate.integrity_summary(verdict)
    assert summary["mode"] == mode
    assert set(summary) == {"status", "terminal_gate", "gates", "mode"}
    verdict["mode"] = "paranoid"
    assert "mode" not in dit_gate.integrity_summary(verdict)


def test_the_real_decider_names_the_mode_it_judged_under(monkeypatch):
    from Tests.test_epistemic_dit_gate import _decider
    monkeypatch.delenv(dit_gate.MODE_ENV_VAR, raising=False)
    for given, sealed in ((None, "record"), ("terminal", "terminal"), ("strict", "strict"),
                          ("paranoid", "record")):
        decision = _decider("Risk exceeds the ceiling.", given).safety_check("act", {})
        assert decision["reasoning_integrity"]["mode"] == sealed
        assert dit_gate.integrity_summary(decision["reasoning_integrity"])["mode"] == sealed
    monkeypatch.setenv(dit_gate.MODE_ENV_VAR, "strict")
    decision = _decider("Risk exceeds the ceiling.").safety_check("act", {})
    assert decision["reasoning_integrity"]["mode"] == "strict"


# --- on the real ledger ------------------------------------------------------

class ModeDecider:
    """Stands in for the model decider and names its mode the way
    GovernanceDecider does (integrity["mode"] = current_mode(...))."""

    def __init__(self, mode):
        self.mode = mode

    def safety_check(self, action, details):
        verdict = dit_gate.gate_reasoning("stub: within bounds")
        verdict["mode"] = dit_gate.current_mode(self.mode)
        return {"safe": True, "reasoning": "stub: within bounds", "model_identity": "stub-model",
                "cost": None, "reasoning_integrity": verdict}


def _worker(mode):
    harness = GovernanceHarness(PG_CONFIG, MortgageCassette())
    harness.decider = ModeDecider(mode)
    return harness


def test_a_restart_in_a_weaker_mode_is_reported_then_enforced(marked_ledger):  # noqa: F811
    strict = _worker("strict")
    strict.process(_episode("S-1"), issue_count=1)
    first = strict.ledger.get_decisions(limit=1)[0]
    assert first["output"]["reasoning_integrity"]["mode"] == "strict"
    strict.shutdown()

    weak = _worker("record")
    weak.process(_episode("S-2"), issue_count=1)
    reported_id = weak.ledger.get_decisions(limit=1)[0]["id"]
    before = weak.ledger.verify_chain(mode="audit")
    assert before["ok"] is True
    [reported] = before["downgraded"]
    assert reported.startswith(f"Entry {reported_id}: {DOWNGRADED} (")
    assert f"held to mode 'strict' since entry {first['id']}" in reported

    weak.ledger.record_floor_policy(fp.STRICTNESS_FLOOR, fp.LEVEL_ENFORCED, OFFICER)
    weak.process(_episode("S-3"), issue_count=1)
    violating = weak.ledger.get_decisions(limit=1)[0]["id"]
    after = weak.ledger.verify_chain(mode="audit")
    assert after["ok"] is False and after["downgraded"] == before["downgraded"]
    [violation] = after["violations"]
    assert violation.startswith(f"Entry {violating}: {DOWNGRADED} (")
    assert "the strictness floor has been enforced since entry" in violation

    # the named release is the explanation: what follows is held to nothing
    # until the next decisions set a level again
    weak.ledger.record_floor_policy(fp.STRICTNESS_FLOOR, fp.LEVEL_REPORT, OFFICER)
    weak.process(_episode("S-4"), issue_count=1)
    final = weak.ledger.verify_chain(mode="audit")
    assert len(final["violations"]) == 1 and final["downgraded"] == before["downgraded"]
    weak.shutdown()

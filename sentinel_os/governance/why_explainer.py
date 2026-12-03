"""
why_explainer: a plain-language reason for every self-heal adjustment.

self_heal_v1.heal() changes a live parameter (for example expected_wait at
a queue) when drift breaches. Before this module the ledger entry said what
changed (previous, proposed, applied, clamped) but not why. An Explanation
says why, built ONLY from values the drift and heal pipeline already
computed: the drift signal (node, baseline, current, relative change,
sample count, reason code) and the healing band. Nothing here calls a model
and nothing here is inferred, so the reason cannot say more than the
numbers do.

Ported from the 2026-07-09 sentinel_os_fixes_v2 patch (Drive original,
buried in Graveyard google-drive/2026-12-02-drive-only-work). That patch
also had a ClaudeReasoningExplainer that put a model's own reasoning into
the same slot. It is deliberately not ported: a model's account of its own
decision must not sit in the ledger looking like the system's reason.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List


@dataclass(frozen=True)
class Explanation:
    """Why one decision was made: a narrative, the factors behind it, the
    evidence values, and the policy or threshold that governed it.
    `source` says where the reason came from; this module only makes "rule".
    """
    narrative: str
    factors: List[str]
    evidence: Dict[str, Any]
    policy_or_threshold: str
    source: str = "rule"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "narrative": self.narrative,
            "factors": list(self.factors),
            "evidence": dict(self.evidence),
            "policy_or_threshold": self.policy_or_threshold,
            "source": self.source,
        }


class WhyExplainer(ABC):
    """Anything that turns a heal step's computed values into an Explanation."""

    @abstractmethod
    def explain(self, **context) -> Explanation:
        ...


class RuleBasedExplainer(WhyExplainer):
    """Deterministic: the same inputs always give the same Explanation."""

    def explain(self, signal, band, kind: str, previous: float,
                proposed: float, applied: float, clamped: bool) -> Explanation:
        label = kind.replace("_", " ")
        factors = [
            f"{signal.node} {label} moved from {signal.baseline_value:.1f}s "
            f"baseline to {signal.current_value:.1f}s "
            f"({signal.rel_change:+.0%} change, {signal.n_current} samples, "
            f"reason {signal.reason})"
        ]
        if clamped:
            factors.append(
                f"proposed value {proposed:.1f}s was outside the healing band "
                f"[{band.lo:.1f}s, {band.hi:.1f}s] and was clamped to {applied:.1f}s"
            )
        narrative = (
            f"{label.capitalize()} for {signal.node} set {previous:.1f}s -> "
            f"{applied:.1f}s because the observed value breached the drift threshold"
            + (", and the proposed value was clamped to the healing band" if clamped else "")
            + "."
        )
        return Explanation(
            narrative=narrative,
            factors=factors,
            evidence={
                "node": signal.node,
                "baseline_value": signal.baseline_value,
                "current_value": signal.current_value,
                "rel_change": signal.rel_change,
                "sample_size": signal.n_current,
                "drift_reason_code": signal.reason,
                "band_lo": band.lo,
                "band_hi": band.hi,
                "clamped": clamped,
            },
            policy_or_threshold=f"healing band [{band.lo}, {band.hi}] for kind={kind}",
            source="rule",
        )

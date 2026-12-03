"""No new governance value written into code: the cassette is the source of truth.

Every governance value the engine reads should come from a cassette's typed
declaration (cassette_schema), validated on load. This test scans the
library's Python for the ways a governance value has been hardcoded before,
and fails on any occurrence that is not already recorded in the baseline.

It is a ratchet. The baseline (Tests/fixtures/governance_hardcode_baseline.json)
lists the occurrences that existed when the test was added. A new one fails
the test. A recorded one that has been fixed also fails the test, with a
request to delete it from the baseline, so the list can only shrink.

Ported from test_no_governance_hardcodes_in_codebase in the 2026-07-11
sentinel_item3 cassette-source-of-truth patch on Google Drive (buried in
Graveyard google-drive/2026-12-02-drive-only-work), re-targeted at today's
parameters. The parameter names and the IVR cassette's declared values are
read from the live schema, so a new or changed parameter is covered without
editing this file.

Not scanned: cassettes/ (the declaration site), Tests/ (tests pin values on
purpose), and governance/drift_core_v1.py (it defines DriftPolicy's
defaults; relying on them elsewhere is what the bare DriftPolicy() rule
catches).
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from cassette_capabilities import CAPABILITIES  # noqa: E402
from cassette_loader import CassetteLoader  # noqa: E402
from cassette_schema import KERNEL_REQUIRED_PARAMETERS  # noqa: E402

BASELINE = os.path.join(ROOT, "Tests", "fixtures", "governance_hardcode_baseline.json")
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "venv", ".venv", "node_modules",
             "cassettes", "Tests"}
SKIP_FILES = {os.path.join("governance", "drift_core_v1.py")}


def _parameter_keys():
    keys = set(KERNEL_REQUIRED_PARAMETERS)
    for cap in CAPABILITIES.values():
        keys |= set(getattr(cap, "REQUIRED_PARAMETERS", {}))
    return sorted(keys)


def _num(v):
    v = float(v)
    return rf"{int(v)}(?:\.0+)?" if v.is_integer() else re.escape(repr(v))


def _rules():
    keys = "|".join(map(re.escape, _parameter_keys()))
    rules = [
        ("literal fallback for a cassette parameter",
         re.compile(rf"""(?:\.get|getattr)\([^)]*["'](?:{keys})["']\s*,\s*[-+(\[\d.]""")),
        ("healing band built from literals",
         re.compile(r"HealBand\(\s*(?:lo\s*=\s*)?[-+]?\d")),
        ("governance trigger as a literal comparison",
         re.compile(r"friction_count\s*>=?\s*\d")),
        ("bare DriftPolicy() relying on library defaults",
         re.compile(r"DriftPolicy\(\s*\)")),
        ("drift policy literal",
         re.compile(r"\b(?:metric_q|rel_threshold|min_samples)\s*=\s*[-+]?\d")),
    ]
    params = CassetteLoader().load_cassette("ivr").get_governance_parameters()
    for key, decl in sorted(params.items()):
        value = decl.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if key.startswith("twilio_") and key.endswith("_duration_threshold"):
            rules.append((f"literal {key} ({value})",
                          re.compile(rf"\bduration\w*\s*[<>]=?\s*{_num(value)}\b")))
        elif key == "long_wait_threshold":
            rules.append((f"literal {key} ({value})",
                          re.compile(rf"\bwait\w*(?:\.get\([^)]*\))?\s*[<>]=?\s*{_num(value)}\b")))
    return rules


def _scan():
    rules = _rules()
    found = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if not name.endswith(".py"):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, ROOT)
            if rel in SKIP_FILES:
                continue
            try:
                lines = open(full, encoding="utf-8").read().splitlines()
            except (UnicodeDecodeError, OSError):
                continue
            for line in lines:
                code = line.split("#", 1)[0]
                for label, pattern in rules:
                    if pattern.search(code):
                        found.append({"file": rel.replace(os.sep, "/"), "rule": label,
                                      "line": line.strip()})
    return found


def _key(o):
    return (o["file"], o["rule"], o["line"])


def test_no_new_governance_hardcodes():
    with open(BASELINE, encoding="utf-8") as fh:
        recorded = json.load(fh)["occurrences"]
    found = _scan()
    new = sorted({_key(o) for o in found} - {_key(o) for o in recorded})
    fixed = sorted({_key(o) for o in recorded} - {_key(o) for o in found})
    assert not new, (
        "Governance values belong in the cassette, not in code. New hardcodes:\n"
        + "\n".join(f"  {f}: {r}: {ln}" for f, r, ln in new))
    assert not fixed, (
        "These recorded hardcodes are gone. Delete them from "
        "Tests/fixtures/governance_hardcode_baseline.json:\n"
        + "\n".join(f"  {f}: {r}: {ln}" for f, r, ln in fixed))


def test_the_scan_catches_each_kind_of_hardcode():
    rules = _rules()
    params = CassetteLoader().load_cassette("ivr").get_governance_parameters()
    long_wait = params["long_wait_threshold"]["value"]
    medium = params["twilio_medium_duration_threshold"]["value"]
    samples = [
        'trigger = cfg.get("governance_trigger", 2)',
        "band = HealBand(4.0, 120.0)",
        "if friction_count > 2:",
        "policy = DriftPolicy()",
        "policy = DriftPolicy(metric_q=90.0)",
        f"if duration > {medium}:",
        f"if wait_seconds >= {long_wait}:",
    ]
    for s in samples:
        assert any(p.search(s) for _, p in rules), s
    clean = [
        'trigger = params["governance_trigger"]["value"]',
        "band = HealBand(lo, hi)",
        "if friction_count >= trigger:",
        "policy = DriftPolicy(**cassette_drift)",
    ]
    for s in clean:
        assert not any(p.search(s) for _, p in rules), s


def test_the_scan_follows_the_schema():
    keys = _parameter_keys()
    assert "governance_trigger" in keys and "expected_wait_bounds" in keys
    assert any(k.startswith("twilio_") for k in keys)

"""Sentinel against the CNS it actually has installed: the commit, the
consumer registry CNS keeps for this repository, and the public shapes this
repository relies on.

test_dependency_provenance.py already proves the installed `cns` came from
the pinned address at the pinned ref. A ref here is a tag, and a tag can be
moved: that test would pass on whatever commit the tag names today. These
tests close that and the two other ways the pin can go stale without a
failing import:

  * the commit: the installed commit must be the one requirements.txt
    states the tag names;
  * the registry: CNS lists in cns_composition.consumers.REQUIRED what each
    repository imports, so a CNS change that would break it fails on the
    CNS side. That list is only as good as its agreement with this
    repository's source, which CNS checks only when it has a checkout of
    this repository beside it. Here it is checked on every run, against the
    registry shipped in the pinned package;
  * the shapes: the enum values the ledger writes into hashed rows, the
    refusals the writer and verifiers catch, and the graph fields
    sage_k builds by name.
"""
import json
import re
from importlib import metadata
from pathlib import Path

import pytest

SENTINEL = Path(__file__).resolve().parents[1]
REPO = SENTINEL.parent
REQUIREMENTS = SENTINEL / "requirements.txt"
_PIN = re.compile(r"^cns\s*@\s*git\+(?P<url>\S+?)@(?P<ref>\S+)\s*$", re.M)
_TAG_IS = re.compile(r"\b(?P<tag>v\d+\.\d+\.\d+) = (?P<commit>[0-9a-f]{40})\b")


def _declared():
    """(address, ref, commit) for cns, from requirements.txt alone."""
    text = REQUIREMENTS.read_text(encoding="utf-8")
    pins = _PIN.findall(text)
    assert len(pins) == 1, f"expected one cns pin in requirements.txt, found {pins}"
    url, ref = pins[0]
    if re.fullmatch(r"[0-9a-f]{40}", ref):
        return url, ref, ref
    stated = {m["tag"]: m["commit"] for m in _TAG_IS.finditer(text)}
    assert ref in stated, (f"requirements.txt pins cns at {ref} but states no commit for it "
                           f"(a line of the form '{ref} = <40-hex commit>')")
    return url, ref, stated[ref]


def pin_problems(info, version, url, ref, commit):
    """What is wrong with an installed cns, from pip's direct_url record and
    its version, against the declared address, ref and commit."""
    if info is None:
        return [f"cns {version} came from a package index, not {url}"]
    problems = []
    if info.get("url", "").lower().removesuffix(".git") != url.lower().removesuffix(".git"):
        problems.append(f"cns came from {info.get('url')}, not {url}")
    vcs = info.get("vcs_info") or {}
    if vcs.get("requested_revision") != ref:
        problems.append(f"cns was installed at {vcs.get('requested_revision')}, not {ref}")
    if vcs.get("commit_id") != commit:
        problems.append(f"cns {ref} resolved to commit {vcs.get('commit_id')}, but requirements.txt "
                        f"states {ref} = {commit}: the tag moved, or the statement is stale")
    if ref.startswith("v") and version != ref[1:]:
        problems.append(f"cns reports version {version} but is pinned at {ref}")
    return problems


def test_the_installed_cns_is_the_declared_commit():
    url, ref, commit = _declared()
    dist = metadata.distribution("cns")
    raw = dist.read_text("direct_url.json")
    info = json.loads(raw) if raw else None
    # No local-checkout escape here, unlike test_dependency_provenance.py: a
    # checkout is not the declared commit, and this test says so.
    assert pin_problems(info, dist.version, url, ref, commit) == []


def test_the_declared_commit_is_the_one_this_campaign_verified():
    # Written out by hand from CNS: `git rev-parse v4.4.0^{commit}`. Changing the
    # pin changes this line, deliberately, in the same commit.
    assert _declared()[1:] == ("v4.4.0", "3c3321710eba7549bd13ee4c7e227399e4021722")


_GOOD = {"url": "https://github.com/wking53214/CNS.git",
         "vcs_info": {"vcs": "git", "requested_revision": "v4.4.0",
                      "commit_id": "3c3321710eba7549bd13ee4c7e227399e4021722"}}


@pytest.mark.parametrize("change, expect", [
    ({"vcs_info": dict(_GOOD["vcs_info"], commit_id="0" * 40)}, "the tag moved"),
    ({"vcs_info": dict(_GOOD["vcs_info"], requested_revision="main")}, "installed at main"),
    ({"url": "https://github.com/someone-else/CNS.git"}, "came from"),
])
def test_a_stale_or_foreign_install_is_named(change, expect):
    url, ref, commit = "https://github.com/wking53214/CNS.git", "v4.4.0", _GOOD["vcs_info"]["commit_id"]
    assert pin_problems(_GOOD, "4.4.0", url, ref, commit) == []
    problems = pin_problems(dict(_GOOD, **change), "4.4.0", url, ref, commit)
    assert any(expect in p for p in problems), problems


def test_an_index_install_or_a_version_mismatch_is_named():
    url, ref, commit = "https://github.com/wking53214/CNS.git", "v4.4.0", _GOOD["vcs_info"]["commit_id"]
    assert "package index" in pin_problems(None, "0.1", url, ref, commit)[0]
    assert any("version 4.3.0" in p for p in pin_problems(_GOOD, "4.3.0", url, ref, commit))


# ---------------------------------------------------------------------------
# The consumer registry CNS keeps for this repository
# ---------------------------------------------------------------------------

def test_this_repositorys_cns_imports_are_exactly_what_cns_registers_for_it():
    """Both directions. An import added here without registering it in CNS
    is one CNS can rename unannounced; a registered name no longer imported
    here pins CNS to something nobody needs."""
    from cns_composition import consumers
    assert consumers.scan(REPO) == dict(consumers.REQUIRED["sentinel_os"])


def test_cns_still_provides_everything_registered_for_this_repository():
    from cns_composition import consumers
    assert consumers.missing({"sentinel_os": consumers.REQUIRED["sentinel_os"]}) == []


def test_the_registry_entry_is_the_one_this_campaign_reconciled():
    # By hand, from cns_composition/consumers.py at the pinned commit and from
    # this repository's source: governance/ledger_postgres.py, twin_custody.py,
    # canonical_fields.py (cns.gate) and sage_k/graph_extractor.py (cns.graph).
    from cns_composition import consumers
    assert dict(consumers.REQUIRED["sentinel_os"]) == {
        "cns.gate": ("GateOutcome", "GatePosition", "subject_digest"),
        "cns.graph": ("Edge", "Graph", "Node"),
    }


# ---------------------------------------------------------------------------
# The shapes this repository writes, catches and builds
# ---------------------------------------------------------------------------

def test_the_gate_vocabulary_written_into_hashed_rows_is_unchanged():
    """These strings are inside current_hash on every decision row. A CNS
    release that renamed one would make the writer and a verifier on another
    release disagree about rows that are already written."""
    from cns.gate import GateOutcome, GatePosition
    assert {m.name: m.value for m in GateOutcome} == {
        "PASS": "pass", "RETRY": "retry", "TERMINAL_BREACH": "terminal_breach"}
    assert {m.name: m.value for m in GatePosition} == {"ALPHA": "alpha", "OMEGA": "omega"}


@pytest.mark.parametrize("content", [
    {"x": float("nan")}, {"x": float("inf")}, {"x": float("-inf")},
    {"x": "\ud800"}, {1: "a"}, {"x": b"ab"}, {"x": bytearray(b"ab")},
])
def test_subject_digest_refuses_with_the_error_the_writer_and_verifiers_catch(content):
    """append_decision catches TypeError (and ValueError) to refuse the write;
    the primary verifier and the twin catch TypeError to report the row. A
    refusal raised as anything else would escape all three. The inputs are
    CNS's own published refusals (contracts/digest-vectors.json)."""
    from cns.gate import subject_digest
    with pytest.raises(TypeError):
        subject_digest(content)


def test_the_graph_fields_sage_k_builds_by_name_are_present():
    import dataclasses
    from cns.graph import Edge, Graph, Node
    assert [f.name for f in dataclasses.fields(Node)] == ["id", "kind", "file"]
    assert [f.name for f in dataclasses.fields(Edge)] == ["src", "dst", "kind", "evidence"]
    assert {"nodes", "edges"} <= {f.name for f in dataclasses.fields(Graph)}


def test_an_extracted_edge_keeps_its_ends():
    from sage_k.graph_extractor import extract_graph, graph_to_dict
    graph = graph_to_dict(extract_graph("def caller():\n    callee()\n", "m.py"))
    calls = [e for e in graph["edges"] if e["src"].endswith("caller") and e["dst"].endswith("callee")]
    assert calls, graph["edges"]

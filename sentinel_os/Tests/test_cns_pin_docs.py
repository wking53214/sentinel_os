"""The CNS version the documents name is the version requirements.txt pins.

README.md and docs/GLOSSARY_v1.md each state which CNS release this repo
uses. Those statements drifted (v4.1.0 and v4.3.0 while requirements.txt
pinned v4.4.0) and nothing failed, because the documentation freshness gate
only covers COMPLIANCE.md. This test reads the pin from requirements.txt and
fails when a pin statement in either document names a different release.

It matches only the phrasings these documents use for the pin
(`@vX.Y.Z` beside CNS, `CNS.git@vX.Y.Z`, "pins vX.Y.Z", "Pinned to vX.Y.Z").
A historical version mentioned for another reason (for example the CNS
commit a dated check ran against) is not a pin statement and is not matched.
It is a net, not a proof.
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(ROOT)
REQUIREMENTS = os.path.join(ROOT, "requirements.txt")
DOCS = (os.path.join(REPO, "README.md"),
        os.path.join(REPO, "docs", "GLOSSARY_v1.md"))

_REQ_PIN = re.compile(r"^cns\s*@\s*git\+\S*/CNS\.git@(v\d+\.\d+\.\d+)\s*$", re.M)
_DOC_PIN = re.compile(
    r"CNS`?\]\([^)]*\)\s*`@(v\d+\.\d+\.\d+)`"
    r"|CNS\.git@(v\d+\.\d+\.\d+)"
    r"|\bpins (v\d+\.\d+\.\d+)"
    r"|\bPinned to (v\d+\.\d+\.\d+)")


def _pinned():
    with open(REQUIREMENTS, encoding="utf-8") as fh:
        found = _REQ_PIN.findall(fh.read())
    assert len(found) == 1, f"expected one cns pin in requirements.txt, found {found}"
    return found[0]


def _statements(path):
    with open(path, encoding="utf-8") as fh:
        for number, line in enumerate(fh, 1):
            if "CNS" not in line and "cns" not in line:
                continue
            for match in _DOC_PIN.finditer(line):
                yield number, next(g for g in match.groups() if g)


def test_every_document_pin_statement_names_the_required_release():
    pinned = _pinned()
    wrong = []
    seen = 0
    for path in DOCS:
        for number, version in _statements(path):
            seen += 1
            if version != pinned:
                wrong.append(f"{os.path.relpath(path, REPO)}:{number} names {version}")
    assert seen, "no CNS pin statement found in the documents; the pattern no longer matches them"
    assert not wrong, (f"requirements.txt pins cns {pinned}, but: " + "; ".join(wrong)
                       + ". Update the document, or the pin, so they agree.")

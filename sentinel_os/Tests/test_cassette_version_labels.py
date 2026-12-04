"""Every kernel cassette's version label names exactly one code hash.

A ledger binds a cassette_version to its code hash the first time it sees
it (bind_cassette_version) and refuses a later load that presents the same
label with a different hash. So whenever a kernel cassette's code hash
moves, its label must move too. The hash moves when the cassette's own file
changes and when any module on the shared code-hash surface changes
(cassette_forensics._GOVERNANCE_CODE_MODULES: cassette_capabilities,
regulatory_deck, regulatory_cassette_interface and the rest), even when the
cassette's own behaviour does not.

The table below records, for each kernel cassette, the label it carries and
the code hash that label names. When this test fails, the code hash moved:
give the cassette a new version label (one neither this repo nor GSA-815 has
used under that name, see each cassette's version comments), add a line to
its version comments saying why the hash moved, and record the new label and
hash here. Do not change a recorded hash under an unchanged label.
"""
from pathlib import Path

import pytest

from cassette_forensics import compute_cassette_code_hash
from cassette_loader import CassetteLoader
from cassette_schema import cassette_version_of

# cassette_version (domain:name:version) -> cassette_code_hash
RECORDED_CODE_HASHES = {
    "mortgage:mortgage-v1:1.0.3": "0c3af3116d6155694810b1217138328d16a476399cc06e313341a0f8d93cfd8d",
    "ivr:standard-ivr:2.0.10": "2e1db13606ee2a8ddc22d3a874e1f92eb32b32eb8631fc12dcdc183a3ad743ca",
    "banking:banking-v1:2.0.7": "12f1d74f611d52ca3ade947924a5d5b0582ad7e8306a71b64239abd855ce1a73",
}

_CASSETTE_DIR = Path(__file__).resolve().parent.parent / "cassettes"
_KERNEL_CASSETTES = sorted(p.stem[: -len("_cassette")] for p in _CASSETTE_DIR.glob("*_cassette.py"))


def test_every_kernel_cassette_is_recorded():
    labels = sorted(cassette_version_of(CassetteLoader(str(_CASSETTE_DIR)).load_cassette(name))
                    for name in _KERNEL_CASSETTES)
    assert labels == sorted(RECORDED_CODE_HASHES), (
        "the kernel cassettes' version labels and the recorded table differ. "
        "A new or relabelled cassette needs its label and code hash recorded in "
        "RECORDED_CODE_HASHES; a removed one needs its line removed.")


@pytest.mark.parametrize("name", _KERNEL_CASSETTES)
def test_the_code_hash_has_not_moved_under_its_label(name):
    cassette = CassetteLoader(str(_CASSETTE_DIR)).load_cassette(name)
    label = cassette_version_of(cassette)
    code_hash = compute_cassette_code_hash(cassette)
    assert label in RECORDED_CODE_HASHES, (
        f"{label} is not recorded. Record it with its code hash {code_hash}.")
    assert RECORDED_CODE_HASHES[label] == code_hash, (
        f"the code hash of cassettes/{name}_cassette.py moved under the unchanged "
        f"label {label} (recorded {RECORDED_CODE_HASHES[label]}, now {code_hash}). "
        f"A ledger that bound {label} would refuse this cassette. Bump its version "
        f"label to one not used before, say why in its version comments, and record "
        f"the new label with code hash {code_hash} in RECORDED_CODE_HASHES.")

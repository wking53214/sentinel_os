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
from regulatory_cassette_interface import regulatory_cassette_version_of
from regulatory_cassettes.action_custody import ActionCustodyLens
from regulatory_cassettes.cfpb_reg_b import CFPBRegBLens

# cassette_version (domain:name:version) -> cassette_code_hash
RECORDED_CODE_HASHES = {
    "mortgage:mortgage-v1:1.0.8": "18c5eb68380ef704523801c58d638fba2344a30b8a9e9b65e655029b3da33834",
    "ivr:standard-ivr:2.0.16": "83a2bdc9f181c4299fcc2874cb19ff06fc5190d6ef1226255829ec52827401cb",
    "banking:banking-v1:2.0.11": "b6f32b1b88c5150eca57a1c5a09615089aa52b6a545d9f395dfc37582ee528e1",
    "governed_action:governed-action-v1:1.0.2": "d5dae612489309c46be5f2a73fb543e967a52de2ac30e776047c6de3bb0cd570",
}

# The same promise for the lens this repo ships with a label of its own. The
# Binding Precedent lens has none: whoever configures it names its version.
RECORDED_LENS_CODE_HASHES = {
    "regulatory:cfpb-ecoa-reg-b:1.0.6": "54239c4411ddad4fd33f96d81c24dd58526ea2326ae18b77a324e98538b8e830",
    "regulatory:action-custody:1.0.2": "212124d300336fe5f3fcff9effc95df32bbb5910bd0937f17e6ad0d9c9c6f28e",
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


def test_the_shipped_lens_label_names_one_code_hash():
    assert {regulatory_cassette_version_of(lens): compute_cassette_code_hash(lens)
            for lens in (CFPBRegBLens(), ActionCustodyLens())} \
        == RECORDED_LENS_CODE_HASHES, (
            "the shipped lens's code hash moved. Give it a new default version, say why "
            "beside it, and record the new label and hash here.")

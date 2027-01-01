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
    "mortgage:mortgage-v1:1.0.7": "8822b38ce783f980664094b731f0b3309b66759ac23c3ade9a10ba9cb09ee827",
    "ivr:standard-ivr:2.0.15": "ef97df7e298a65bee668520ed1fd17936e7b812b62118180045f3348c7563b6c",
    "banking:banking-v1:2.0.10": "5e6bda6e6dc05afc6f7ae6b7d928928c03d067f063922681ab17ef649845674d",
    "governed_action:governed-action-v1:1.0.1": "d495eec932f2c1725827031745316834dcdd1d050832be72ca315013e0757810",
}

# The same promise for the lens this repo ships with a label of its own. The
# Binding Precedent lens has none: whoever configures it names its version.
RECORDED_LENS_CODE_HASHES = {
    "regulatory:cfpb-ecoa-reg-b:1.0.5": "23c503f53999c966a5bf0ed90481c0a52a4d80b6ec1afa85e87908c2c84a8ad7",
    "regulatory:action-custody:1.0.1": "6ff83a6ebae9539fce6c9579b9922f1ed9b1c2d2cc1d192b8b020142a1dab59e",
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

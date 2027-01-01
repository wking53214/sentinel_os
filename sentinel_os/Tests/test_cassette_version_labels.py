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
    "mortgage:mortgage-v1:1.0.5": "df18e58e91e6ec99829652e61540cdf2988598cc78bb86a5ca83b8693c282ec3",
    "ivr:standard-ivr:2.0.13": "c7a24fdcd81b7f123f16ab79b8d30732df5d3c3845bf1bc1066dc8c396fd6e96",
    "banking:banking-v1:2.0.9": "c940d93420745a8905845018ab2e4530dd3c6230362b4191245b93b2f10dc5ff",
    "governed_action:governed-action-v1:1.0.0": "0445750ae1cc8169b7db560ad8ae939f8c066ab3718b43789e67bfe80f83e295",
}

# The same promise for the lens this repo ships with a label of its own. The
# Binding Precedent lens has none: whoever configures it names its version.
RECORDED_LENS_CODE_HASHES = {
    "regulatory:cfpb-ecoa-reg-b:1.0.2": "1afba3438dda962a069eeffcf973ee95c2666ae2b9cfe9ec1225c1478cce46e9",
    "regulatory:action-custody:1.0.0": "a4a66b64662fbe11ca48ffe744b113632dd7be2687b3bc0dabb7c310f72db1d9",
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

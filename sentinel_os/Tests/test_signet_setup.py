"""The one-off command that makes SIGNET's keys (scripts/setup_signet.py), with the real SIGNET package.

scripts/check_compose_boundary.sh runs the same command, and SIGNET with what it makes, in the shipped containers.
"""
import json
import os
import subprocess
import sys

import pytest

from governance.signet_attestation import SignetVerifier
from signet.config import load as load_config
from signet.registry import load_registry

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ME = os.geteuid()
WORKER, PERSON = ME + 1, ME + 2


@pytest.fixture
def place(tmp_path):
    for name in ("home", "public", "root"):
        (tmp_path / name).mkdir(mode=0o700)
    return tmp_path


def _setup(place, *more, ledger="acme"):
    done = subprocess.run(
        [sys.executable, "scripts/setup_signet.py", "--ledger", ledger, "--worker-uid", str(WORKER), "--person-uid",
         str(PERSON), "--home", str(place / "home"), "--public-dir", str(place / "public"), "--root-dir",
         str(place / "root"), "--socket", str(place / "s.sock"), *more],
        cwd=_APP, capture_output=True, text=True, timeout=60)
    return done, json.loads(done.stdout) if done.stdout.startswith("{") else None


def _files(place):
    return {str(p.relative_to(place)): p.read_bytes() for p in place.rglob("*") if p.is_file()}


def _verifier(place, settings):
    registry = load_registry((place / "public/registry.json").read_bytes(), settings["ICEBERG_LEDGER_SIGNET_ROOT_KEY"],
                             min_version=int(settings["ICEBERG_LEDGER_SIGNET_MIN_VERSION"]))
    return SignetVerifier(registry, "sentinel-ledger-row", "sentinel-ledger-head")


def test_it_makes_a_signer_production_accepts_and_moves_the_root_key_away(place):
    done, record = _setup(place)
    assert done.returncode == 0, done.stdout + done.stderr
    verifier = _verifier(place, record["settings"])
    assert verifier.ledger == b"acme" and verifier.person_purpose == "sentinel-ledger-person"
    config = load_config(place / "home/config.json")
    assert config.profile == "production"
    assert {name: p.allowed_uids for name, p in config.purposes.items()} == {
        "sentinel-ledger-row": (WORKER,), "sentinel-ledger-person": (PERSON,),
        "sentinel-ledger-head": (WORKER, PERSON)}
    assert sorted(p.name for p in (place / "home/keys").iterdir()) == [
        "head-1.key", "log-1.key", "person-1.key", "row-1.key"]
    assert [p.name for p in (place / "root").iterdir()] == ["root-1.key"]


def test_it_prints_no_private_key(place):
    done, _ = _setup(place)
    private = [text.split(b"\n")[1].decode() for name, text in _files(place).items() if name.endswith(".key")]
    assert len(private) == 5 and not any(key in done.stdout + done.stderr for key in private)


def test_a_second_run_changes_nothing_with_the_root_key_there_or_gone(place):
    _, first = _setup(place)
    before = _files(place)
    assert _setup(place)[1] == first and _files(place) == before
    (place / "root/root-1.key").unlink()
    done, record = _setup(place)
    assert done.returncode == 0 and "not here, as it should be" in record["root_key"]
    assert "ICEBERG_LEDGER_SIGNET_ROOT_KEY" not in record["settings"]
    assert _files(place) == {k: v for k, v in before.items() if k != "root/root-1.key"}


@pytest.mark.parametrize("lost", [
    ("home/keys/log-1.key", "home/keys/row-1.key", "home/keys/person-1.key", "home/keys/head-1.key",
     "home/config.json", "public/registry.json"),
    ("home/config.json", "public/registry.json"),
    ("public/registry.json",),
    (),
])
def test_a_setup_cut_short_is_finished_under_the_same_root_key(place, lost):
    """Every point it can stop at: the files it makes, in order, and the root key not yet moved."""
    _, first = _setup(place)
    os.replace(place / "root/root-1.key", place / "home/keys/root-1.key")
    for name in lost:
        (place / name).unlink()
    done, again = _setup(place)
    assert done.returncode == 0, done.stdout
    assert again["settings"] == first["settings"]
    assert _verifier(place, again["settings"]).ledger == b"acme"
    assert not (place / "home/keys/root-1.key").exists() and (place / "root/root-1.key").exists()


@pytest.mark.parametrize("root_key_gone", [True, False])
def test_it_never_makes_a_second_root_key(place, root_key_gone):
    _setup(place)
    (place / "public/registry.json").unlink()
    if root_key_gone:
        (place / "root/root-1.key").unlink()
    before = _files(place)
    done, record = _setup(place)
    assert done.returncode == 1 and "every signature so far worthless" in record["reason"]
    assert _files(place) == before


def test_it_refuses_a_second_ledger_name(place):
    _setup(place)
    before = _files(place)
    done, record = _setup(place, ledger="other")
    assert done.returncode == 1 and "another ledger" in record["reason"] and _files(place) == before


@pytest.mark.parametrize("more", [("--worker-uid", str(ME)), ("--person-uid", str(ME)), ("--person-uid", str(WORKER))])
def test_it_refuses_one_account_for_two_jobs(place, more):
    done, _ = _setup(place, *more)
    assert done.returncode == 2 and "three different accounts" in done.stderr and not _files(place)


@pytest.mark.parametrize("name", ["", " ", "a\nb", "caf\u00e9"])
def test_it_refuses_a_name_a_label_cannot_carry(place, name):
    done, _ = _setup(place, ledger=name)
    assert done.returncode == 2 and not _files(place)

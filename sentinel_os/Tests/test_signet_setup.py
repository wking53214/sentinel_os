"""The one-off command that makes SIGNET's keys (scripts/setup_signet.py), with the real SIGNET package.

scripts/check_compose_boundary.sh runs the same command, and SIGNET with what it makes, in the shipped containers.
"""
import json
import os
import shutil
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


def test_a_stop_while_a_key_is_written_leaves_no_half_a_key(place):
    (place / "home/.making").mkdir(mode=0o700)
    (place / "home/.making/root-1.key").touch(mode=0o600)
    done, record = _setup(place)
    assert done.returncode == 0 and _verifier(place, record["settings"]).ledger == b"acme"
    assert not (place / "home/.making").exists()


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


def test_it_writes_no_first_registry_over_a_later_one(place):
    """Keys were changed or something was signed, and the registry was lost. Putting the root key back is not enough:
    a new version 1 would forget what was revoked."""
    _setup(place)
    os.replace(place / "root/root-1.key", place / "home/keys/root-1.key")
    (place / "public/registry.json").unlink()
    config = place / "home/config.json"
    first = config.read_text()
    for spoil in (lambda: config.write_text(first.replace("row-1", "row-2")),
                  lambda: (config.write_text(first), (place / "home/signatures.log.1").write_text("x"))):
        spoil()
        before = _files(place)
        done, record = _setup(place)
        assert done.returncode == 1 and "a key that was revoked" in record["reason"] and _files(place) == before


def _lose_everything_private(place):
    shutil.rmtree(place / "home")
    (place / "home").mkdir(mode=0o700)


def _lose_a_key(place):
    (place / "home/keys/person-1.key").unlink()


def _swap_two_keys(place):
    keys = place / "home/keys"
    (keys / "person-1.key").write_bytes((keys / "row-1.key").read_bytes())


def _keep_only_the_config(place):
    shutil.rmtree(place / "home/keys")
    (place / "public/registry.json").unlink()


@pytest.mark.parametrize("damage, why", [
    (_lose_everything_private, "private directory was lost"), (_lose_a_key, "person-1"),
    (_swap_two_keys, "is not the one"), (_keep_only_the_config, "every signature so far worthless")])
def test_it_says_ready_only_when_it_is(place, damage, why):
    _setup(place)
    damage(place)
    before = _files(place)
    done, record = _setup(place)
    assert done.returncode == 1 and why in record["reason"] and _files(place) == before


@pytest.mark.parametrize("more", [("--worker-uid", str(ME + 7)), ("--person-uid", str(ME + 7)), ("--socket", "/x.sock")])
def test_it_refuses_other_accounts_or_another_socket_than_the_first_time(place, more):
    _setup(place)
    before = _files(place)
    done, _ = _setup(place, *more)
    assert done.returncode == 1 and _files(place) == before


def test_everybody_can_read_the_registry_and_nobody_else_a_key(place):
    old = os.umask(0o077)
    try:
        _setup(place)
    finally:
        os.umask(old)
    assert (place / "public/registry.json").stat().st_mode & 0o777 == 0o644
    assert all(p.stat().st_mode & 0o077 == 0 for d in ("home", "root") for p in (place / d).rglob("*"))


def test_a_name_too_long_for_a_label_leaves_nothing_behind(place):
    done, record = _setup(place, ledger="a" * 120)
    assert done.returncode == 1 and "128" in record["reason"] and not _files(place)


@pytest.mark.parametrize("more", [("--worker-uid", str(ME)), ("--person-uid", str(ME)), ("--person-uid", str(WORKER))])
def test_it_refuses_one_account_for_two_jobs(place, more):
    done, _ = _setup(place, *more)
    assert done.returncode == 2 and "three different accounts" in done.stderr and not _files(place)


@pytest.mark.parametrize("name", ["", " ", "a\nb", "caf\u00e9"])
def test_it_refuses_a_name_a_label_cannot_carry(place, name):
    done, _ = _setup(place, ledger=name)
    assert done.returncode == 2 and not _files(place)

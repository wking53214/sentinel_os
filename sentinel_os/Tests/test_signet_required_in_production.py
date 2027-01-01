"""Production signs its ledger through SIGNET and no other way (owner decision 1).

With the shared key, whoever can check a signature can make one, and the writer held it. That stays possible for
development and for reading a ledger that was signed so. It no longer starts a production writer.
"""
import os
import subprocess

import pytest
import yaml

import twin_custody as tc
from Tests.test_runtime_only_writer import _APP, _append, _bootstrap, _open, db, empty  # noqa: F401  (fixtures)
from governance import authorized_by_attestation as att
from governance import signet_attestation as sa
from governance.ledger_postgres import PostgreSQLLedger

# Nothing listens on port 1: a refusal here comes before any database connection.
_NO_DATABASE = dict(host="127.0.0.1", port=1, dbname="iceberg")
_REFUSED = r"^Security Exception: .*signs its ledger through SIGNET"
_SHARED = "a-shared-key-of-this-test"


@pytest.fixture
def production(tmp_path, monkeypatch):
    monkeypatch.setenv("FORTRESS_ENV", "production")
    monkeypatch.setenv(tc.HEAD_ANCHOR_ENV, str(tmp_path / "ledger.anchor"))
    for name in ("ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE", att.ENV_KEY, "POSTGRES_PASSWORD", "PGPASSWORD"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.mark.parametrize("held", ["nothing", att.ENV_KEY, att.ENV_KEY_FILE, att.ENV_KEYS_PREVIOUS])
def test_a_production_writer_without_signet_does_not_start(production, tmp_path, held):
    if held == att.ENV_KEY_FILE:
        (tmp_path / "key").write_text(_SHARED)
        production.setenv(held, str(tmp_path / "key"))
    elif held != "nothing":
        production.setenv(held, _SHARED)
    with pytest.raises(RuntimeError, match=_REFUSED) as raised:
        PostgreSQLLedger(**_NO_DATABASE)
    for name in (sa.ENV_SOCKET, sa.ENV_UID, sa.ENV_REGISTRY, sa.ENV_ROOT_KEY, sa.ENV_MIN_VERSION):
        assert name in str(raised.value)


def test_signets_registry_without_its_socket_does_not_start_a_writer(production, signs_through_signet):
    signs_through_signet()
    production.delenv(sa.ENV_SOCKET)
    with pytest.raises(RuntimeError, match=_REFUSED):
        PostgreSQLLedger(**_NO_DATABASE)
    production.setenv(att.ENV_KEY, _SHARED)  # able to check SIGNET's rows, and to sign with the shared key
    with pytest.raises(RuntimeError, match=_REFUSED):
        PostgreSQLLedger(**_NO_DATABASE)


def test_signet_with_a_shared_key_beside_it_does_not_start(production, signs_through_signet):
    signs_through_signet()
    production.setenv(att.ENV_KEY, _SHARED)
    with pytest.raises(RuntimeError, match="still set"):
        PostgreSQLLedger(**_NO_DATABASE)


def test_signet_under_the_writers_own_account_does_not_start(production, signs_through_signet):
    box = signs_through_signet()
    production.setattr(sa, "_own_account", lambda: box.uid)
    with pytest.raises(RuntimeError, match="one account"):
        PostgreSQLLedger(**_NO_DATABASE)


def test_the_backup_check_gives_the_owner_login_no_way_to_sign(tmp_path):
    """scripts/ledger_backup_verify.sh, with each program it runs replaced by one that writes down what it was given."""
    fakes, seen = tmp_path / "bin", tmp_path / "seen"
    fakes.mkdir()
    for name in ("pg_dump", "createdb", "pg_restore", "dropdb", "python3", "du"):
        (fakes / name).write_text(f'#!/bin/bash\n{{ echo "== {name} $*"; env; }} >> "{seen}"\n')
        (fakes / name).chmod(0o755)
    done = subprocess.run(
        ["bash", "scripts/ledger_backup_verify.sh", str(tmp_path / "out")], cwd=_APP, capture_output=True, text=True,
        env={"PATH": f"{fakes}:/usr/bin:/bin", "POSTGRES_PASSWORD": "o", "ICEBERG_LEDGER_RUNTIME_PASSWORD": "r",
             sa.ENV_SOCKET: "/run/signet/signet.sock", att.ENV_KEY: _SHARED}, timeout=30)
    assert done.returncode == 0, done.stderr
    ran = {part.split(" ", 1)[0]: part for part in seen.read_text().split("== ")[1:] if "verify_ledger" not in part}
    for name in ("pg_dump", "createdb", "pg_restore", "dropdb", "python3"):
        assert sa.ENV_SOCKET not in ran[name] and att.ENV_KEY not in ran[name], name


@pytest.mark.parametrize("profile", [None, "staging", "development"])
def test_outside_production_the_shared_key_still_signs(db, monkeypatch, profile):  # noqa: F811
    if profile is None:
        monkeypatch.delenv("FORTRESS_ENV", raising=False)
    else:
        monkeypatch.setenv("FORTRESS_ENV", profile)
    ledger = _open(db[0])
    assert _append(ledger) and ledger.verify_chain()["ok"]
    ledger.close()


def test_a_ledger_signed_with_the_shared_key_moves_to_signet_and_every_row_still_checks(
        db, production, signs_through_signet):  # noqa: F811
    name, run = db
    with production.context() as before:
        before.delenv("FORTRESS_ENV")
        before.setenv(att.ENV_KEY, _SHARED)
        old = _open(name)
        old.bind_cassette_version("d:c:1", "a" * 64, "b" * 64)
        old.close()
    signs_through_signet()
    production.setenv(att.ENV_KEYS_PREVIOUS, _SHARED)
    ledger = _open(name)
    ledger.bind_cassette_version("d:c:2", "c" * 64, "d" * 64)
    result = ledger.verify_chain()
    ledger.close()
    assert result["ok"], result
    signed = [sig.split(".")[0] for (sig,) in run(
        "SELECT authorized_by_sig FROM ledger_entries WHERE record_kind = 'cassette_binding' ORDER BY id")]
    assert signed[0] != "abv4" and signed[-1] == "abv4"


def test_a_reader_may_hold_the_old_shared_key_and_must_hold_something(db, production):  # noqa: F811
    """An auditor of a ledger that was signed with one. It can write nothing."""
    name, run = db
    with production.context() as before:
        before.delenv("FORTRESS_ENV")
        before.setenv(att.ENV_KEY, _SHARED)
        before.delenv(tc.HEAD_ANCHOR_ENV)
        _open(name).close()
    production.setenv(tc.HEAD_ANCHOR_ENV, os.devnull + ".none")
    with pytest.raises(RuntimeError, match=_REFUSED):
        _open(name, read_only=True, append_policy_marker=False, defer_anchor_check=True)
    production.setenv(att.ENV_KEY, _SHARED)
    audit = _open(name, read_only=True, append_policy_marker=False, defer_anchor_check=True)
    there = run("SELECT count(*) FROM ledger_entries")
    assert not _append(audit) and run("SELECT count(*) FROM ledger_entries") == there
    audit.close()


def test_the_bootstrap_never_holds_the_way_to_ask_signet(empty):  # noqa: F811
    done, _ = _bootstrap(empty[0], FORTRESS_ENV="production", ICEBERG_LEDGER_ATTESTATION_KEY=None,
                         ICEBERG_LEDGER_SIGNET_SOCKET="/run/signet/signet.sock")
    assert done.returncode == 2 and "never share a process" in done.stderr


# --- the shipped compose file (run for real by scripts/check_compose_boundary.sh) ---

with open(os.path.join(_APP, "docker-compose.yml"), encoding="utf-8") as _compose:
    _SERVICES = yaml.safe_load(_compose)["services"]


def _volumes(service):
    return {v.split(":")[0]: v.split(":")[1:] for v in _SERVICES[service].get("volumes", [])}


def test_no_service_is_given_a_shared_signing_key():
    assert not [name for name, service in _SERVICES.items()
                for key in service.get("environment", {}) if key in (att.ENV_KEY, att.ENV_KEY_FILE)]


def test_only_signet_and_its_setup_reach_the_keys_and_no_standing_service_the_root_key():
    assert {name for name in _SERVICES if "signet_private" in _volumes(name)} == {"signet", "signet-setup"}
    assert {name for name in _SERVICES if "signet_root" in _volumes(name)} == {"signet-setup"}
    assert _SERVICES["signet-setup"]["profiles"] == ["bootstrap"] and _SERVICES["signet-setup"]["restart"] == "no"
    assert not any("signet-setup" in service.get("depends_on", {}) for service in _SERVICES.values())


def test_signet_has_its_own_account_and_no_network_and_the_worker_reads_only():
    for name in ("signet", "signet-setup"):
        assert _SERVICES[name]["user"] == "1001:1001" and _SERVICES[name]["network_mode"] == "none"
    worker = _SERVICES["worker"]
    assert "user" not in worker and worker["security_opt"] == ["no-new-privileges:true"]
    assert str(worker["environment"][sa.ENV_UID]) == "1001"
    assert _volumes("worker")["signet_socket"] == ["/run/signet", "ro"]
    assert _volumes("worker")["signet_public"] == ["/var/lib/signet-public", "ro"]
    assert worker["depends_on"]["signet"] == {"condition": "service_healthy"}


def test_the_image_accounts_are_the_ones_the_setup_gives_signatures_to():
    with open(os.path.join(_APP, "Dockerfile"), encoding="utf-8") as handle:
        made = handle.read()
    for uid, name in ((1000, "iceberg"), (1001, "signet"), (1002, "operator")):
        line = next(row for row in made.splitlines() if f"--uid {uid} " in row)
        assert line.rstrip(" \\").endswith(name)
    with open(os.path.join(_APP, "scripts/setup_signet.py"), encoding="utf-8") as handle:
        setup = handle.read()
    assert '"--worker-uid", type=int, default=1000' in setup and '"--person-uid", type=int, default=1002' in setup

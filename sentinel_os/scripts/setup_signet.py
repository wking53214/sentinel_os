#!/usr/bin/env python3
"""Make the keys, the config and the registry SIGNET signs a ledger with, then exit.

Run once, by a person, under SIGNET's own account and never the worker's, before the first start:

    python3 scripts/setup_signet.py --ledger acme-lending
    docker compose run --rm signet-setup --ledger acme-lending

It makes five keys: one for the ledger's rows, one for what a named person did, one for the head anchor, one for
SIGNET's own log, and the root key, which says which of the others are to be believed. SIGNET never needs the root key
to sign, so this moves it to a directory of its own (--root-dir). Copy it from there to somewhere offline, twice, and
delete it there. Whoever holds it can make every checker believe a key of their own; lose it and no key can be changed
or revoked again.

It prints one JSON record with no secret in it. `settings` in that record is what the worker and every checker need.
Take the root public key from there, not from a file beside the registry: it is what the registry is checked against.

Safe to run again. It finishes a setup that was cut short, and replaces nothing that is there. "ready" means it checked:
every key is there and is the one the registry lists, for this ledger name and these accounts. It writes a registry
only where nothing was ever signed: a lost one has to come back from a copy.

Exit codes: 0 ready, 1 refused or failed, 2 wrong usage.
"""
import argparse
import json
import os
import subprocess  # nosec B404 -- runs this interpreter's own signet, with fixed arguments
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT, LOG = "root-1", "log-1"
KEYS = {"row": "row-1", "person": "person-1", "head": "head-1"}
REGISTRY = "registry.json"
#: SIGNET's production profile wants a limit for each purpose. These stop a flood. They are far above what one ledger
#: writes, which is one row at a time.
RATE = {"signatures": 30000, "window_ms": 60000}


class Refused(Exception):
    """What is there is not something this may add to."""


def _sync(directory: Path) -> None:
    """Have the names in a directory on the disk, and not only the files they name."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _whole(path: Path, text: str) -> None:
    """Write a new private file whole or not at all."""
    part = path.with_name(f".{path.name}.part")
    part.unlink(missing_ok=True)
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, path)
    _sync(path.parent)


def _config(args) -> dict:
    from governance.signet_attestation import HEAD_LABEL, PERSON_LABEL, ROW_LABEL
    worker, person = [args.worker_uid], [args.person_uid]

    def purpose(name, label, uids):
        return {"key_id": KEYS[name], "label": f"{label.decode()}{args.ledger}\n", "allowed_uids": uids, "rate": RATE}
    return {
        "schema": "signet-config/1", "profile": "production", "socket": str(args.socket),
        "keys_dir": str(args.home / "keys"), "log": str(args.home / "signatures.log"),
        "registry_key_id": ROOT, "log_key_id": LOG,
        "max_connections": 64, "max_connections_per_account": 16, "rotate_bytes": 64 << 20,
        "purposes": {"sentinel-ledger-row": purpose("row", ROW_LABEL, worker),
                     "sentinel-ledger-person": purpose("person", PERSON_LABEL, person),
                     "sentinel-ledger-head": purpose("head", HEAD_LABEL, worker + person)}}


def _check(args, wanted: dict, config: Path, registry: Path) -> dict:
    """What is there is whole, is what was asked for, and is what the registry says. Returns the registry's body."""
    from signet.config import load as load_config
    from signet.keys import load as load_key
    from signet.registry import public_key_hex

    if not config.exists():
        raise Refused(f"{registry} is there and {config} is not: SIGNET's private directory was lost. Restore it from "
                      f"its backup")
    there = load_config(config)
    for name, want in wanted["purposes"].items():
        found = there.purposes.get(name)
        if found is None or found.label.decode() != want["label"]:
            raise Refused(f"{config} is for another ledger: {name} is {found and found.label.decode()!r}")
        if sorted(found.allowed_uids) != sorted(want["allowed_uids"]):
            raise Refused(f"{config} lets the accounts {list(found.allowed_uids)} use {name}, and not "
                          f"{want['allowed_uids']}")
    if str(there.socket) != wanted["socket"]:
        raise Refused(f"{config} says the socket is {there.socket}, and not {wanted['socket']}")
    body = json.loads(registry.read_text(encoding="ascii"))["registry"]
    current = {(k["purpose"], k["public_key"]) for k in body["keys"] if k["status"] == "current"}
    for name, key_id in [("signet-log", there.log_key_id), *((p.name, p.key_id) for p in there.purposes.values())]:
        if (name, public_key_hex(load_key(there.keys_dir, key_id))) not in current:
            raise Refused(f"the key {key_id} is not the one {registry} lists for {name}")
    return body


def _first(args, wanted: dict, config: Path, registry: Path) -> None:
    """Make the keys, the config and version 1 of the registry, or finish doing so. Only where nothing was signed."""
    from signet.keys import generate

    keys, making = args.home / "keys", args.home / ".making"
    root = keys / f"{ROOT}.key"
    made = [k for k in (LOG, *KEYS.values()) if (keys / f"{k}.key").exists()]
    used = sorted(args.home.glob("signatures.log*")) or (
        config.exists() and json.loads(config.read_text(encoding="ascii")) != wanted)
    if used or (not root.exists() and (made or config.exists() or (args.root_dir / f"{ROOT}.key").exists())):
        raise Refused(f"something was set up here before, and the registry {registry} is gone. Making it again could "
                      f"make every signature so far worthless, or bring back a key that was revoked. Put the newest "
                      f"registry back. If nothing was ever signed, and only then, start over with empty directories")
    keys.mkdir(mode=0o700, exist_ok=True)
    making.mkdir(mode=0o700, exist_ok=True)
    for key_id in (ROOT, LOG, *KEYS.values()):  # the root key first: its absence then always means it was moved
        if not (keys / f"{key_id}.key").exists():
            (making / f"{key_id}.key").unlink(missing_ok=True)
            generate(making, key_id)  # made aside and moved in whole: a stop halfway leaves no half a key
            os.replace(making / f"{key_id}.key", keys / f"{key_id}.key")
    making.rmdir()
    _sync(keys)
    if not config.exists():
        _whole(config, json.dumps(wanted, indent=1) + "\n")
    done = subprocess.run([sys.executable, "-m", "signet", "registry", "--config", str(config), "--out",
                           str(registry)], capture_output=True, text=True, timeout=60)  # nosec B603
    if done.returncode:
        raise Refused(f"signet registry: {done.stderr.strip()}")


def setup(args) -> dict:
    from signet.keys import load as load_key
    from signet.names import check_label
    from signet.registry import public_key_hex

    keys, config, registry = args.home / "keys", args.home / "config.json", args.public_dir / REGISTRY
    wanted = _config(args)
    for purpose in wanted["purposes"].values():
        check_label(purpose["label"])
    if not registry.exists():
        _first(args, wanted, config, registry)
    body = _check(args, wanted, config, registry)
    registry.chmod(0o644)  # it is public, and the worker and every checker read it under another account
    here, away = keys / f"{ROOT}.key", args.root_dir / f"{ROOT}.key"
    if here.exists():
        if not away.exists():
            _whole(away, here.read_text(encoding="ascii"))
        if public_key_hex(load_key(args.root_dir, ROOT)) != public_key_hex(load_key(keys, ROOT)):
            raise Refused(f"{here} and {away} are two different root keys")
        here.unlink()
    settings = {"ICEBERG_LEDGER_SIGNET_MIN_VERSION": str(body["version"])}
    if away.exists():
        settings["ICEBERG_LEDGER_SIGNET_ROOT_KEY"] = public_key_hex(load_key(args.root_dir, ROOT))
        root = f"{away}: copy it offline, twice, then delete it here"
    else:
        root = "not here, as it should be. Its public half was printed when it was made"
    return {"registry": str(registry), "settings": settings, "root_key": root}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ledger", required=True, help="this ledger's name; it is in every signature, and stays")
    ap.add_argument("--worker-uid", type=int, default=1000, help="the account number the worker runs as")
    ap.add_argument("--person-uid", type=int, default=1002,
                    help="the account number people's commands run as; only it may sign what a person did")
    ap.add_argument("--home", type=Path, default=Path("/var/lib/signet"), help="SIGNET's private directory")
    ap.add_argument("--public-dir", type=Path, default=Path("/var/lib/signet-public"), help="for the registry")
    ap.add_argument("--root-dir", type=Path, default=Path("/var/lib/signet-root"), help="for the root key")
    ap.add_argument("--socket", type=Path, default=Path("/run/signet/signet.sock"))
    args = ap.parse_args(argv)
    if not args.ledger.strip() or not args.ledger.isascii() or not args.ledger.isprintable():
        ap.error("--ledger is a name in plain printable letters")
    if len({args.worker_uid, args.person_uid, os.geteuid()}) != 3:
        ap.error(f"the worker ({args.worker_uid}), the people ({args.person_uid}) and SIGNET (this account, "
                 f"{os.geteuid()}) need three different accounts: one that is two of them can sign as both")
    record = {"action": "signet_setup", "ledger": args.ledger, "signet_uid": os.geteuid()}
    try:
        record.update(result="ready", **setup(args))
    except Exception as exc:  # noqa: BLE001 -- reported, and the exit code says it
        record.update(result="refused", reason=f"{type(exc).__name__}: {exc}")
    print(json.dumps(record, indent=1))
    return 0 if record["result"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())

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

Safe to run again. It finishes a setup that was cut short, and replaces nothing that is there. It refuses a second
ledger name, and it refuses to make a new root key where other keys are left: every signature so far would stop
counting.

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


def setup(args) -> dict:
    from signet.config import load as load_config
    from signet.keys import generate, load as load_key
    from signet.registry import public_key_hex

    keys, config, registry = args.home / "keys", args.home / "config.json", args.public_dir / REGISTRY
    keys.mkdir(mode=0o700, exist_ok=True)
    wanted = _config(args)
    if config.exists():
        there = {name: p.label.decode() for name, p in load_config(config).purposes.items()}
        if there.get("sentinel-ledger-row") != wanted["purposes"]["sentinel-ledger-row"]["label"]:
            raise Refused(f"{config} is for another ledger: {there}")
    here, away = keys / f"{ROOT}.key", args.root_dir / f"{ROOT}.key"
    if not registry.exists():
        others = [k for k in (LOG, *KEYS.values()) if (keys / f"{k}.key").exists()]
        if not here.exists() and (others or away.exists()):
            raise Refused(f"there are keys here, but neither the registry {registry} nor the root key in {keys}. A new "
                          f"root key would make every signature so far worthless. Put the registry back, or the root "
                          f"key to write it again")
        for key_id in (ROOT, LOG, *KEYS.values()):  # the root key first: its absence then always means it was moved
            if not (keys / f"{key_id}.key").exists():
                generate(keys, key_id)
        if not config.exists():
            _whole(config, json.dumps(wanted, indent=1) + "\n")
        done = subprocess.run([sys.executable, "-m", "signet", "registry", "--config", str(config), "--out",
                               str(registry)], capture_output=True, text=True, timeout=60)  # nosec B603
        if done.returncode:
            raise Refused(f"signet registry: {done.stderr.strip()}")
    if here.exists():
        if not away.exists():
            _whole(away, here.read_text(encoding="ascii"))
        if public_key_hex(load_key(args.root_dir, ROOT)) != public_key_hex(load_key(keys, ROOT)):
            raise Refused(f"{here} and {away} are two different root keys")
        here.unlink()
    settings = {"ICEBERG_LEDGER_SIGNET_MIN_VERSION": str(json.loads(registry.read_text())["registry"]["version"])}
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

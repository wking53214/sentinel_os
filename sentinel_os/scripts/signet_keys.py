#!/usr/bin/env python3
"""Replace a key SIGNET signs the ledger with, or cancel one that was stolen.

Run by a person, under SIGNET's own account, with the root key put back for the moment (DEPLOYMENT.md, "Changing or
cancelling a key"):

    python3 scripts/signet_keys.py --name row --to row-2
    python3 scripts/signet_keys.py --name row --to row-2 --revoke-old --held-until 1234:<that row's hash>
    python3 scripts/signet_keys.py --name row --to row-2 --revoke-old --nothing-counts

Without --revoke-old the old key signs no more and what it signed keeps counting.

With it the old key is cancelled, for good, and one question has to be answered: which of its signatures were still
honest? --held-until names the newest row known to be. Rows up to it keep counting, and only in the chain where that row
has that hash; every later one signed with that key is a violation. Choose too late and some forgeries count; choose too
early and honest rows do not. --nothing-counts says none of them is to be believed.

It makes the new key, publishes the next registry, then points SIGNET at the new key, in that order, so that no
signature is ever made that a checker with the new registry would refuse. Run it again with the same words if it was cut
short. Then: restart SIGNET, set ICEBERG_LEDGER_SIGNET_MIN_VERSION everywhere to the version printed, and take the root
key away again. Until every checker has the new version, a checker with the old registry believes the old key.

It reads no old key, so it is also the way back when SIGNET's keys are lost and its config is not: once for each of row,
person, head and log (which signs SIGNET's own log).

Exit codes: 0 done, 1 refused, 2 wrong usage.
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PURPOSES = {"row": "sentinel-ledger-row", "person": "sentinel-ledger-person", "head": "sentinel-ledger-head",
            "log": "signet-log"}


def change(args) -> dict:
    from governance.signet_registry import cut_for, publish_next
    from scripts.setup_signet import _whole
    from signet.keys import generate, load as load_key
    from signet.registry import next_body, public_key_hex

    purpose, config_path = PURPOSES[args.name], args.home / "config.json"
    config = json.loads(config_path.read_text(encoding="ascii"))
    keys = Path(config["keys_dir"])
    spec, field = (config, "log_key_id") if args.name == "log" else (config["purposes"][purpose], "key_id")
    made = keys / f"{args.to}.key"
    public = public_key_hex(load_key(keys, args.to)) if made.exists() else None
    cancelled = []

    def build(now):
        nonlocal public, cancelled
        was = now.current(purpose)
        if was is None or was.key_id != spec[field] and was.key_id != args.to:
            raise ValueError(f"{config_path} signs {purpose} with {spec[field]!r}, and the registry says "
                             f"{was and was.key_id!r}: these two are not of one setup")
        old = spec[field]
        if old == args.to:
            old = args.old or old
        if args.old and args.old != old:
            raise ValueError(f"this would cancel {old!r}, which signs now, and not {args.old!r}. To cancel {args.old!r}, "
                             f"give the key in use as --to")
        cancelled = [old] if args.revoke_old else []
        entry = now.entry(old)
        if old == args.to or entry is None or entry.purpose != purpose:
            raise ValueError(f"{args.to!r} is the key in use already. To cancel an older one now, name it with --old")
        if entry.status == "revoked":
            if args.revoke_old and now.purposes.get(next(iter(cut_for(old, args.held_until)), "")) \
                    == next(iter(cut_for(old, args.held_until).values()), None):
                raise _Done(now.version)
            raise ValueError(f"{old!r} is revoked already, and that is not taken back or changed")
        if was.key_id == args.to and not args.revoke_old:
            raise _Done(now.version)
        public = public or generate(keys, args.to)
        cut = cut_for(old, args.held_until)
        return next_body(now, cut, {purpose: (args.to, public)}, revoke=cancelled,
                         approvals=now.approvals)

    try:
        version = publish_next(args.registry, args.root_dir, args.root_key_id, build, args.current_version)
    except _Done as done:
        version = done.version
    if spec[field] != args.to:
        spec[field] = args.to
        _whole(config_path, json.dumps(config, indent=1) + "\n")
    return {"signs_with": args.to, "cancelled": cancelled, "registry": str(args.registry),
            "settings": {"ICEBERG_LEDGER_SIGNET_MIN_VERSION": str(version)},
            "now": ["restart SIGNET", "set the version above everywhere a worker or a checker runs",
                    "delete the root key here"]}


class _Done(Exception):
    """The registry says it all already: only the config may be left to do."""

    def __init__(self, version: int) -> None:
        self.version = version


def main(argv=None) -> int:
    from governance.signet_registry import held_until, one_at_a_time
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", choices=sorted(PURPOSES), required=True, help="what the key signs")
    ap.add_argument("--to", required=True, help="a name for the new key that was never used")
    ap.add_argument("--old", help="the key to cancel, when --to is in use already")
    ap.add_argument("--revoke-old", action="store_true", help="the old key was stolen, or may have been")
    until = ap.add_mutually_exclusive_group()
    until.add_argument("--held-until", type=held_until, metavar="ROW:HASH", help="the newest row known to be honest")
    until.add_argument("--nothing-counts", action="store_true", help="believe nothing the old key signed")
    ap.add_argument("--home", type=Path, default=Path("/var/lib/signet"))
    ap.add_argument("--registry", type=Path, default=Path("/var/lib/signet-public/registry.json"))
    ap.add_argument("--root-dir", type=Path, default=Path("/var/lib/signet-root"))
    ap.add_argument("--root-key-id", default="root-1")
    ap.add_argument("--current-version", type=int, help="the registry version in use now. Needed where "
                    "ICEBERG_LEDGER_SIGNET_MIN_VERSION is not set; an older copy of the registry is refused")
    args = ap.parse_args(argv)
    if args.revoke_old != bool(args.held_until or args.nothing_counts):
        ap.error("--revoke-old goes with --held-until or --nothing-counts: which of its signatures still count?")
    if args.name in ("head", "log") and args.held_until:
        ap.error("neither the head anchor nor SIGNET's log is made of rows: cancel the key with --nothing-counts. After "
                 "that for the head, a person checks the ledger and seals it again "
                 "(scripts/accept_and_reseal_anchor.py)")
    record = {"action": "signet_key_change", "signs": args.name}
    try:
        with one_at_a_time(args.registry):    # SIGNET's config is part of the change
            record.update(result="done", **change(args))
    except Exception as exc:  # noqa: BLE001 -- reported, and the exit code says it
        record.update(result="refused", reason=f"{type(exc).__name__}: {exc}")
    print(json.dumps(record, indent=1))
    return 0 if record["result"] == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())

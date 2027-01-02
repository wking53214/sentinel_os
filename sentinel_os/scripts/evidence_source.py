#!/usr/bin/env python3
"""Evidence sources: the systems that sign a case before Sentinel records it (governance/source_statement.py).

Two different people run this, on two different machines.

The source, where its own system runs. Its private key never leaves there, and never comes near the worker:

    python3 scripts/evidence_source.py keygen --keys-dir ~/source-keys --key-id bank-1
    python3 scripts/evidence_source.py sign   --keys-dir ~/source-keys --key-id bank-1 --source core_banking \\
        --ledger acme-lending --sequence 1041 case.json > signed.json

Whoever holds SIGNET's root key, with that key and a copy of the registry, offline:

    python3 scripts/evidence_source.py register --registry registry.json --root-dir /mnt/root --source core_banking \\
        --role observer --key-id bank-1 --public-key <64 hex> --current-version 3
    python3 scripts/evidence_source.py revoke   --registry registry.json --root-dir /mnt/root --key-id bank-1 \\
        --held-until 1234:<that row's hash> --current-version 4

Roles: an `observer` saw what it states and gives the case as a whole. An `actor` (a decision engine, an AI) may only
state its own claims. A source's second key replaces its first, which keeps checking what it signed. Revoking a stolen
key asks which of its statements still count, as scripts/signet_keys.py does: those up to a named row, or none.

`register` and `revoke` write the next version of the registry in place of the file given. Then put it where the worker
and every checker read it, and raise ICEBERG_LEDGER_SIGNET_MIN_VERSION everywhere to the version printed: until then an
older copy is still accepted. To make a source's signature required, a person records the floor:

    python3 scripts/record_floor_policy.py --floor source --level enforced --by "compliance:m.alvarez"

Exit codes: 0 done, 1 refused, 2 wrong usage.
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _registry(args) -> dict:
    """Register or revoke: the next version, signed with the root key, in place of the file."""
    from governance.signet_attestation import ROW_LABEL
    from governance.signet_registry import cut_for, one_at_a_time, publish_next
    from governance.source_statement import PURPOSE, label_for
    from signet.names import check_label, check_name
    from signet.registry import next_body

    def revoke(before):
        entry = before.entry(args.key_id)
        if entry is None or not entry.purpose.startswith(PURPOSE):
            raise ValueError(f"{args.key_id!r} is not the key of a source in {args.registry}")
        if entry.status == "revoked":
            raise ValueError(f"{args.key_id!r} is revoked already, and that is not taken back or changed")
        return next_body(before, cut_for(args.key_id, args.held_until), {}, revoke=[args.key_id],
                         approvals=before.approvals)

    def register(before):
        rows = [label for label in before.purposes.values() if label.startswith(ROW_LABEL)]
        if len(rows) != 1:
            raise ValueError(f"{args.registry} names {len(rows)} ledgers, and a source is registered for one")
        purpose = check_name("source's purpose", PURPOSE + args.source)
        label = check_label(label_for(args.role, args.source, rows[0][len(ROW_LABEL):-1].decode("ascii")))
        if before.purposes.get(purpose, label) != label:
            raise ValueError(f"{args.source!r} is registered already, in the other role: what it signed would change "
                             f"its meaning. Register it under another name")
        return next_body(before, {purpose: label}, {purpose: (args.key_id, args.public_key)},
                         approvals=before.approvals)

    with one_at_a_time(args.registry):
        version = publish_next(args.registry, args.root_dir, args.root_key_id,
                               revoke if args.command == "revoke" else register, current=args.current_version)
    return {"registry": str(args.registry), "settings": {"ICEBERG_LEDGER_SIGNET_MIN_VERSION": str(version)}}


def _keygen(args) -> dict:
    from signet.keys import generate
    args.keys_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    return {"key_id": args.key_id, "public_key": generate(args.keys_dir, args.key_id)}


def _sign(args) -> dict:
    from governance.source_statement import OBSERVER, sign
    from signet.keys import load as load_key
    payload = json.loads(args.submission.read_text(encoding="utf-8"))
    signed = sign(payload, source=args.source, role=args.role, ledger=args.ledger,
                  key=load_key(args.keys_dir, args.key_id), key_id=args.key_id, sequence=args.sequence,
                  whole=args.role == OBSERVER and not args.events_only)
    return {**payload, "source_statements": [*payload.get("source_statements", []), signed]}


def main(argv=None) -> int:
    from governance.signet_registry import held_until
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    keygen, sign = sub.add_parser("keygen"), sub.add_parser("sign")
    register, revoke = sub.add_parser("register"), sub.add_parser("revoke")
    for p in (keygen, sign, register, revoke):
        p.add_argument("--key-id", required=True)
    for p in (keygen, sign):
        p.add_argument("--keys-dir", type=Path, required=True)
    for p in (sign, register):
        p.add_argument("--source", required=True)
        p.add_argument("--role", choices=("observer", "actor"), required=p is register, default="observer")
    for p in (register, revoke):
        p.add_argument("--registry", type=Path, required=True)
        p.add_argument("--root-dir", type=Path, required=True)
        p.add_argument("--root-key-id", default="root-1")
        p.add_argument("--current-version", type=int, required=True,
                       help="the version in use now, which every worker and checker has as "
                            "ICEBERG_LEDGER_SIGNET_MIN_VERSION; an older copy of the registry is refused")
    register.add_argument("--public-key", required=True)
    until = revoke.add_mutually_exclusive_group(required=True)
    until.add_argument("--held-until", type=held_until, metavar="ROW:HASH",
                       help="the newest decision known to rest on an honest statement")
    until.add_argument("--nothing-counts", action="store_true", help="believe nothing this key signed")
    sign.add_argument("--ledger", required=True)
    sign.add_argument("--sequence", type=int, required=True, help="one more than this source's last")
    sign.add_argument("--events-only", action="store_true", help="vouch for this source's events, not for the case")
    sign.add_argument("submission", type=Path)
    args = ap.parse_args(argv)
    try:
        record = {"keygen": _keygen, "sign": _sign}.get(args.command, _registry)(args)
    except Exception as exc:  # noqa: BLE001 -- reported, and the exit code says it
        print(json.dumps({"command": args.command, "result": "refused", "reason": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(record, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

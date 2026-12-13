#!/usr/bin/env python3
"""Keep the customer's own declaration of its keys in its twin.

The customer runs this, with the declaration key it keeps offline (a key
used for nothing else: not its everyday signing key, and never registered
with the custodian). It signs the full list of signing keys the customer has
authorized for one replica, and which of them it has retired, and appends it
to the customer's own custody log on the twin receiver.

The probe (twin_probe.py --declaration-key) holds every key the custodian
registered for the replica to the newest declaration signed by that key: a
key the customer never declared is a finding (an operator's key swap, or a
fake first key), and so is a custodian whose active key the customer
retired. Each declaration names the whole history and needs a higher
--version than the last one, so an older declaration sent again changes
nothing.

Run it at setup, and again before each key rotation (authorize the new key,
then rotate at the custodian, then declare the old one retired):

    python3 scripts/record_key_declaration.py \\
        --receiver-url https://twin.example --replica-id site-a \\
        --ship-token-file ship.tok --declaration-key-file declaration.key \\
        --version 2 --authorized OLD_PUB --authorized NEW_PUB --retired OLD_PUB
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read().strip()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--receiver-url", required=True)
    ap.add_argument("--replica-id", required=True)
    ap.add_argument("--ship-token-file", required=True,
                    help="file holding the replica's ship token")
    ap.add_argument("--declaration-key-file", required=True,
                    help="the customer's declaration key (private), kept offline")
    ap.add_argument("--version", type=int, required=True,
                    help="higher than the version of the last declaration")
    ap.add_argument("--authorized", action="append", default=[], required=True,
                    help="a signing key (public) the customer authorized; repeat for each, "
                         "retired ones included")
    ap.add_argument("--retired", action="append", default=[],
                    help="an authorized key the customer no longer uses; repeat for each")
    ap.add_argument("--actor", default="customer", help="custody-log actor")
    args = ap.parse_args(argv)

    from twin_probe import key_declaration_detail, keep_key_declaration_in_twin

    try:
        detail = key_declaration_detail(args.version, args.authorized, args.retired)
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    result = keep_key_declaration_in_twin(args.receiver_url, args.replica_id,
                                          _read(args.ship_token_file),
                                          _read(args.declaration_key_file), detail,
                                          actor=args.actor)
    print(f"kept in twin custody log at seq {result.get('seq')}: declaration version "
          f"{detail['version']}, {len(detail['authorized'])} key(s) authorized, "
          f"{len(detail['retired'])} retired")
    return 0


if __name__ == "__main__":
    sys.exit(main())

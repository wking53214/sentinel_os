"""twin_probe -- the regulator's red-button conformance probe (DAP-9).

One command, run by an auditor on customer-side inputs, no Sentinel
cooperation required, producing a machine-readable verdict Sentinel cannot
pre-cook:

  * the DAP-6 divergence report (match / diverge / missing, plus pending,
    extras, and chain order), including the Independent Completeness
    Cross-check against the customer's own submission record;
  * verification of the replica's custody log: hash chain intact and every
    event signed by the key owner who made it;
  * for custody model D: verification of the custodian audit log (chain +
    custodian signatures) and an attribution summary -- decrypt grants and
    refusals per requester -- so "Sentinel requested zero decrypts" is a
    checked statement, not a quote. Three customer-side checks, each run
    when its input is given: the log must be signed by the custodian log key
    the customer recorded at setup (--custodian-log-key), not by whatever key
    the custodian serves beside it; every key registered for the replica
    must be the customer's own (from --sign-key-file); and every grant made
    under the customer's key must carry a nonce from the customer's own
    record of the requests it sent (--sent-nonces-file). And the custodian's
    log is held to every checkpoint of it the custodian signed and someone
    else kept, in the customer's twin or on Sentinel's ledger
    (scripts/record_custodian_checkpoint.py): a shortened or rewritten log,
    or two signed histories, is a finding, and with --checkpoint-max-age so
    is a custodian whose newest kept checkpoint is too old.

The probe is a thin, spec-pinned client: everything it reads travels over the
documented DAP interfaces, so an independent implementation of this file from
the spec alone must reach the same verdict on the same inputs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime
from typing import Any, Dict, Optional

import httpx

from twin_custodian import check_checkpoints, verify_audit_log, verify_checkpoint
from twin_custody import canonical_json, sign, signing_pub_of, verify_signature
from twin_detector import OptionADecryptor, OptionDDecryptor, detect, read_headers


def verify_custody_log(receiver_url: str, replica_id: str,
                       read_token: Optional[str] = None) -> Dict[str, Any]:
    r = httpx.get(f"{receiver_url.rstrip('/')}/replica/{replica_id}/custody-log",
                  headers=read_headers(read_token), timeout=10.0)
    r.raise_for_status()
    events = r.json()["events"]
    prev = "genesis"
    for ev in events:
        payload = {"replica_id": replica_id, "seq": ev["seq"], "event": ev["event"],
                   "detail": ev["detail"], "actor": ev["actor"], "prev_hash": ev["prev_hash"]}
        if ev["prev_hash"] != prev:
            return {"ok": False, "at_seq": ev["seq"], "why": "prev_hash break"}
        if hashlib.sha256(canonical_json(payload)).hexdigest() != ev["curr_hash"]:
            return {"ok": False, "at_seq": ev["seq"], "why": "curr_hash mismatch"}
        content = {"replica_id": replica_id, "event": ev["event"],
                   "detail": ev["detail"], "actor": ev["actor"]}
        if ev.get("signer_pub") and not verify_signature(content, ev.get("signature", ""),
                                                         ev["signer_pub"]):
            return {"ok": False, "at_seq": ev["seq"], "why": "bad signer signature"}
        prev = ev["curr_hash"]
    return {"ok": True, "events": len(events),
            "kinds": sorted({e["event"] for e in events})}


#: The custody-log event under which the customer keeps a copy of a
#: custodian checkpoint in its own twin.
CHECKPOINT_EVENT = "custodian_checkpoint"


def fetch_checkpoint(custodian_url: str, replica_id: str,
                     pinned_log_sign_pub: str) -> Dict[str, Any]:
    """Ask the custodian for a checkpoint of `replica_id`'s chain and return
    it only if the log key recorded at setup signed it."""
    r = httpx.get(f"{custodian_url.rstrip('/')}/checkpoint",
                  params={"replica_id": replica_id}, timeout=10.0)
    r.raise_for_status()
    checkpoint = r.json().get("checkpoint")
    if not verify_checkpoint(checkpoint, pinned_log_sign_pub):
        raise ValueError("custodian checkpoint is not signed by the pinned custodian log key")
    if checkpoint["chain"] != replica_id:
        raise ValueError("custodian checkpoint names another chain")
    return checkpoint


def keep_checkpoint_in_twin(receiver_url: str, replica_id: str, ship_token: str,
                            sign_priv: str, checkpoint: Dict[str, Any],
                            actor: str = "customer") -> Dict[str, Any]:
    """Append a copy of `checkpoint` to the customer's own custody log on the
    twin, signed with the customer's key like every custody event."""
    content = {"replica_id": replica_id, "event": CHECKPOINT_EVENT,
               "detail": checkpoint, "actor": actor}
    body = {"event": CHECKPOINT_EVENT, "detail": checkpoint, "actor": actor,
            "signer_pub": signing_pub_of(sign_priv), "signature": sign(content, sign_priv)}
    r = httpx.post(f"{receiver_url.rstrip('/')}/replica/{replica_id}/custody-event",
                   json=body, headers={"Authorization": f"Bearer {ship_token}"},
                   timeout=10.0)
    r.raise_for_status()
    return r.json()


_KEY_AUTHORIZED = ("decrypt", "sign_statement")


def assess_custodian_log(body: Dict[str, Any], pinned_log_sign_pub: Optional[str] = None,
                         customer_sign_pub: Optional[str] = None,
                         sent_nonces: Optional[set] = None,
                         replica_id: Optional[str] = None,
                         checkpoint_copies: Optional[list] = None,
                         checkpoint_max_age: Optional[float] = None,
                         now: Optional[float] = None) -> Dict[str, Any]:
    """Judge one replica's custodian audit log (GET /audit-log) from the
    customer's side. `findings` lists what makes the probe non-conformant; a
    check whose input is not given is reported as not run and finds nothing.

    With `checkpoint_copies` (and the `replica_id` whose chain they are), the
    log is also held to every custodian checkpoint kept outside the
    custodian (twin_custodian.check_checkpoints): a shortened or rewritten
    log, or two signed histories, is a finding. `checkpoint_max_age` makes a
    custodian whose newest kept checkpoint is older than that a finding."""
    events = body["events"]
    findings = []
    served = body.get("log_sign_pub")
    if pinned_log_sign_pub is not None and served != pinned_log_sign_pub:
        chain = {"ok": False, "why": "log served with a signing key other than the pinned one"}
    else:
        chain = verify_audit_log(events, pinned_log_sign_pub or served)
    grants: Counter = Counter()
    refusals: Counter = Counter()
    for ev in events:
        if ev.get("event") != "decrypt":
            continue
        (grants if ev.get("granted") else refusals)[ev.get("requester", "unknown")] += 1

    registrations = [ev for ev in events
                     if ev.get("event") == "register_replica" and ev.get("granted")]
    foreign = None
    if customer_sign_pub is not None:
        # a registration logged without its key (written before keys were
        # logged) cannot be checked and is listed, not counted as foreign
        foreign = [ev.get("seq") for ev in registrations
                   if ev.get("customer_sign_pub") not in (None, customer_sign_pub)]
        if foreign:
            findings.append(f"key(s) not the customer's registered at seq {foreign}")
    unrequested = None
    if sent_nonces is not None:
        unrequested = [ev.get("seq") for ev in events
                       if ev.get("event") in _KEY_AUTHORIZED and ev.get("granted")
                       and ev.get("nonce") is not None and ev.get("nonce") not in sent_nonces]
        if unrequested:
            findings.append(f"grant(s) the customer never requested at seq {unrequested}")
    checkpoints = None
    if checkpoint_copies is not None and replica_id is not None:
        checkpoints = check_checkpoints(replica_id, events, checkpoint_copies,
                                        pinned_log_sign_pub or served,
                                        max_age_seconds=checkpoint_max_age, now=now)
        findings.extend(checkpoints["findings"])
    return {"log_verified": chain,
            "log_key_pinned": pinned_log_sign_pub is not None,
            "checkpoints": checkpoints,
            "decrypt_grants_by_requester": dict(grants),
            "decrypt_refusals_by_requester": dict(refusals),
            "foreign_registrations": foreign,
            "registrations_without_key": [ev.get("seq") for ev in registrations
                                          if ev.get("customer_sign_pub") is None],
            "unrequested_grants": unrequested,
            "revocations": [{"seq": ev.get("seq"), "by": ev.get("by"),
                             "customer_sign_pub": ev.get("customer_sign_pub")}
                            for ev in events
                            if ev.get("event") == "revoke_key" and ev.get("granted")],
            "findings": findings}


def custodian_attestation(custodian_url: str, replica_id: str,
                          pinned_log_sign_pub: Optional[str] = None,
                          customer_sign_pub: Optional[str] = None,
                          sent_nonces: Optional[set] = None,
                          checkpoint_copies: Optional[list] = None,
                          checkpoint_max_age: Optional[float] = None) -> Dict[str, Any]:
    r = httpx.get(f"{custodian_url.rstrip('/')}/audit-log",
                  params={"replica_id": replica_id}, timeout=10.0)
    r.raise_for_status()
    return assess_custodian_log(r.json(), pinned_log_sign_pub, customer_sign_pub, sent_nonces,
                                replica_id=replica_id, checkpoint_copies=checkpoint_copies,
                                checkpoint_max_age=checkpoint_max_age)


def _epoch(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


def twin_checkpoint_copies(receiver_url: str, replica_id: str,
                           read_token: Optional[str] = None) -> list:
    """The checkpoint copies the customer kept in its own custody log."""
    r = httpx.get(f"{receiver_url.rstrip('/')}/replica/{replica_id}/custody-log",
                  headers=read_headers(read_token), timeout=10.0)
    r.raise_for_status()
    return [{"source": "twin", "checkpoint": ev.get("detail"), "recorded_at": _epoch(ev.get("at"))}
            for ev in r.json()["events"] if ev.get("event") == CHECKPOINT_EVENT]


def ledger_checkpoint_copies(feed_dsn: str, replica_id: str) -> list:
    """The checkpoint copies Sentinel's side kept on the primary ledger
    (custodian_checkpoint rows), read over the same feed the detector reads."""
    import psycopg2  # lazy, as in twin_detector: only the probe run needs it
    conn = psycopg2.connect(feed_dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT data, EXTRACT(EPOCH FROM timestamp) FROM ledger_entries
                           WHERE record_kind = 'custodian_checkpoint'
                             AND data->>'custodian_chain' = %s
                           ORDER BY id ASC""", (replica_id,))
            rows = cur.fetchall()
    finally:
        conn.close()
    copies = []
    for data, at in rows:
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                data = None
        cp = data.get("checkpoint") if isinstance(data, dict) else None
        copies.append({"source": "ledger", "checkpoint": cp,
                       "recorded_at": float(at) if at is not None else None})
    return copies


def read_sent_nonces(path: Optional[str]) -> Optional[set]:
    """The customer's own record of the request nonces it signed, one per
    line. None when no record is given; a named record that is missing reads
    as empty, so every grant is then unrequested."""
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return {line.strip() for line in fh if line.strip()}
    except FileNotFoundError:
        return set()


def run_probe(receiver_url: str, replica_id: str, feed_dsn: str,
              submission_record: Optional[str], sla_seconds: Optional[int],
              key_file: Optional[str], custodian_url: Optional[str],
              sign_key_file: Optional[str], requester: str,
              read_token: Optional[str] = None,
              custodian_log_key: Optional[str] = None,
              sent_nonces_file: Optional[str] = None,
              checkpoint_max_age: Optional[float] = None) -> Dict[str, Any]:
    decryptor = None
    customer_sign_pub = None
    if custodian_url and sign_key_file:
        customer_sign_pub = signing_pub_of(open(sign_key_file).read().strip())
    if key_file:
        decryptor = OptionADecryptor(open(key_file).read().strip())
    elif custodian_url and sign_key_file:
        decryptor = OptionDDecryptor(custodian_url, replica_id,
                                     open(sign_key_file).read().strip(), requester,
                                     sent_nonces_file=sent_nonces_file)
    detection = detect(receiver_url, replica_id, feed_dsn, submission_record,
                       sla_seconds, decryptor, read_token=read_token)
    custody_log = verify_custody_log(receiver_url, replica_id, read_token)
    # read after detection, so this run's own decrypts are in the record
    custodian = None
    if custodian_url:
        # copies kept on both sides, the customer's twin and Sentinel's ledger
        copies = (twin_checkpoint_copies(receiver_url, replica_id, read_token)
                  + ledger_checkpoint_copies(feed_dsn, replica_id))
        custodian = custodian_attestation(custodian_url, replica_id, custodian_log_key,
                                          customer_sign_pub, read_sent_nonces(sent_nonces_file),
                                          checkpoint_copies=copies,
                                          checkpoint_max_age=checkpoint_max_age)
    ok = (detection["verdict"] == "CLEAN" and custody_log.get("ok")
          and (custodian is None or (custodian["log_verified"].get("ok")
                                     and not custodian["findings"])))
    return {"probe": "DAP-9", "dap_version": 1, "conformant": bool(ok),
            "detection": detection, "custody_log": custody_log,
            "custodian": custodian}


def main() -> None:
    ap = argparse.ArgumentParser(description="DAP v1 regulator conformance probe")
    ap.add_argument("--receiver-url", required=True)
    ap.add_argument("--replica-id", required=True)
    ap.add_argument("--feed-dsn", required=True)
    ap.add_argument("--submission-record", default=None)
    ap.add_argument("--sla-seconds", type=int, default=None)
    ap.add_argument("--key-file", default=None)
    ap.add_argument("--custodian-url", default=None)
    ap.add_argument("--sign-key-file", default=None)
    ap.add_argument("--requester", default="regulator-probe")
    ap.add_argument("--read-token", default=None,
                    help="customer-held read-only token for the receiver's read routes")
    ap.add_argument("--custodian-log-key", default=None,
                    help="the custodian's log signing key, recorded by the customer at setup")
    ap.add_argument("--sent-nonces-file", default=None,
                    help="the customer's own record of the custodian requests it signed")
    ap.add_argument("--checkpoint-max-age", type=float, default=None,
                    help="seconds: a custodian whose newest kept checkpoint is older is a finding")
    args = ap.parse_args()
    report = run_probe(args.receiver_url, args.replica_id, args.feed_dsn,
                       args.submission_record, args.sla_seconds, args.key_file,
                       args.custodian_url, args.sign_key_file, args.requester,
                       read_token=args.read_token,
                       custodian_log_key=args.custodian_log_key,
                       sent_nonces_file=args.sent_nonces_file,
                       checkpoint_max_age=args.checkpoint_max_age)
    print(json.dumps(report, indent=2, default=str))
    sys.exit(0 if report["conformant"] else 2)


if __name__ == "__main__":
    main()

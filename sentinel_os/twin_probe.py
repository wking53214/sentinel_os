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
  * the customer's own key declaration (--declaration-key): every key the
    custodian registered is held to the history of keys the customer signed,
    with a declaration key it keeps offline, into its own twin; a key it
    never declared, or a retired key the custodian keeps active, is a
    finding.
  * a production run (--production, or FORTRESS_ENV=production) is not
    conformant unless the customer-side inputs were supplied; every report
    names its profile and keeps "cannot secretly change the record" (proven
    by these checks) apart from "cannot read" (trusted by design, detection
    only).

The probe is a thin, spec-pinned client: everything it reads travels over the
documented DAP interfaces, so an independent implementation of this file from
the spec alone must reach the same verdict on the same inputs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import datetime
from typing import Any, Dict, Optional

import httpx

from twin_custodian import check_checkpoints, verify_audit_log, verify_checkpoint
from twin_custody import canonical_json, fingerprint, sign, signing_pub_of, verify_signature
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


#: The custody-log event under which the customer keeps its own declaration of
#: the keys it has authorized for its replica (Gate 2, second pull request).
DECLARATION_EVENT = "customer_key_declaration"


def key_declaration_detail(version: int, authorized: list, retired: Any = ()) -> Dict[str, Any]:
    """The customer's declaration of its keys for one replica: every signing
    key it has ever authorized (full keys, not fingerprints) and which of them
    it has retired. Each new declaration names the whole history and carries
    a higher `version` than the one before, so an older declaration sent
    again cannot undo a retirement. Refuses a declaration the probe could not
    read the same way."""
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValueError("version must be a whole number from 1")
    authorized = list(authorized)
    retired = list(retired)
    if not authorized or not all(isinstance(k, str) and k for k in authorized):
        raise ValueError("authorized must name at least one key")
    if len(set(authorized)) != len(authorized) or len(set(retired)) != len(retired):
        raise ValueError("a key is named twice")
    if not set(retired) <= set(authorized):
        raise ValueError("a retired key must be one the customer authorized")
    return {"purpose": DECLARATION_EVENT, "version": version,
            "authorized": sorted(authorized), "retired": sorted(retired)}


def _readable_declaration(detail: Any) -> bool:
    try:
        return detail == key_declaration_detail(detail["version"], detail["authorized"],
                                                detail["retired"])
    except (KeyError, TypeError, ValueError):
        return False


def declaration_event_body(replica_id: str, detail: Dict[str, Any], declaration_priv: str,
                           actor: str = "customer") -> Dict[str, Any]:
    """The custody-event body that keeps `detail` in the customer's twin,
    signed with the customer's declaration key (not its everyday key)."""
    content = {"replica_id": replica_id, "event": DECLARATION_EVENT,
               "detail": detail, "actor": actor}
    return {"event": DECLARATION_EVENT, "detail": detail, "actor": actor,
            "signer_pub": signing_pub_of(declaration_priv),
            "signature": sign(content, declaration_priv)}


def keep_key_declaration_in_twin(receiver_url: str, replica_id: str, ship_token: str,
                                 declaration_priv: str, detail: Dict[str, Any],
                                 actor: str = "customer") -> Dict[str, Any]:
    """Append the customer's key declaration to its own custody log."""
    r = httpx.post(f"{receiver_url.rstrip('/')}/replica/{replica_id}/custody-event",
                   json=declaration_event_body(replica_id, detail, declaration_priv, actor),
                   headers={"Authorization": f"Bearer {ship_token}"}, timeout=10.0)
    r.raise_for_status()
    return r.json()


def _signed_by(ev: Dict[str, Any], replica_id: str, pub: str) -> bool:
    content = {"replica_id": replica_id, "event": ev.get("event"),
               "detail": ev.get("detail"), "actor": ev.get("actor")}
    try:
        return ev.get("signer_pub") == pub and verify_signature(content, ev.get("signature", ""),
                                                                pub)
    except Exception:  # a key or signature that does not decode signs nothing
        return False


def assess_key_declaration(custody_events: list, replica_id: str,
                           declaration_pub: str) -> Dict[str, Any]:
    """Read the customer's key declarations from its twin custody log.

    Only a declaration signed by `declaration_pub` (the declaration key the
    customer recorded at setup) for this replica counts: the twin accepts a
    custody event from anyone holding the ship token, and Sentinel's side
    holds it. Others are listed under `ignored`. The newest version counts;
    one that repeats or goes below a version already seen is listed under
    `stale` and changes nothing, and two different declarations signed for
    one version are a finding. No counted declaration is a finding."""
    findings = []
    ignored, stale = [], []
    by_version: Dict[int, Dict[str, Any]] = {}
    newest: Optional[Dict[str, Any]] = None
    for ev in custody_events:
        if ev.get("event") != DECLARATION_EVENT:
            continue
        detail = ev.get("detail")
        if not (_signed_by(ev, replica_id, declaration_pub) and _readable_declaration(detail)):
            ignored.append(ev.get("seq"))
            continue
        version = detail["version"]
        seen = by_version.setdefault(version, detail)
        if seen != detail:
            findings.append(f"two different declarations signed for version {version}")
        if newest is not None and version <= newest["version"]:
            stale.append(ev.get("seq"))
            continue
        newest = detail
    if newest is None:
        findings.append("no customer key declaration signed by the pinned declaration key")
    return {"declaration": newest, "version": newest["version"] if newest else None,
            "ignored": ignored, "stale": stale, "findings": findings}


_KEY_AUTHORIZED = ("decrypt", "sign_statement")


def _held_to_declaration(events: list, registrations: list,
                         key_declaration: Dict[str, Any]) -> Dict[str, Any]:
    """Hold the custodian's registrations for one replica to the customer's
    declaration. The active key is the last one registered, unless a granted
    revocation of it came after; the order is the log's own, which kept
    checkpoints protect from the first kept copy on."""
    findings = list(key_declaration.get("findings") or [])
    declaration = key_declaration.get("declaration")
    active = None
    for ev in events:
        if ev.get("event") == "register_replica" and ev.get("granted"):
            active = ev.get("customer_sign_pub")
        elif (ev.get("event") == "revoke_key" and ev.get("granted")
              and ev.get("customer_sign_pub") == active):
            active = None
    undeclared, retired_active = [], False
    if declaration is not None:
        authorized = set(declaration["authorized"])
        # a registration logged without its key (written before keys were
        # logged) cannot be checked and is listed elsewhere, not counted here
        undeclared = [{"seq": ev.get("seq"), "fingerprint": _fingerprint(ev["customer_sign_pub"])}
                      for ev in registrations
                      if ev.get("customer_sign_pub") is not None
                      and ev["customer_sign_pub"] not in authorized]
        if undeclared:
            findings.append("key(s) the customer never declared registered: " + ", ".join(
                f"{u['fingerprint']} at seq {u['seq']}" for u in undeclared))
        retired_active = active is not None and active in set(declaration["retired"])
        if retired_active:
            findings.append(f"the custodian's active key {_fingerprint(active)} is one the "
                            "customer retired")
    return {"version": key_declaration.get("version"),
            "ignored": key_declaration.get("ignored", []),
            "stale": key_declaration.get("stale", []),
            "active_key": _fingerprint(active) if active else None,
            "active_key_retired": retired_active,
            "undeclared_registrations": undeclared,
            "findings": findings}


def _fingerprint(pub: Any) -> Optional[str]:
    """A display label for a key; matching always uses the full key."""
    try:
        return fingerprint(pub)
    except Exception:
        return None


def assess_custodian_log(body: Dict[str, Any], pinned_log_sign_pub: Optional[str] = None,
                         customer_sign_pub: Optional[str] = None,
                         sent_nonces: Optional[set] = None,
                         replica_id: Optional[str] = None,
                         checkpoint_copies: Optional[list] = None,
                         checkpoint_max_age: Optional[float] = None,
                         now: Optional[float] = None,
                         key_declaration: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Judge one replica's custodian audit log (GET /audit-log) from the
    customer's side. `findings` lists what makes the probe non-conformant; a
    check whose input is not given is reported as not run and finds nothing.

    With `key_declaration` (assess_key_declaration's result), every key the
    custodian registered for the replica is held to the customer's own
    declaration instead of to the one key in `customer_sign_pub`: a key the
    customer never declared is a finding, and so is a custodian whose active
    key is one the customer retired.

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

    # refused requests past the custodian's hourly number, kept as a count:
    # anyone can cause them, so they are reported and are not a finding
    not_logged: Counter = Counter()
    for ev in events:
        if ev.get("event") == "requests_not_logged" and isinstance(ev.get("count"), int):
            not_logged[str(ev.get("request_event"))] += ev["count"]

    registrations = [ev for ev in events
                     if ev.get("event") == "register_replica" and ev.get("granted")]
    foreign = None
    declared = None
    if key_declaration is not None:
        declared = _held_to_declaration(events, registrations, key_declaration)
        findings.extend(declared["findings"])
    elif customer_sign_pub is not None:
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
            "requests_not_logged": dict(not_logged),
            "foreign_registrations": foreign,
            "key_declaration": declared,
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
                          checkpoint_max_age: Optional[float] = None,
                          key_declaration: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    r = httpx.get(f"{custodian_url.rstrip('/')}/audit-log",
                  params={"replica_id": replica_id}, timeout=10.0)
    r.raise_for_status()
    return assess_custodian_log(r.json(), pinned_log_sign_pub, customer_sign_pub, sent_nonces,
                                replica_id=replica_id, checkpoint_copies=checkpoint_copies,
                                checkpoint_max_age=checkpoint_max_age,
                                key_declaration=key_declaration)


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


def twin_custody_events(receiver_url: str, replica_id: str,
                        read_token: Optional[str] = None) -> list:
    """The customer's custody log on its twin, as served."""
    r = httpx.get(f"{receiver_url.rstrip('/')}/replica/{replica_id}/custody-log",
                  headers=read_headers(read_token), timeout=10.0)
    r.raise_for_status()
    return r.json()["events"]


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


#: The repo's production switch (api_key_auth.py, governance/ledger_postgres.py).
PRODUCTION_ENV = "FORTRESS_ENV"


def is_production(flag: bool = False) -> bool:
    """A production run: asked for on the command line (--production, for
    someone running the probe on their own machine) or under the repo's
    production switch, FORTRESS_ENV=production, which the image sets."""
    return bool(flag) or os.getenv(PRODUCTION_ENV) == "production"


def missing_inputs(key_file: Optional[str], custodian_url: Optional[str],
                   custodian_log_key: Optional[str], declaration_key: Optional[str],
                   verified_checkpoint_copies: Optional[int]) -> list:
    """The customer-side inputs this run lacks. Listed in every report; in a
    production run any of them makes the probe non-conformant, so the
    customer's own checks cannot be skipped by leaving their inputs out. A
    kept checkpoint copy counts only when the check verified it: anyone
    holding the ship token can keep any detail under the checkpoint event."""
    if not key_file and not custodian_url:
        return ["a custody model: --key-file (model A) or --custodian-url (model D)"]
    if not custodian_url:
        return []
    missing = []
    if not declaration_key:
        missing.append("the customer's key declaration: --declaration-key")
    if not custodian_log_key:
        missing.append("the custodian log key recorded at setup: --custodian-log-key")
    if not verified_checkpoint_copies:
        missing.append("a kept custodian checkpoint copy, in the twin or on the ledger: none verified")
    return missing


_CANNOT_READ = {
    "D": ("The custodian holds the decryption key and can read every row. This report shows "
          "only the decryptions requested through the custodian's API "
          "(decrypt_grants_by_requester); reading done any other way is not detectable."),
    "A": ("The customer holds the decryption key and Sentinel never does (spec section 1). "
          "Nothing in this report checks who read the rows."),
    None: "No custody model was given, so this report says nothing about who can read the rows.",
}


def probe_claims(checks_passed: bool, missing: list, model: Optional[str]) -> Dict[str, Any]:
    """The two Gate 2 claims, kept apart. "Cannot secretly change the record"
    is proven by this report's checks: it holds when every check ran and
    passed. "Cannot read" is not something a check can prove: it is trusted
    by design, and only requests made through the custodian are detected."""
    if not checks_passed:
        result = "not shown"
    elif missing:
        result = "partly shown"
    else:
        result = "holds"
    return {"cannot_secretly_change_the_record": {
                "basis": "proven by the checks in this report",
                "result": result, "checks_not_run": list(missing)},
            "cannot_read": {"basis": "trusted by design, detection only",
                            "custody_model": model, "statement": _CANNOT_READ[model]}}


def run_probe(receiver_url: str, replica_id: str, feed_dsn: str,
              submission_record: Optional[str], sla_seconds: Optional[int],
              key_file: Optional[str], custodian_url: Optional[str],
              sign_key_file: Optional[str], requester: str,
              read_token: Optional[str] = None,
              custodian_log_key: Optional[str] = None,
              sent_nonces_file: Optional[str] = None,
              checkpoint_max_age: Optional[float] = None,
              declaration_key: Optional[str] = None,
              production: bool = False) -> Dict[str, Any]:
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
        declaration = None
        if declaration_key:
            declaration = assess_key_declaration(
                twin_custody_events(receiver_url, replica_id, read_token),
                replica_id, declaration_key)
        custodian = custodian_attestation(custodian_url, replica_id, custodian_log_key,
                                          customer_sign_pub, read_sent_nonces(sent_nonces_file),
                                          checkpoint_copies=copies,
                                          checkpoint_max_age=checkpoint_max_age,
                                          key_declaration=declaration)
    ok = (detection["verdict"] == "CLEAN" and custody_log.get("ok")
          and (custodian is None or (custodian["log_verified"].get("ok")
                                     and not custodian["findings"])))
    profile = "production" if is_production(production) else "development"
    verified = ((custodian or {}).get("checkpoints") or {}).get("copies")
    missing = missing_inputs(key_file, custodian_url, custodian_log_key, declaration_key, verified)
    conformant = bool(ok) and not (profile == "production" and missing)
    model = "A" if key_file else ("D" if custodian_url else None)
    return {"probe": "DAP-9", "dap_version": 1, "conformant": conformant,
            "profile": profile, "missing_inputs": missing,
            "claims": probe_claims(bool(ok), missing, model),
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
    ap.add_argument("--declaration-key", default=None,
                    help="the customer's declaration key (public), recorded at setup: every key "
                         "the custodian registered is held to the declaration it signed")
    ap.add_argument("--production", action="store_true",
                    help="a production run (also under FORTRESS_ENV=production): the probe is not "
                         "conformant unless every customer-side input was supplied")
    args = ap.parse_args()
    report = run_probe(args.receiver_url, args.replica_id, args.feed_dsn,
                       args.submission_record, args.sla_seconds, args.key_file,
                       args.custodian_url, args.sign_key_file, args.requester,
                       read_token=args.read_token,
                       custodian_log_key=args.custodian_log_key,
                       sent_nonces_file=args.sent_nonces_file,
                       checkpoint_max_age=args.checkpoint_max_age,
                       declaration_key=args.declaration_key,
                       production=args.production)
    print(json.dumps(report, indent=2, default=str))
    sys.exit(0 if report["conformant"] else 2)


if __name__ == "__main__":
    main()

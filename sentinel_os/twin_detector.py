"""twin_detector -- the customer/regulator divergence detector (DAP-6).

Runs entirely on customer-side credentials. Inputs:

  * the replica (receiver URL),
  * the primary hash feed (the read-only ledger_readonly login: id, the job id
    (call_sid, or a first decision's episode_id), previous_hash, current_hash,
    timestamp -- hashes and identifiers, not a Sentinel-authored verdict),
  * the customer's OWN submission record: a JSONL file of every 202-accepted
    job_id/sid the customer's submitter logged at submission time. This is the
    Independent Completeness Cross-check (ICC): a count of what MUST exist,
    created outside anything Sentinel's ledger or replica can edit,
  * optionally, decryption authority for deep verification: the private key
    (custody A) or the custodian's decrypt API plus the customer signing key
    (custody D).

Per-entry verdicts (DAP-6.2):
  MATCH    -- present on both sides; clear hashes agree; deep verification
              (when enabled) opens the envelope and recomputes current_hash
              from the decrypted payload successfully.
  DIVERGE  -- present on both sides but different: clear-hash mismatch,
              unopenable/tampered envelope, decrypted payload that does not
              recompute to the stored hash, or (deep verification only) a live
              primary cassette_snapshot that differs from the replica's
              witnessed copy despite an intact hash chain -- the H4 forgery
              class, since the raw snapshot body is not itself hashed into
              current_hash; or a slot whose clear call_sid is not the opened
              row's own. Sub-cause recorded.
  MISSING  -- expected but absent from the replica after the SLA window:
              expected via the primary feed, via the ICC record, or both.
              Sub-cause records whether the entry exists on the primary
              (withheld/lagging ship) or nowhere at all (dropped before the
              ledger -- gravest). A submitted correction whose episode has a
              correction on the primary that does not say which submission it
              records (an older row) is correction_not_identified.
Plus:
  PENDING  -- absent but younger than the replica's max-lag SLA; not a verdict.
              The age is the primary's word, so a row dated further ahead than
              the SLA, or older than a row held here for longer than the SLA,
              is MISSING.
  EXTRA    -- present on the replica but no longer on the primary feed. This is
              the wipe/rewrite evidence class (H5): the customer's copy holds
              history the primary no longer admits to.

Witness checks (deep verification only): an opened row must be the row its
slot names (its id, current_hash and previous_hash are the slot's), or it is
DIVERGE. When every replica entry was opened and verified, none is still
awaited inside the SLA, and the first starts the chain, the detector walks
the rows as a chain (twin_custody.verify_rows; with --signet-registry every
signature is checked too, which takes public keys only) and also runs,
over them, the lens, evidence and strictness floors and,
for each lens the customer holds (--lens), the Binding Precedent replay
(witness_checks, the same code tools/verify_precedent.py runs). A floor
finding is reported until a floor_policy row on the chain enforces that
floor; a failed chain walk, an enforced finding, a replay mismatch, or a
lens inserted with another content hash or carried without its insertion
makes the verdict FINDINGS. When the checks cannot run the report says why
("ran": false): a check over part of a chain could pass what the whole
would fail.

Chain order (DAP-6.3): replica entries, ordered by primary_id, must reproduce
the primary's hash linkage; each present entry must link to the one before it
(previous_hash == prior current_hash) unless the primary feed shows a row in
between. Wall clocks are never consulted for order or for a present row, which
is why clock skew is structurally not a divergence source in DAP v1; they
decide only PENDING or MISSING for an absent one.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from bisect import bisect_left, bisect_right
from datetime import datetime
from typing import Any, Dict, List, Optional

import httpx
import psycopg2

import readable_json
from twin_custody import CustodyError, deep_verify_row, hashed_job_id, open_envelope, sign


def _canon(obj: Any) -> str:
    """Order-stable serialization for comparing two snapshot bodies for equality.

    Both sides are plain dicts (JSONB decoded from the primary; the decrypted
    replica payload); key order and NULL/absent must not create a false
    divergence. default=str mirrors the ledger's own dump so datetimes etc.
    compare the same way on both sides.
    """
    return json.dumps(obj, sort_keys=True, default=str)


# ---------------------------------------------------------------- inputs --

def load_submission_record(path: Optional[str]) -> List[Dict[str, Any]]:
    if not path or not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


#: The job id the ingress gives a declared correction (api_server_v2.submit_decision).
_CORRECTION_JOB_ID = re.compile(r"(.+)\.correction\.[0-9a-f]{64}", re.DOTALL)


def fetch_primary_feed(feed_dsn: str) -> List[Dict[str, Any]]:
    """`call_sid` is the id of the job a row answers for: the column, or for a
    decision that has none what twin_custody.hashed_job_id reads. `corrects` is
    the episode_id of a correction that does not say which job it records."""
    readable_json.register()  # one row nobody can read must not stop the rest
    conn = psycopg2.connect(feed_dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT id,
                                  COALESCE(call_sid, CASE
                                      WHEN record_kind = 'governance_decision'
                                      THEN COALESCE(
                                          NULLIF(decision_output->>'submission_job_id', ''),
                                          CASE WHEN replaces_hash IS NULL
                                               THEN input_data->>'episode_id' END) END),
                                  previous_hash, current_hash,
                                  EXTRACT(EPOCH FROM timestamp), cassette_snapshot,
                                  CASE WHEN record_kind = 'governance_decision'
                                            AND replaces_hash IS NOT NULL
                                            AND decision_output->>'submission_job_id' IS NULL
                                       THEN input_data->>'episode_id' END
                           FROM ledger_entries ORDER BY id ASC""")
            return [{"id": int(r[0]), "call_sid": r[1], "previous_hash": r[2],
                     "current_hash": r[3], "t": float(r[4]) if r[4] is not None else None,
                     "cassette_snapshot": r[5], "corrects": r[6]}
                    for r in cur.fetchall()]
    finally:
        conn.close()


def read_headers(read_token: Optional[str]) -> Dict[str, str]:
    """Bearer header for the receiver's read routes (the customer-held read token)."""
    return {"Authorization": f"Bearer {read_token}"} if read_token else {}


def fetch_replica_entries(receiver_url: str, replica_id: str,
                          read_token: Optional[str] = None) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    after = 0
    while True:
        r = httpx.get(f"{receiver_url.rstrip('/')}/replica/{replica_id}/entries",
                      params={"after_id": after, "limit": 1000},
                      headers=read_headers(read_token), timeout=10.0)
        r.raise_for_status()
        batch = r.json()["entries"]
        if not batch:
            return entries
        entries.extend(batch)
        after = batch[-1]["primary_id"]


def fetch_replica_meta(receiver_url: str, replica_id: str,
                       read_token: Optional[str] = None) -> Dict[str, Any]:
    r = httpx.get(f"{receiver_url.rstrip('/')}/replica/{replica_id}/meta",
                  headers=read_headers(read_token), timeout=10.0)
    r.raise_for_status()
    return r.json()


# ------------------------------------------------------------- decryptors --

class OptionADecryptor:
    via = "customer-held-key"

    def __init__(self, priv_b64: str):
        self._priv = priv_b64

    def open(self, envelope: Dict[str, Any], aad: Dict[str, Any]) -> bytes:
        return open_envelope(envelope, self._priv, aad)


class OptionDDecryptor:
    """Decrypts through the custodian; every call lands in the signed audit log."""
    via = "custodian"

    def __init__(self, custodian_url: str, replica_id: str,
                 customer_sign_priv_b64: str, requester: str,
                 sent_nonces_file: Optional[str] = None):
        self.url = custodian_url.rstrip("/")
        self.replica_id = replica_id
        self.sign_priv = customer_sign_priv_b64
        self.requester = requester
        # The customer's own record of every request it signs, kept apart
        # from the custodian: a grant in the custodian's log whose nonce is
        # not here was made with the key by someone else.
        self.sent_nonces_file = sent_nonces_file

    def open(self, envelope: Dict[str, Any], aad: Dict[str, Any]) -> bytes:
        import base64
        import uuid
        nonce = uuid.uuid4().hex
        if self.sent_nonces_file:
            # recorded before sending, so a request that times out is still known
            with open(self.sent_nonces_file, "a", encoding="utf-8") as fh:
                fh.write(nonce + "\n")
        auth_payload = {"replica_id": self.replica_id, "primary_id": aad["primary_id"],
                        "nonce": nonce, "requester": self.requester}
        body = {"replica_id": self.replica_id, "primary_id": aad["primary_id"],
                "envelope": envelope, "aad": aad, "requester": self.requester,
                "nonce": nonce, "auth_sig": sign(auth_payload, self.sign_priv)}
        r = httpx.post(f"{self.url}/decrypt", json=body, timeout=10.0)
        if r.status_code != 200:
            raise CustodyError(f"custodian refused decrypt: {r.status_code} {r.text[:120]}")
        return base64.b64decode(r.json()["plaintext_b64"])


# ---------------------------------------------------------------- verdict --

def _inside_sla(age: Optional[float], sla_seconds: int) -> bool:
    """Young enough to be still on its way. The time is the other side's
    word, so one from the future buys no more than an SLA of clock skew:
    otherwise a row dated far ahead would be awaited for good."""
    return age is not None and -sla_seconds < age < sla_seconds


def _settled_up_to(entries: List[Dict[str, Any]], now: float, sla_seconds: int) -> int:
    """The newest primary_id this side has held for longer than the SLA, by
    the receiver's own received_at. Rows ship in id order, so an older one
    still absent is not on its way, whatever time the primary gives it."""
    newest = 0
    for e in entries:
        try:
            held = now - datetime.fromisoformat(str(e["received_at"])).timestamp()
        except (KeyError, ValueError):
            continue
        if held >= sla_seconds:
            newest = max(newest, e["primary_id"])
    return newest


def run_detection(replica_entries: List[Dict[str, Any]],
                  primary_feed: List[Dict[str, Any]],
                  submission_record: List[Dict[str, Any]],
                  sla_seconds: int,
                  decryptor: Optional[Any] = None,
                  replica_id: str = "",
                  now: Optional[float] = None,
                  primary_id_range: Optional[tuple] = None,
                  lens_specs: Optional[List[Dict[str, Any]]] = None,
                  keys: Optional[Any] = None) -> Dict[str, Any]:
    now = now if now is not None else time.time()
    by_pid = {e["primary_id"]: e for e in replica_entries}

    # Scope: a replica witnesses a defined window of the primary stream. It can
    # only be held accountable for rows within that window -- rows outside its
    # span are not-yet-covered, not missing. Callers pass an explicit (lo, hi);
    # by default the window runs from the replica's oldest row to the newest row
    # of either side: a row the primary holds and the replica has not received is
    # PENDING inside the SLA and MISSING after it, so a feed that stopped shows.
    # Omissions before the replica's first row fall outside, and a row dropped
    # before the ledger is on no feed: both are for the Independent Completeness
    # Cross-check against the customer's submission record.
    replica_pids = [e["primary_id"] for e in replica_entries]
    replica_max = max(replica_pids, default=0)
    replica_min = min(replica_pids, default=0)
    feed_max = max((p["id"] for p in primary_feed), default=0)
    newest = max(replica_max, feed_max)
    if primary_id_range is not None:
        lo, hi = primary_id_range
        lo = replica_min if lo is None else lo
        hi = newest if hi is None else hi
    else:
        lo, hi = replica_min, newest
    scoped_feed = [p for p in primary_feed if lo <= p["id"] <= hi]

    primary_by_id = {p["id"]: p for p in scoped_feed}
    # The whole feed, not the window: a submission on the primary was not
    # dropped before the ledger, wherever its row sits.
    primary_sids = {p["call_sid"] for p in primary_feed if p.get("call_sid")}

    match: List[int] = []
    diverge: List[Dict[str, Any]] = []
    missing: List[Dict[str, Any]] = []
    pending: List[Dict[str, Any]] = []
    extra: List[Dict[str, Any]] = []
    deep_verified = 0
    opened: Dict[int, Dict[str, Any]] = {}     # primary_id -> row, deep-verified
    vouched_sids: Dict[int, Optional[str]] = {}  # primary_id -> the job id its hash covers

    settled = _settled_up_to(replica_entries, now, sla_seconds)

    # 1) primary feed vs replica (within the replica's covered window) ----
    for p in scoped_feed:
        rep = by_pid.get(p["id"])
        if rep is None:
            age = (now - p["t"]) if p["t"] else None
            bucket = (pending if p["id"] > settled and _inside_sla(age, sla_seconds)
                      else missing)
            bucket.append({"primary_id": p["id"], "sid": p.get("call_sid"),
                           "sub": "present_on_primary_not_replica",
                           "age_s": None if age is None else round(age, 3)})
            continue
        if (rep["previous_hash"] != p["previous_hash"]
                or rep["current_hash"] != p["current_hash"]):
            diverge.append({"primary_id": p["id"], "sub": "clear_hash_mismatch",
                            "detail": f"replica {rep['current_hash'][:12]}.. vs primary {p['current_hash'][:12]}.."})
            continue
        if decryptor is not None:
            aad = {"replica_id": replica_id, "primary_id": rep["primary_id"],
                   "current_hash": rep["current_hash"]}
            try:
                row = json.loads(decryptor.open(rep["envelope"], aad))
            except CustodyError as exc:
                diverge.append({"primary_id": p["id"], "sub": "envelope_unopenable",
                                "detail": str(exc)})
                continue
            # The envelope opened in this slot, but the row inside names its
            # own id and hashes: it must be the row the slot names, or a
            # different row (self-consistent under its own hash) would be
            # verified and checked in place of the primary's.
            if (not isinstance(row, dict) or row.get("id") != rep["primary_id"]
                    or row.get("current_hash") != rep["current_hash"]
                    or row.get("previous_hash") != rep["previous_hash"]):
                diverge.append({"primary_id": p["id"], "sub": "plaintext_not_the_slot_row",
                                "detail": "the opened row's id or hashes are not the ones "
                                          "its slot names"})
                continue
            ok, detail = deep_verify_row(row)
            if not ok:
                diverge.append({"primary_id": p["id"], "sub": "payload_hash_mismatch",
                                "detail": detail})
                continue
            # The slot's call_sid is sent in the clear beside the envelope. The
            # submission record is held to it (3), so a row carrying the id of
            # a job it is not about would hide that the job was dropped.
            # An id only the row's unhashed column holds contradicts nothing,
            # and answers for nothing either.
            vouched_sids[p["id"]] = hashed_job_id(row)
            sealed_sid = vouched_sids[p["id"]] or row.get("call_sid")
            if rep.get("call_sid") and rep["call_sid"] != sealed_sid:
                diverge.append({"primary_id": p["id"], "sub": "call_sid_not_the_rows",
                                "detail": f"the slot says {str(rep['call_sid'])[:100]!r}, the sealed "
                                          f"row {None if sealed_sid is None else str(sealed_sid)[:100]!r}"})
                continue
            # H4 -- cassette-snapshot forgery. The raw snapshot body is NOT part
            # of current_hash (only its cassette_hash digest is), so a snapshot
            # edited on the primary while cassette_hash/current_hash are left
            # intact passes every hash check above and would otherwise score
            # MATCH. The replica holds the customer's witnessed honest copy;
            # cross-check the live primary snapshot against it. Requires deep
            # verification (a decryptor) -- without decryption authority the
            # honest body is unreadable and this class is structurally
            # invisible, same boundary as every other deep-verify check.
            if _canon(row.get("cassette_snapshot")) != _canon(p.get("cassette_snapshot")):
                diverge.append({"primary_id": p["id"], "sub": "cassette_snapshot_forgery",
                                "detail": "primary cassette_snapshot differs from the "
                                          "replica's witnessed copy (hash chain intact)"})
                continue
            deep_verified += 1
            opened[p["id"]] = row
        match.append(p["id"])

    # 2) extras: replica holds what the primary no longer shows (wipe class)
    for e in replica_entries:
        if e["primary_id"] not in primary_by_id:
            extra.append({"primary_id": e["primary_id"], "sid": e.get("call_sid"),
                          "sub": "extra_on_replica_absent_on_primary"})

    # 3) ICC: the customer's own submission record ------------------------
    # A decision shipped with no clear id takes the feed's, when the two sides
    # agree on its hashes: without a key either label is the primary's word.
    matched = set(match)
    replica_sids = {vouched_sids[pid] if pid in vouched_sids
                    else e.get("call_sid")
                    or (primary_by_id[pid].get("call_sid") if pid in matched else None)
                    for pid, e in by_pid.items()}
    corrected = {p["corrects"] for p in primary_feed if p.get("corrects")}
    # A row the feed calls young does not answer for a submission this side
    # made longer ago than the SLA: the record's time is the customer's own.
    missing_sids = {m.get("sid") for m in missing}
    pending_sids = {m.get("sid") for m in pending}
    for rec in submission_record:
        sid = rec.get("sid") or rec.get("job_id")
        if not sid or sid in replica_sids:
            continue
        age = now - float(rec.get("t", now))
        target = pending if _inside_sla(age, sla_seconds) else missing
        if sid in primary_sids:
            if sid not in missing_sids and not (target is pending and sid in pending_sids):
                target.append({"sid": sid, "sub": "present_on_primary_not_replica",
                               "icc": True, "age_s": round(age, 3)})
        else:
            # An older correction's row does not say which submission it records.
            # When the primary shows one for the episode, say that, not
            # "dropped"; it stays a finding, since this one may be the one that was.
            correction = _CORRECTION_JOB_ID.fullmatch(str(sid))
            target.append({"sid": sid,
                           "sub": ("correction_not_identified"
                                   if correction and correction[1] in corrected
                                   else "absent_everywhere"),
                           "icc": True, "age_s": round(age, 3)})

    # 4) chain order on the replica itself --------------------------------
    ordered = sorted(replica_entries, key=lambda e: e["primary_id"])
    chain_ok = True
    chain_breaks: List[Dict[str, Any]] = []
    feed_ids = sorted(p["id"] for p in primary_feed)
    for prev, cur in zip(ordered, ordered[1:]):
        # Ids may skip (a rolled-back insert burns one) and the rows on either
        # side still link. Only a row the feed shows in between explains a
        # break, and that row is MISSING or PENDING above.
        between = (bisect_left(feed_ids, cur["primary_id"])
                   - bisect_right(feed_ids, prev["primary_id"]))
        if cur["previous_hash"] != prev["current_hash"] and between <= 0:
            chain_ok = False
            chain_breaks.append({"at_primary_id": cur["primary_id"],
                                 "sub": "replica_linkage_break"})

    # A row newer than the replica's newest leaves no hole in what it holds.
    awaited = [m["primary_id"] for m in pending
               if "primary_id" in m and m["primary_id"] < replica_max]
    beyond = sorted(p["id"] for p in primary_feed if p["id"] > replica_max)
    witness = (None if decryptor is None
               else witness_findings(ordered, opened, lens_specs or (), awaited, keys))
    witness_failed = witness is not None and witness["ran"] and not witness["ok"]
    verdict = ("CLEAN" if not (diverge or missing or extra or not chain_ok or witness_failed)
               else "FINDINGS")
    return {
        "dap_version": 1,
        "replica_id": replica_id,
        "generated_at": now,
        "sla_seconds": sla_seconds,
        "verdict": verdict,
        "counts": {"match": len(match), "diverge": len(diverge), "missing": len(missing),
                   "pending": len(pending), "extra": len(extra),
                   "deep_verified": deep_verified,
                   "primary_feed": len(primary_feed),
                   "primary_feed_in_window": len(scoped_feed),
                   "replica_entries": len(replica_entries),
                   "submission_record": len(submission_record)},
        "covered_window": {"lo": lo, "hi": hi},
        "beyond_replica": ({"rows": len(beyond), "first": beyond[0], "last": beyond[-1]}
                           if beyond else None),
        "diverge": diverge, "missing": missing, "pending": pending, "extra": extra,
        "chain_ok": chain_ok, "chain_breaks": chain_breaks,
        "deep_verification": None if decryptor is None else decryptor.via,
        "witness_checks": witness,
    }


def witness_findings(ordered_entries: List[Dict[str, Any]], opened: Dict[int, Dict[str, Any]],
                     lens_specs: Any = (), awaited: Any = (), keys: Any = None) -> Dict[str, Any]:
    """The replay and the floors over the rows deep verification opened, run
    only when every entry was opened, none is still awaited inside the SLA,
    and the first links to the chain's start. The rows are then walked as a
    chain (twin_custody.verify_rows), so a hole hidden from the feed as well, or
    an unsigned floor release, fails. With `keys` every signature is checked,
    the ledger's and each source's. Without, only that one is there: the
    report says which, under "signatures"."""
    if not ordered_entries:
        return {"ran": False, "why": "the replica holds no entries"}
    unopened = [e["primary_id"] for e in ordered_entries if e["primary_id"] not in opened]
    if unopened:
        return {"ran": False, "why": (f"{len(unopened)} replica entries were not opened and "
                                      f"verified, first {unopened[0]}")}
    if awaited:
        return {"ran": False, "why": (f"{len(awaited)} entries are still awaited inside the "
                                      f"SLA, first {awaited[0]}")}
    rows = [opened[e["primary_id"]] for e in ordered_entries]
    if rows[0].get("previous_hash") != "genesis":
        return {"ran": False, "why": (f"entry {rows[0].get('id')} is the replica's first and "
                                      f"does not link to the chain's start; the checks need "
                                      f"the chain from its first row")}
    from twin_custody import verify_rows
    from witness_checks import check_rows       # lazy: only deep verification needs it
    result = check_rows(rows, lens_specs)
    failing = verify_rows(rows, keys)
    if failing is not None:
        result["reasons"].insert(0, f"rows: entry {failing[0]} {failing[1]} ({failing[2]})")
        result["ok"] = False
    return {"ran": True, "signatures": "checked" if keys is not None else "not checked: no registry given", **result}


def detect(receiver_url: str, replica_id: str, feed_dsn: str,
           submission_record_path: Optional[str] = None,
           sla_seconds: Optional[int] = None,
           decryptor: Optional[Any] = None,
           primary_id_range: Optional[tuple] = None,
           read_token: Optional[str] = None,
           lens_specs: Optional[List[Dict[str, Any]]] = None,
           keys: Optional[Any] = None) -> Dict[str, Any]:
    meta = fetch_replica_meta(receiver_url, replica_id, read_token)
    sla = sla_seconds if sla_seconds is not None else int(meta.get("max_lag_seconds", 30))
    report = run_detection(
        replica_entries=fetch_replica_entries(receiver_url, replica_id, read_token),
        primary_feed=fetch_primary_feed(feed_dsn),
        submission_record=load_submission_record(submission_record_path),
        sla_seconds=sla, decryptor=decryptor, replica_id=replica_id,
        primary_id_range=primary_id_range, lens_specs=lens_specs, keys=keys)
    report["custody_model"] = meta.get("custody_model")
    report["site"] = meta.get("site")
    report["is_primary_evidence"] = meta.get("is_primary_evidence")
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description="Twin divergence detector (DAP v1)")
    ap.add_argument("--receiver-url", required=True)
    ap.add_argument("--replica-id", required=True)
    ap.add_argument("--feed-dsn", required=True,
                    help="read-only primary hash feed, e.g. host=... user=ledger_readonly ...")
    ap.add_argument("--submission-record", default=None)
    ap.add_argument("--sla-seconds", type=int, default=None)
    ap.add_argument("--key-file", default=None, help="custody A private key file")
    ap.add_argument("--custodian-url", default=None)
    ap.add_argument("--sign-key-file", default=None, help="customer signing key (custody D)")
    ap.add_argument("--requester", default="customer-audit")
    ap.add_argument("--read-token", default=None,
                    help="customer-held read-only token for the receiver's read routes")
    ap.add_argument("--lens", action="append", default=[],
                    help="a lens the customer holds (JSON: name, version, profile, regulation, "
                         "authority); repeatable. Replayed when deep verification is on")
    ap.add_argument("--signet-registry", default=None,
                    help="SIGNET's signed registry file: every signature is then checked. It holds "
                         "public keys only, so holding it lets nobody sign")
    ap.add_argument("--signet-root-key", default=None,
                    help="SIGNET's root public key, 64 hex, from somebody other than who sent the registry")
    args = ap.parse_args()
    from governance.authorized_by_attestation import attestation_keyset
    from governance.signet_attestation import ENV_REGISTRY, ENV_ROOT_KEY
    for name, given in ((ENV_REGISTRY, args.signet_registry), (ENV_ROOT_KEY, args.signet_root_key)):
        if given:
            os.environ[name] = given
    keys = attestation_keyset()
    keys = None if keys.is_empty() else keys
    lens_specs = []
    for path in args.lens:
        with open(path, "r", encoding="utf-8") as fh:
            lens_specs.append(json.load(fh))

    decryptor = None
    if args.key_file:
        decryptor = OptionADecryptor(open(args.key_file).read().strip())
    elif args.custodian_url and args.sign_key_file:
        decryptor = OptionDDecryptor(args.custodian_url, args.replica_id,
                                     open(args.sign_key_file).read().strip(),
                                     args.requester)

    report = detect(args.receiver_url, args.replica_id, args.feed_dsn,
                    args.submission_record, args.sla_seconds, decryptor,
                    read_token=args.read_token, lens_specs=lens_specs, keys=keys)
    print(json.dumps(report, indent=2, default=str))
    beyond = report["beyond_replica"]
    if beyond:
        print(f"WARNING: the primary holds {beyond['rows']} row(s) newer than the replica's "
              f"newest (ids {beyond['first']}..{beyond['last']}); each is PENDING inside the "
              f"SLA and MISSING after it", file=sys.stderr)
    if keys is None and decryptor is not None:
        print("WARNING: no signature was checked. Give --signet-registry and --signet-root-key; "
              "without them a row somebody else wrote looks like one of the ledger's own", file=sys.stderr)
    raise SystemExit(0 if report["verdict"] == "CLEAN" else 2)


if __name__ == "__main__":
    main()

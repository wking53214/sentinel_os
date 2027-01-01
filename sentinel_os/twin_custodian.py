"""twin_custodian -- neutral key custodian for custody model D (DAP-7).

Runs under its OWN credentials (third OS user, key material 0700 in its home).
Neither Sentinel nor the customer holds the recipient private key; decryption
happens only here, and every attempt -- granted or refused -- lands in a
hash-chained audit log where each entry is Ed25519-signed by the custodian
(past an hourly number, refused ones land there as a count: "Limits" below).

That log is the attribution layer: "Sentinel requested zero decrypts in the
audit window" is a signed, independently verifiable statement rather than a
promise. Refused attempts are logged too, with the claimed requester, so a
probe can show not only who read what, but who TRIED.

Authorization: a decrypt request must carry the CUSTOMER's Ed25519 signature
over {replica_id, primary_id, nonce, requester}. The custodian verifies it
against the customer signing key registered for that replica. Nonces are
single-use (replay of a captured authorization is refused and logged). The
envelope is opened only in the slot of that replica and row, since every
replica on model D is sealed to this one key.

Equal Footing Statements (POST /sign-statement): the custodian also signs a
borrower's statement (equal_footing.py), with a statement key of its own that
no one else holds, and only from the customer's sealed replica. The request
carries replica entries, which only this custodian can open; it decrypts each
one in its own slot, checks that the rows link unbroken from the first and
that each row's hash recomputes, checks that the lens the request names was
inserted on that chain with that content hash, and recomputes the statement
itself. The input comes from the customer, not the operator: the request
must carry the customer's signature over the replica, requester, a single-use
nonce, the decision, and digests of the lens and of the entries, so only
entries the customer vouches for from its own replica are signed over, and a
history rewritten after it was shipped (which the customer's witness would
catch) cannot be. Sealing to the custodian keeps the rows private to it; it
is the customer's signature, not the envelope, that says where they came
from. A statement is personal, so no one else may ask, and no one else may
read it: the customer names an X25519 reply key inside what it signs, and
the statement comes back sealed to that key, so a captured request is no
use to whoever submits it. A refusal's reason names only the custodian's
own checks, never text read from the sealed rows, since the log is public.
Every request, granted or refused, is logged as for decryption.

What the customer's signature is worth rests on the key the custodian has
registered for that replica, so registration is authenticated, and not by
Sentinel's operator, the party custody model D guards against:

  * Enrollment list. The custodian registers a key for a replica only if the
    custodian's own operator listed that exact key for it in a file only the
    custodian account can read (TWIN_CUSTODIAN_ENROLLMENT_FILE, default
    enrolled_keys.json in its home, mode 0600, reread on every registration).
    The customer hands its key over directly and confirms the fingerprint by
    a second channel; that step is procedure, not code. No list, no
    registration.
  * Proof of possession. The registration is signed with the key being
    registered (registration_payload).
  * Key change, two proofs. Replacing a replica's key also needs the current
    key's signature over the change (rotation_payload), so a stolen key alone
    cannot move the replica to a thief's key, and the listing alone cannot
    move it either. When the current key is lost or stolen, it is revoked
    first; the new key then needs only the listing and its own signature.
  * Revocation. POST /revoke-key, signed by the key revoked
    (revocation_payload) or authorized by the custodian operator's secret
    (TWIN_CUSTODIAN_OPERATOR_SECRET). A revoked key stops working for
    decryption and statements at once and, like a key replaced in a change,
    is retired: it can never be registered again, so an old registration
    cannot be replayed to bring it back. The retired list is a file, and
    each retirement is also a signed record in the audit log; at startup
    any retirement the log has and the file lacks is restored, so deleting
    or rolling back the file does not bring a retired key back.
  * Every registration and revocation is logged with the full public key it
    concerns, so the customer's probe can see a key that is not its own
    (refused ones up to the limit below).

Limits. Anyone who can reach the custodian can send it requests, and its log
is kept for good, so both are bounded (the TWIN_CUSTODIAN_* settings below):

  * A request body over the size limit is refused before it is parsed, and so
    is one that would take the bodies being received at one time past four of
    the largest.
  * A record nobody had to be authorized to cause (a refused request, or a
    repeat that changed nothing) is written in full up to an hourly number
    for each registered replica and kind of request; every replica id that
    is not registered shares one number. Past it the requests are answered as
    before and counted, and the count is logged (requests_not_logged): at
    once when the number is reached, then once an hour. A request the
    customer's signature authorized is always logged, as is every grant.
  * Requests a customer did sign for are limited for each replica by the
    minute (429, Retry-After). It is counted after the signature and the
    nonce are checked, so nobody else can use up a customer's allowance, and
    the nonce is not spent, so the same request can be sent again.

Connections, and reads of the log, are not limited here: that is for the proxy
in front of it.

What this does not cover: the custodian's own operator can still list a key
of its choosing. That operator already holds the decryption key, so this
adds no trust, but it holds only while the custodian is run by a party
separate from Sentinel, which is a deployment rule the code cannot check.

Reference implementation notes: state is file-backed JSON/JSONL under
~/custodian; a production custodian fronts this with durable storage. The
wire contract and log format are the normative parts (spec §7).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import math
import os
import stat
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import uvicorn
from fastapi import Body, FastAPI, Header, HTTPException, Response
from starlette.concurrency import run_in_threadpool

from twin_custody import (
    CustodyError,
    canonical_json,
    fingerprint,
    generate_recipient_keypair,
    generate_signing_keypair,
    open_envelope,
    seal,
    sign,
    verify_signature,
)


ENROLLMENT_FILE_ENV = "TWIN_CUSTODIAN_ENROLLMENT_FILE"
OPERATOR_SECRET_ENV = "TWIN_CUSTODIAN_OPERATOR_SECRET"

#: The limits and their defaults (module docstring, "Limits"). A statement
#: request carries every row of the customer's chain, so it has its own size.
LIMITS = {"TWIN_CUSTODIAN_MAX_BODY_BYTES": 8 * 1024 * 1024,
          "TWIN_CUSTODIAN_MAX_STATEMENT_BYTES": 64 * 1024 * 1024,
          "TWIN_CUSTODIAN_REQUESTS_PER_MINUTE": 12_000,
          "TWIN_CUSTODIAN_REFUSALS_LOGGED_PER_HOUR": 200}


def _limit(name: str) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return LIMITS[name]
    if not (raw.isascii() and raw.isdigit() and int(raw) > 0):
        raise ValueError(f"{name} must be a whole number above 0, not {raw!r}")
    return int(raw)

#: The audit log keeps one hash chain per replica, so one customer's records,
#: or a request naming a replica that does not exist, can never break the
#: chain another customer checks. A record that names no usable replica id
#: (a malformed request) goes on this chain, the custodian's own.
CUSTODIAN_CHAIN = ""
#: Records written before chains were split carry no "chain" field; they
#: verify as the single chain they were written as.
_LEGACY_CHAIN = None


def log_chain_of(replica_id: Any) -> str:
    """The audit-log chain a record about `replica_id` is written on."""
    return replica_id if isinstance(replica_id, str) and replica_id else CUSTODIAN_CHAIN


#: Longest text one logged field keeps. A refused request costs its sender
#: nothing and its record is kept for good, so what it claims is bounded.
#: Real ids, keys, signatures and nonces are far shorter.
MAX_LOGGED_CHARS = 1000


def _loggable(value: Any) -> Any:
    """`value` as the log may hold it. Much of a record is text a stranger
    sent, and the log is served as JSON in UTF-8: a value that cannot be
    written there (NaN, an unpaired surrogate) would leave the chain it lands
    on unreadable for good. Such a value is kept as text that says what it was."""
    if isinstance(value, str):
        text = value.encode("utf-8", "backslashreplace").decode("utf-8")
        return text if len(text) <= MAX_LOGGED_CHARS else (
            f"{text[:MAX_LOGGED_CHARS]}<cut, {len(value)} characters sent>")
    if value is None or isinstance(value, int) or (
            isinstance(value, float) and math.isfinite(value)):
        return value
    return f"<{type(value).__name__}>"


def _chain_of_record(rec: Dict[str, Any]) -> Any:
    return rec["chain"] if "chain" in rec else _LEGACY_CHAIN


def registration_payload(replica_id: str, customer_sign_pub: str) -> Dict[str, Any]:
    """What a customer signs, with the key it registers, to register it."""
    return {"purpose": "custodian_register", "replica_id": replica_id,
            "customer_sign_pub": customer_sign_pub}


def rotation_payload(replica_id: str, old_customer_sign_pub: str,
                     new_customer_sign_pub: str) -> Dict[str, Any]:
    """What the replica's current key signs to allow a change to a new key."""
    return {"purpose": "custodian_rotate", "replica_id": replica_id,
            "old_customer_sign_pub": old_customer_sign_pub,
            "new_customer_sign_pub": new_customer_sign_pub}


def revocation_payload(replica_id: str, customer_sign_pub: str) -> Dict[str, Any]:
    """What a key signs to revoke itself. It names the full key, so it can
    never revoke the key that replaces it."""
    return {"purpose": "custodian_revoke", "replica_id": replica_id,
            "customer_sign_pub": customer_sign_pub}


CHECKPOINT_PURPOSE = "custodian_checkpoint"


def checkpoint_payload(chain: str, seq: int, head_hash: str, issued_at: float) -> Dict[str, Any]:
    """What the custodian signs, with its log key, to commit to one chain's
    head: "this chain has `seq` records and the last one hashes to
    `head_hash`". A copy kept by someone else is what makes a later rewrite
    or a shortened log visible (check_checkpoints)."""
    return {"purpose": CHECKPOINT_PURPOSE, "chain": chain, "seq": seq,
            "head_hash": head_hash, "issued_at": issued_at}


class EnrollmentError(ValueError):
    """The enrollment list cannot be used. Its message names no path or
    content, since it is logged and the log is public."""


def load_enrollment(path: str) -> Dict[str, str]:
    """The custodian operator's list of replica id to customer signing key.
    Refused unless it is a regular file (not a link) that only its owner can
    read or write, holding a JSON object of non-empty strings. Opened without
    waiting, so a pipe left at the path is refused at once instead of holding
    the custodian's lock until something writes to it, and the file type is
    checked before anything is read, so a directory is refused the same way."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise EnrollmentError(f"enrollment list unreadable ({type(exc).__name__})") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise EnrollmentError("enrollment list is not a regular file")
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, encoding="utf-8") as fh:
        if st.st_mode & 0o077:
            raise EnrollmentError("enrollment list must be readable by the custodian alone "
                                  "(mode 0600)")
        try:
            data = json.load(fh)
        except ValueError as exc:
            raise EnrollmentError("enrollment list is not JSON") from exc
    if not isinstance(data, dict) or not all(
            isinstance(k, str) and k and isinstance(v, str) and v for k, v in data.items()):
        raise EnrollmentError("enrollment list must map replica ids to public keys")
    return data


def _signed(payload: Dict[str, Any], signature: Any, pub: str) -> bool:
    """A missing or malformed signature or key is an invalid signature."""
    if not isinstance(signature, str) or not signature:
        return False
    try:
        return verify_signature(payload, signature, pub)
    except Exception:
        return False


def _key_fp(pub: Any) -> Optional[str]:
    """Display label for a key in the log; the full key is logged beside it."""
    try:
        return fingerprint(pub)
    except Exception:
        return None


def _retirements_in(rec: Dict[str, Any]) -> List[Tuple[Any, str]]:
    """The keys one audit record says were retired: a granted revocation, or
    the previous key of a granted key change. Anything else retires nothing."""
    if rec.get("event") == "revoke_key" and rec.get("granted") is True:
        return [(rec.get("customer_sign_pub"), str(rec.get("by") or "revoke"))]
    if (rec.get("event") == "register_replica" and rec.get("granted") is True
            and rec.get("previous_customer_sign_pub")):
        return [(rec.get("previous_customer_sign_pub"), "rotation")]
    return []


class CustodianState:
    def __init__(self, home: str):
        self.home = home
        os.makedirs(home, mode=0o700, exist_ok=True)
        self._lock = threading.Lock()
        self.max_body = _limit("TWIN_CUSTODIAN_MAX_BODY_BYTES")
        self.max_statement = _limit("TWIN_CUSTODIAN_MAX_STATEMENT_BYTES")
        self.per_minute = _limit("TWIN_CUSTODIAN_REQUESTS_PER_MINUTE")
        self.refusals_logged = _limit("TWIN_CUSTODIAN_REFUSALS_LOGGED_PER_HOUR")
        # replica -> [minute started, requests its customer signed for]
        self._signed_for: Dict[str, List[float]] = {}
        # (registered replica or CUSTODIAN_CHAIN, kind of request) ->
        # [hour started, records written, requests counted and not yet
        # logged, when the first of those came, when the last did]
        self._refusals: Dict[Tuple[str, str], List[Any]] = {}
        self.keys_path = os.path.join(home, "keys.json")
        self.replicas_path = os.path.join(home, "replicas.json")
        self.log_path = os.path.join(home, "audit_log.jsonl")
        self.nonces_path = os.path.join(home, "nonces.json")
        self.retired_path = os.path.join(home, "retired_keys.json")
        self.enrollment_path = (os.environ.get(ENROLLMENT_FILE_ENV)
                                or os.path.join(home, "enrolled_keys.json"))
        if os.path.exists(self.keys_path):
            self.keys = json.load(open(self.keys_path))
        else:
            rpriv, rpub = generate_recipient_keypair()
            spriv, spub = generate_signing_keypair()
            self.keys = {"recipient_priv": rpriv, "recipient_pub": rpub,
                         "log_sign_priv": spriv, "log_sign_pub": spub}
            self._save_keys()
        if "statement_sign_priv" not in self.keys:
            # a key of its own for statements: a log signature and a statement
            # signature say different things and must not be interchangeable
            priv, pub = generate_signing_keypair()
            self.keys.update(statement_sign_priv=priv, statement_sign_pub=pub)
            self._save_keys()
        self.replicas: Dict[str, str] = (
            json.load(open(self.replicas_path)) if os.path.exists(self.replicas_path) else {})
        self.nonces = set(
            json.load(open(self.nonces_path)) if os.path.exists(self.nonces_path) else [])
        # full public key -> how and when it was retired; never removed
        self.retired: Dict[str, Dict[str, Any]] = (
            json.load(open(self.retired_path)) if os.path.exists(self.retired_path) else {})
        # chain -> (seq, curr_hash) of its last record
        self.heads: Dict[Any, Tuple[int, str]] = {}
        restored = False
        if os.path.exists(self.log_path):
            for line in open(self.log_path):
                if line.strip():
                    rec = json.loads(line)
                    self.heads[_chain_of_record(rec)] = (rec["seq"], rec["curr_hash"])
                    # A retirement the log records but the retired list lacks
                    # (the list was deleted or restored from an old copy) is
                    # retired again, if the record carries the log key's
                    # signature. A forged line retires nothing.
                    for pub, how in _retirements_in(rec):
                        if (isinstance(pub, str) and pub and pub not in self.retired
                                and _signed({k: v for k, v in rec.items() if k != "sig"},
                                            rec.get("sig"), self.keys["log_sign_pub"])):
                            self.retired[pub] = {"replica_id": rec.get("replica_id"), "by": how,
                                                 "ts": rec.get("ts"), "restored_from": "audit_log"}
                            restored = True
        if restored:
            self._save(self.retired_path, self.retired)

    def _save_keys(self) -> None:
        # Written whole to a new owner-only file beside it, then swapped in:
        # a failed write never touches the keys already there, and the file
        # in place is always 0600 whatever mode the old one had.
        fd, tmp = tempfile.mkstemp(prefix=".keys.", dir=self.home)
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(self.keys, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.keys_path)
        except BaseException:
            os.unlink(tmp)
            raise

    def _save(self, path: str, obj: Any) -> None:
        with open(path, "w") as fh:
            json.dump(obj, fh)

    def register(self, replica_id: str, customer_sign_pub: str) -> None:
        with self._lock:
            self.replicas[replica_id] = customer_sign_pub
            self._save(self.replicas_path, self.replicas)

    def enroll(self, replica_id: str, new_pub: str, reg_sig: Any,
               prev_sig: Any) -> Tuple[int, Optional[str], Optional[str], bool]:
        """Register new_pub for replica_id if every check passes. Returns
        (status, refusal or None, the key it replaced or None, whether this
        call changed anything). Decided and applied under the lock, so two
        registrations cannot both change the same replica on a stale view."""
        with self._lock:
            try:
                listed = load_enrollment(self.enrollment_path)
            except EnrollmentError as exc:
                return 503, f"registration disabled: {exc}", None, False
            if listed.get(replica_id) != new_pub:
                return 403, ("key is not the one the custodian's operator listed for this "
                             "replica"), None, False
            if new_pub in self.retired:
                return 403, "key was retired and can never be registered again", None, False
            if not _signed(registration_payload(replica_id, new_pub), reg_sig, new_pub):
                return 403, "registration not signed by the key being registered", None, False
            old = self.replicas.get(replica_id)
            if old == new_pub:
                return 200, None, None, False
            if old is not None and old not in self.retired:
                if not _signed(rotation_payload(replica_id, old, new_pub), prev_sig, old):
                    return 403, ("key change not signed by the replica's current key; if that "
                                 "key is lost or stolen, revoke it first"), None, False
                # retired before the new key is stored: a crash between the
                # two leaves the replica with no usable key, never two
                self.retired[old] = {"replica_id": replica_id, "by": "rotation",
                                     "ts": time.time()}
                self._save(self.retired_path, self.retired)
            self.replicas[replica_id] = new_pub
            self._save(self.replicas_path, self.replicas)
            return 200, None, old, True

    def revoke(self, replica_id: str, pub: str, by: str) -> Tuple[int, Optional[str], bool]:
        """Retire the replica's registered key. Returns (status, refusal or
        None, whether this call retired it). A key already retired is a
        harmless repeat."""
        with self._lock:
            if self.replicas.get(replica_id) != pub:
                return 403, "not the key registered for this replica", False
            if pub in self.retired:
                return 200, None, False
            self.retired[pub] = {"replica_id": replica_id, "by": by, "ts": time.time()}
            self._save(self.retired_path, self.retired)
            return 200, None, True

    def usable_key(self, replica_id: Any) -> Tuple[Optional[str], Optional[str]]:
        """(key, None) when the replica's key may authorize a request, else
        (None, why). Read under the lock a revocation takes, so a request
        checked after a revocation landed is refused."""
        with self._lock:
            pub = self.replicas.get(replica_id) if isinstance(replica_id, str) else None
            if not pub:
                return None, "replica not registered with custodian"
            if pub in self.retired:
                return None, "customer key revoked"
            return pub, None

    def log(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """Append one hash-chained, custodian-signed audit record to the
        chain of the replica the event names (log_chain_of)."""
        with self._lock:
            return self._append(event)

    def _append(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """log(), for a caller that holds the lock."""
        named = event.get("replica_id")
        event = {key: _loggable(value) for key, value in event.items()}
        # an id that had to be rewritten names no replica
        chain = log_chain_of(named if event.get("replica_id") == named else None)
        seq, prev_hash = self.heads.get(chain, (0, "genesis"))
        seq += 1
        core = {"seq": seq, "ts": time.time(), "prev_hash": prev_hash, **event,
                "chain": chain}
        curr_hash = hashlib.sha256(canonical_json(core)).hexdigest()
        record = {**core, "curr_hash": curr_hash,
                  "sig": sign({**core, "curr_hash": curr_hash}, self.keys["log_sign_priv"])}
        # Created owner-only, and refuses a symlink at the path, so the
        # custody audit trail cannot be read by other users or redirected.
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(self.log_path, flags, 0o600), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
        self.heads[chain] = (seq, curr_hash)
        return record

    def log_unauthorized(self, event: Dict[str, Any]) -> None:
        """log(), for a record nobody had to be authorized to cause: written
        in full up to the hourly number, counted past it."""
        with self._lock:
            named, now = event.get("replica_id"), time.time()
            replica = named if isinstance(named, str) and named in self.replicas else CUSTODIAN_CHAIN
            key = (replica, event["event"])
            self._log_count(key, now)
            hour = self._refusals.setdefault(key, [now, 0, 0, now, now])
            if hour[1] < self.refusals_logged:
                hour[1] += 1
                self._append(event)
                return
            hour[3] = hour[3] if hour[2] else now
            hour[2], hour[4] = hour[2] + 1, now
            if hour[1] == self.refusals_logged:    # the first one: say so now
                hour[1] += 1
                self._append_count(key, hour)

    def _append_count(self, key: Tuple[str, str], hour: List[Any]) -> None:
        self._append({"event": "requests_not_logged", "replica_id": key[0] or None,
                      "request_event": key[1], "count": hour[2],
                      "from_ts": hour[3], "to_ts": hour[4]})
        hour[2] = 0

    def _log_count(self, key: Tuple[str, str], now: float, hour_over: bool = False) -> None:
        """Once its hour is over, log what was counted and start afresh."""
        hour = self._refusals.get(key)
        if hour and (hour_over or not 0 <= now - hour[0] < 3600):
            if hour[2]:
                self._append_count(key, hour)
            del self._refusals[key]

    def log_counts(self, hour_over: bool = False) -> None:
        """Log every count whose hour is over, or all of them (at shutdown)."""
        with self._lock:
            for key in list(self._refusals):
                self._log_count(key, time.time(), hour_over)

    def checkpoint(self, replica_id: Any) -> Dict[str, Any]:
        """A signed checkpoint of the chain of `replica_id`, as it stands
        now. Issuing one writes nothing to the log."""
        with self._lock:
            chain = log_chain_of(replica_id)
            seq, head_hash = self.heads.get(chain, (0, "genesis"))
            payload = checkpoint_payload(chain, seq, head_hash, time.time())
            return {**payload, "sig": sign(payload, self.keys["log_sign_priv"])}

    def admit(self, replica_id: str, nonce: str) -> Tuple[Optional[str], int]:
        """Take a request the customer's signature authorized: spend its nonce
        and count it against the replica's minute. Returns (refusal or None,
        seconds to wait when it is the minute that refused it, else 0). A
        replay is refused first, so replaying uses up nothing."""
        with self._lock:
            if nonce in self.nonces:
                return "nonce replay", 0
            now = time.monotonic()
            minute = self._signed_for.get(replica_id)
            if minute is None or now - minute[0] >= 60:
                minute = self._signed_for[replica_id] = [now, 0]
            if minute[1] >= self.per_minute:
                return ("too many requests for this replica",
                        max(1, math.ceil(60 - (now - minute[0]))))
            minute[1] += 1
            self.nonces.add(nonce)
            self._save(self.nonces_path, sorted(self.nonces))
            return None, 0


STATEMENT_REQUEST_FIELDS = ("decision_hash", "lens", "entries", "nonce", "reply_pub", "auth_sig")


class CustodianRefusal(ValueError):
    """A check of the custodian's own, whose message quotes nothing read
    from inside an envelope and so may be logged and returned."""


def statement_reply_aad(replica_id: str, decision_hash: str, nonce: Any) -> Dict[str, Any]:
    """The slot a sealed statement opens in: this replica, this decision,
    this request."""
    return {"replica_id": replica_id, "decision_hash": decision_hash, "nonce": nonce}
LENS_SPEC_KEYS = ("name", "version", "profile", "regulation", "authority")


def statement_authorization(replica_id: Any, requester: str, nonce: Any, decision_hash: Any,
                            lens: Any, entries: Any, reply_pub: Any) -> Dict[str, Any]:
    """What the customer signs to ask for one statement. The lens and the
    entries enter as full SHA-256 digests, so a signed request cannot be
    reused with other rows or another rulebook, and the reply key is signed
    over, so no one can redirect the statement to a key of their own."""
    return {"purpose": "sign_statement", "replica_id": replica_id, "requester": requester,
            "nonce": nonce, "decision_hash": decision_hash, "reply_pub": reply_pub,
            "lens_digest": hashlib.sha256(canonical_json(lens)).hexdigest(),
            "entries_digest": hashlib.sha256(canonical_json(entries)).hexdigest()}


def statement_from_replica(replica_id: str, entries: list, decision_hash: str,
                           lens_spec: Dict[str, Any], recipient_priv: str,
                           statement_priv: str, statement_pub: str) -> Dict[str, Any]:
    """Open the customer's sealed entries and sign the statement they give.

    Raises (CustodyError, ValueError, KeyError, TypeError) when it cannot
    honestly be made: an envelope that does not open in its slot, a row
    whose hash does not recompute or that does not link to the row before
    (the first must link to "genesis"), a lens the chain did not insert with
    this content hash, or a statement equal_footing refuses. Signature
    attestations on the rows are not checked here: that is the witness's
    walk (twin_custody.verify_rows), which holds the attestation keys.
    """
    # lazy: the decryption path never needs the lens code
    import equal_footing as ef
    from cassette_forensics import compute_cassette_hash
    from regulatory_cassette_interface import validate_regulatory_cassette
    from regulatory_cassettes import binding_precedent as bp
    from twin_custody import recompute_current_hash

    missing = [key for key in LENS_SPEC_KEYS if key not in lens_spec]
    if missing:
        raise CustodianRefusal(f"lens is missing {missing}")
    rows = []
    previous = "genesis"
    for entry in entries:
        aad = {"replica_id": replica_id, "primary_id": int(entry["primary_id"]),
               "current_hash": entry["current_hash"]}
        row = json.loads(open_envelope(entry["envelope"], recipient_priv, aad))
        if row.get("id") != aad["primary_id"] or row.get("current_hash") != aad["current_hash"]:
            raise CustodianRefusal(f"entry {aad['primary_id']}: sealed row is not the row its "
                                   f"slot names")
        if row.get("previous_hash") != previous:
            raise CustodianRefusal(f"entry {aad['primary_id']}: does not link to the row before it; "
                                   f"entries must run unbroken from the chain's first row")
        if recompute_current_hash(row) != row["current_hash"]:
            raise CustodianRefusal(f"entry {aad['primary_id']}: hash does not recompute")
        rows.append(row)
        previous = row["current_hash"]

    lens = bp.BindingPrecedentLens(
        name=lens_spec["name"], version=lens_spec["version"], profile=lens_spec["profile"],
        precedent_source=lambda limit: [], regulation=lens_spec["regulation"],
        authority=lens_spec["authority"])
    content_hash = compute_cassette_hash(validate_regulatory_cassette(lens))
    inserted = [row for row in rows if row.get("record_kind") == "regulatory_cassette_inserted"
                and row.get("cassette_version") == lens.identity]
    if not inserted or any(row.get("cassette_hash") != content_hash for row in inserted):
        raise CustodianRefusal(f"the chain does not insert lens {lens.identity!r} with this "
                               f"lens's content hash")
    return ef.build_statement(rows, decision_hash, lens.identity, lens_spec["profile"],
                              content_hash, statement_priv, statement_pub)


class BodyLimit:
    """Refuses a request body that is too large before anything parses it: by
    its declared length, and by what really arrives. Also bounds the bodies
    being received at one time, by bytes that came, so a connection that
    sends nothing holds nothing."""

    def __init__(self, app: Any, state: CustodianState):
        self.app, self.state = app, state
        self.in_flight = 0
        self.max_in_flight = 4 * max(state.max_body, state.max_statement)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = (self.state.max_statement if scope["path"] == "/sign-statement"
                 else self.state.max_body)
        declared = dict(scope["headers"]).get(b"content-length", b"")
        declared = int(declared) if declared.isdigit() else 0
        came = 0

        async def limited():
            nonlocal came
            message = {} if declared > limit else await receive()
            size = len(message.get("body", b""))
            came += size
            self.in_flight += size
            if declared > limit or came > limit:
                await run_in_threadpool(self.state.log_unauthorized, {
                    "event": "request_too_large", "replica_id": None, "path": scope["path"],
                    "granted": False, "reason": f"request body over {limit} bytes"})
                raise HTTPException(status_code=413, detail=f"request body over {limit} bytes")
            if self.in_flight > self.max_in_flight:
                raise HTTPException(status_code=503, detail="too much being received at once",
                                    headers={"Retry-After": "1"})
            return message

        try:
            await self.app(scope, limited, send)
        finally:
            self.in_flight -= came


def build_app(state: CustodianState) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        state.log_counts(hour_over=True)

    app = FastAPI(title="twin-custodian", version="1.0", lifespan=lifespan)
    app.add_middleware(BodyLimit, state=state)

    @app.get("/health")
    def health():
        return {"ok": True, "role": "custodian"}

    @app.get("/public-keys")
    def public_keys():
        return {"recipient_pub": state.keys["recipient_pub"],
                "recipient_fp": fingerprint(state.keys["recipient_pub"]),
                "log_sign_pub": state.keys["log_sign_pub"],
                "statement_sign_pub": state.keys["statement_sign_pub"]}

    @app.post("/register-replica")
    def register(body: Dict[str, Any]):
        for f in ("replica_id", "customer_sign_pub"):
            if not body.get(f) or not isinstance(body.get(f), str):
                raise HTTPException(status_code=422, detail=f"missing '{f}'")
        replica_id, new_pub = body["replica_id"], body["customer_sign_pub"]
        status, why, replaced, changed = state.enroll(replica_id, new_pub, body.get("reg_sig"),
                                                      body.get("prev_sig"))
        entry = {"event": "register_replica", "replica_id": replica_id,
                 "requester": str(body.get("requester", "customer")),
                 "customer_sign_pub": new_pub, "key_fp": _key_fp(new_pub),
                 "granted": why is None}
        if replaced:
            entry.update(previous_customer_sign_pub=replaced, previous_key_fp=_key_fp(replaced))
        if why:
            entry["reason"] = why
        if why or not changed:
            state.log_unauthorized(entry)
        else:
            state.log(entry)
        if why:
            raise HTTPException(status_code=status, detail=why)
        return {"registered": replica_id, "key_fp": _key_fp(new_pub)}

    @app.post("/revoke-key")
    def revoke_key(body: Dict[str, Any], authorization: Optional[str] = Header(default=None)):
        replica_id, pub = body.get("replica_id"), body.get("customer_sign_pub")
        if not (isinstance(replica_id, str) and replica_id and isinstance(pub, str) and pub):
            raise HTTPException(status_code=422, detail="replica_id and customer_sign_pub required")
        logged = {"event": "revoke_key", "replica_id": replica_id,
                  "customer_sign_pub": pub, "key_fp": _key_fp(pub)}

        def refuse(status_code: int, why: str, by: str):
            state.log_unauthorized({**logged, "by": by, "granted": False, "reason": why})
            raise HTTPException(status_code=status_code, detail=why)

        if body.get("revoke_sig") is not None:
            by = "customer"
            if not _signed(revocation_payload(replica_id, pub), body["revoke_sig"], pub):
                refuse(403, "revocation not signed by the key it revokes", by)
        else:
            by = "operator"
            secret = os.environ.get(OPERATOR_SECRET_ENV, "")
            if not secret:
                refuse(503, "operator revocation disabled: operator secret not configured", by)
            token = (authorization or "").removeprefix("Bearer ").strip()
            if not token or not hmac.compare_digest(token.encode(), secret.encode()):
                refuse(401, "bad operator token", by)
        status_code, why, retired_now = state.revoke(replica_id, pub, by)
        if why:
            refuse(status_code, why, by)
        (state.log if retired_now else state.log_unauthorized)(
            {**logged, "by": by, "granted": True, "already_retired": not retired_now})
        return {"revoked": _key_fp(pub), "already_retired": not retired_now}

    @app.post("/decrypt")
    def decrypt(body: Dict[str, Any]):
        replica_id = body.get("replica_id")
        primary_id = body.get("primary_id")
        requester = str(body.get("requester", "unknown"))
        refuse: Optional[str] = None
        wait = 0

        customer_pub, unusable = state.usable_key(replica_id)
        if unusable:
            refuse = unusable
        elif not all(k in body for k in ("envelope", "aad", "nonce", "auth_sig")):
            refuse = "missing envelope/aad/nonce/auth_sig"
        else:
            auth_payload = {"replica_id": replica_id, "primary_id": primary_id,
                            "nonce": body["nonce"], "requester": requester}
            if not _signed(auth_payload, body["auth_sig"], customer_pub):
                refuse = "customer authorization signature invalid"
            else:
                refuse, wait = state.admit(replica_id, str(body["nonce"]))

        # the nonce is logged so the customer can match every grant against
        # the requests it really sent (twin_probe.assess_custodian_log)
        nonce = None if body.get("nonce") is None else str(body.get("nonce"))
        if refuse:
            state.log_unauthorized({"event": "decrypt", "replica_id": replica_id,
                                    "primary_id": primary_id, "requester": requester,
                                    "nonce": nonce, "granted": False, "reason": refuse})
            raise HTTPException(status_code=429 if wait else 403, detail=refuse,
                                headers={"Retry-After": str(wait)} if wait else None)

        try:
            if not isinstance(body["envelope"], dict) or not isinstance(body["aad"], dict):
                raise CustodyError("envelope and aad must be objects")
            # The slot is built here from the ids the customer signed, never
            # taken from the request: every replica's rows are sealed to this
            # one key, so an envelope opened in a slot the caller names could
            # be another customer's.
            plaintext = open_envelope(body["envelope"], state.keys["recipient_priv"],
                                      {"replica_id": replica_id, "primary_id": primary_id,
                                       "current_hash": body["aad"].get("current_hash")})
        except Exception as exc:   # the nonce is spent, so every failure is logged
            why = (str(exc) if isinstance(exc, CustodyError)
                   else f"envelope failed to open: {type(exc).__name__}")
            state.log({"event": "decrypt", "replica_id": replica_id,
                       "primary_id": primary_id, "requester": requester, "nonce": nonce,
                       "granted": False, "reason": f"envelope failed: {why}"})
            raise HTTPException(status_code=422, detail=why)

        state.log({"event": "decrypt", "replica_id": replica_id,
                   "primary_id": primary_id, "requester": requester, "nonce": nonce,
                   "granted": True})
        return {"plaintext_b64": base64.b64encode(plaintext).decode("ascii")}

    @app.post("/sign-statement")
    def sign_statement(body: Any = Body(...)):
        # Every request is logged, so a malformed one is a logged refusal,
        # never a framework 422 or a 500 with no record. The log holds only
        # text here: a value the body parser accepts but JSON cannot render
        # (NaN) would otherwise stop the log from being served.
        def text(value):
            return value if value is None or isinstance(value, str) else f"<{type(value).__name__}>"

        if not isinstance(body, dict):
            state.log_unauthorized({"event": "sign_statement", "replica_id": None,
                                    "requester": "unknown", "decision_hash": None,
                                    "granted": False,
                                    "reason": "request body must be an object"})
            raise HTTPException(status_code=422, detail="request body must be an object")
        replica_id = body.get("replica_id")
        requester = str(body.get("requester", "unknown"))
        decision_hash = body.get("decision_hash")
        logged = {"event": "sign_statement", "replica_id": text(replica_id),
                  "requester": requester, "decision_hash": text(decision_hash),
                  "nonce": None if body.get("nonce") is None else str(body.get("nonce"))}

        admitted = False

        def refuse(status: int, why: str, wait: int = 0):
            (state.log if admitted else state.log_unauthorized)(
                {**logged, "granted": False, "reason": why})
            raise HTTPException(status_code=status, detail=why,
                                headers={"Retry-After": str(wait)} if wait else None)

        customer_pub, unusable = state.usable_key(replica_id)
        if unusable:
            refuse(403, unusable)
        missing = [k for k in STATEMENT_REQUEST_FIELDS if k not in body]
        if missing:
            refuse(403, f"missing {missing}")
        lens, entries = body["lens"], body["entries"]
        if not isinstance(lens, dict) or not isinstance(entries, list) or not entries:
            refuse(422, "lens must be an object and entries a non-empty list")
        if not isinstance(decision_hash, str):
            refuse(422, "decision_hash must be a string")
        try:
            signed = verify_signature(statement_authorization(
                replica_id, requester, body["nonce"], decision_hash, lens, entries,
                body["reply_pub"]), body["auth_sig"], customer_pub)
        except Exception:
            signed = False      # a malformed signature is an invalid one
        if not signed:
            refuse(403, "customer authorization signature invalid")
        why, wait = state.admit(replica_id, str(body["nonce"]))
        if why:
            refuse(429 if wait else 403, why, wait)
        admitted = True

        try:
            statement = statement_from_replica(
                replica_id, entries, decision_hash, lens, state.keys["recipient_priv"],
                state.keys["statement_sign_priv"], state.keys["statement_sign_pub"])
        except (CustodianRefusal, CustodyError) as exc:   # neither quotes a sealed row
            refuse(422, f"no statement: {exc}")
        except Exception as exc:   # the nonce is spent, so every failure is logged
            # the message may quote the sealed rows, and the log is public
            refuse(422, f"no statement: the entries or the lens could not be made into one "
                        f"({type(exc).__name__})")
        try:
            sealed = seal(canonical_json(statement), body["reply_pub"],
                          statement_reply_aad(replica_id, decision_hash, body["nonce"]))
        except Exception:
            refuse(422, "no statement: reply_pub is not an X25519 public key")

        state.log({**logged, "granted": True, "lens_identity": statement["lens_identity"],
                   "statement_digest": hashlib.sha256(canonical_json(statement)).hexdigest()})
        return {"sealed_statement": sealed,
                "statement_sign_pub": state.keys["statement_sign_pub"]}

    @app.get("/checkpoint")
    def checkpoint(replica_id: str):
        """A checkpoint of one replica's chain, signed with the log key."""
        if not replica_id:
            raise HTTPException(status_code=422, detail="replica_id required")
        return {"checkpoint": state.checkpoint(replica_id),
                "log_sign_pub": state.keys["log_sign_pub"]}

    @app.get("/audit-log")
    def audit_log(replica_id: Optional[str] = None):
        state.log_counts()
        events = []
        if os.path.exists(state.log_path):
            for line in open(state.log_path):
                if line.strip():
                    rec = json.loads(line)
                    # one replica's chain, whole: records about that replica,
                    # and nothing else (legacy records by the id they name)
                    chain = _chain_of_record(rec)
                    if replica_id is None or (chain if chain is not _LEGACY_CHAIN
                                              else rec.get("replica_id")) == replica_id:
                        events.append(rec)
        # Escaped to ASCII, as the log itself is written: a record from before
        # _loggable may hold what the framework's own rendering refuses.
        return Response(json.dumps({"events": events,
                                    "log_sign_pub": state.keys["log_sign_pub"]}),
                        media_type="application/json")

    return app


def verify_audit_log(events: list, log_sign_pub: str) -> Dict[str, Any]:
    """Customer/regulator-side verification of the custodian log: every
    chain in it intact from genesis and every record custodian-signed. The
    whole log or one replica's chain (GET /audit-log?replica_id=) verifies
    the same way. Importable; used by the probe."""
    prev: Dict[Any, str] = {}
    for rec in events:
        chain = _chain_of_record(rec)
        core = {k: v for k, v in rec.items() if k not in ("curr_hash", "sig")}
        expected = hashlib.sha256(canonical_json(core)).hexdigest()
        if rec.get("prev_hash") != prev.get(chain, "genesis") or rec.get("curr_hash") != expected:
            return {"ok": False, "at_seq": rec.get("seq"), "chain": chain,
                    "why": "hash chain break"}
        if not verify_signature({**core, "curr_hash": rec["curr_hash"]}, rec.get("sig", ""),
                                log_sign_pub):
            return {"ok": False, "at_seq": rec.get("seq"), "chain": chain,
                    "why": "bad custodian signature"}
        prev[chain] = rec["curr_hash"]
    return {"ok": True, "records": len(events), "chains": len(prev)}


def verify_checkpoint(checkpoint: Any, log_sign_pub: str) -> bool:
    """True when `checkpoint` is well formed and signed by `log_sign_pub`."""
    if not isinstance(checkpoint, dict):
        return False
    chain, seq, head = checkpoint.get("chain"), checkpoint.get("seq"), checkpoint.get("head_hash")
    issued_at = checkpoint.get("issued_at")
    if (checkpoint.get("purpose") != CHECKPOINT_PURPOSE or not isinstance(chain, str)
            or not isinstance(seq, int) or isinstance(seq, bool) or seq < 0
            or not isinstance(head, str) or not isinstance(issued_at, (int, float))
            or isinstance(issued_at, bool)):
        return False
    if (seq == 0) != (head == "genesis"):
        return False
    return verify_signature(checkpoint_payload(chain, seq, head, issued_at),
                            checkpoint.get("sig", ""), log_sign_pub)


def _vouched_time(recorded_at: Any, issued_at: Any) -> Optional[float]:
    """The earlier of a kept copy's two times, or None unless both are finite
    numbers: the keeper's record time alone can be re-stamped on an old
    checkpoint, and the custodian's signed time alone can run ahead."""
    times = (recorded_at, issued_at)
    if not all(isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t)
               for t in times):
        return None
    return float(min(times))


def check_checkpoints(chain: str, chain_events: list, copies: list, log_sign_pub: str,
                      max_age_seconds: Optional[float] = None,
                      now: Optional[float] = None) -> Dict[str, Any]:
    """Hold one chain of the custodian's log, as served now, to every
    checkpoint the custodian signed for it that someone else kept.

    `copies` is a list of {"source", "checkpoint", "recorded_at"}: where the
    copy was kept (the customer's twin, Sentinel's ledger), the signed
    checkpoint, and when that keeper recorded it (seconds since the epoch,
    or None). Copies of other chains are skipped. Each verified checkpoint
    must still hold: the chain served now has a record at its `seq` whose
    hash is its `head_hash`. A shorter chain or a different record there
    means the custodian removed or rewrote history it had signed for. Two
    verified checkpoints that name different heads for the same `seq` are
    the custodian's own signed proof that it showed two histories. A copy
    the log key did not sign is a finding too: whoever stored it is not
    following the protocol.

    With `max_age_seconds`, the newest verified copy must be fresh within
    that many seconds of `now`, so a custodian that stops handing out
    checkpoints is a finding, not a silence. A copy is as fresh as the
    earlier of two times: when its keeper recorded it, and when the
    custodian signed it (`issued_at`). So a keeper that records an old
    checkpoint again does not make a silent custodian look current, and a
    custodian clock running ahead does not either. A copy whose times are
    not both finite numbers counts for nothing here. Without
    `max_age_seconds` the check is reported and finds nothing about age.
    """
    heads = {ev.get("seq"): ev.get("curr_hash") for ev in chain_events}
    length = max((s for s in heads if isinstance(s, int)), default=0)
    findings = []
    seen: Dict[int, str] = {}
    verified = 0
    newest = None
    for copy in copies:
        cp = copy.get("checkpoint") if isinstance(copy, dict) else None
        source = copy.get("source", "unknown") if isinstance(copy, dict) else "unknown"
        if isinstance(cp, dict) and cp.get("chain") != chain:
            continue
        if not verify_checkpoint(cp, log_sign_pub):
            findings.append(f"checkpoint kept by {source} is not signed by the custodian log key")
            continue
        verified += 1
        seq, head = cp["seq"], cp["head_hash"]
        if seq in seen and seen[seq] != head:
            findings.append(f"custodian signed two different heads for seq {seq}")
        seen.setdefault(seq, head)
        if seq > length:
            findings.append(f"custodian log is shorter than the checkpoint at seq {seq} "
                            f"kept by {source}")
        elif seq > 0 and heads.get(seq) != head:
            findings.append(f"custodian log differs from the checkpoint at seq {seq} "
                            f"kept by {source}")
        fresh_at = _vouched_time(copy.get("recorded_at"), cp["issued_at"])
        if fresh_at is not None:
            newest = fresh_at if newest is None else max(newest, fresh_at)
    stale = None
    if max_age_seconds is not None:
        clock = time.time() if now is None else now
        stale = newest is None or clock - newest > max_age_seconds
        if stale:
            findings.append(f"no custodian checkpoint recorded in the last "
                            f"{max_age_seconds:g} seconds")
    return {"copies": verified, "newest_recorded_at": newest, "log_length": length,
            "stale": stale, "findings": findings}


def main() -> None:
    home = os.environ.get("TWIN_CUSTODIAN_HOME", os.path.expanduser("~/custodian"))
    port = int(os.environ.get("TWIN_CUSTODIAN_PORT", "8400"))
    uvicorn.run(build_app(CustodianState(home)), host="127.0.0.1", port=port,
                log_level="warning")


if __name__ == "__main__":
    main()

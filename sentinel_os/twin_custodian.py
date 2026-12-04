"""twin_custodian -- neutral key custodian for custody model D (DAP-7).

Runs under its OWN credentials (third OS user, key material 0700 in its home).
Neither Sentinel nor the customer holds the recipient private key; decryption
happens only here, and every attempt -- granted or refused -- lands in a
hash-chained audit log where each entry is Ed25519-signed by the custodian.

That log is the attribution layer: "Sentinel requested zero decrypts in the
audit window" is a signed, independently verifiable statement rather than a
promise. Refused attempts are logged too, with the claimed requester, so a
probe can show not only who read what, but who TRIED.

Authorization: a decrypt request must carry the CUSTOMER's Ed25519 signature
over {replica_id, primary_id, nonce, requester}. The custodian verifies it
against the customer signing key registered for that replica. Nonces are
single-use (replay of a captured authorization is refused and logged).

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
registered for that replica. Registration here is unauthenticated, so anyone
who can reach the custodian (an operator included) can register a key of
their own for a replica, and a statement request signed with it is then
accepted. Until registration is authenticated, "only the customer can ask"
holds only as far as the custodian's network boundary holds.

Reference implementation notes: registration is unauthenticated and state is
file-backed JSON/JSONL under ~/custodian; a production custodian fronts this
with its own customer authentication and durable storage. The wire contract
and log format are the normative parts (spec §7).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import threading
import time
from typing import Any, Dict, Optional

import uvicorn
from fastapi import Body, FastAPI, HTTPException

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


class CustodianState:
    def __init__(self, home: str):
        self.home = home
        os.makedirs(home, mode=0o700, exist_ok=True)
        self._lock = threading.Lock()
        self.keys_path = os.path.join(home, "keys.json")
        self.replicas_path = os.path.join(home, "replicas.json")
        self.log_path = os.path.join(home, "audit_log.jsonl")
        self.nonces_path = os.path.join(home, "nonces.json")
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
        self.last_hash = "genesis"
        self.seq = 0
        if os.path.exists(self.log_path):
            for line in open(self.log_path):
                if line.strip():
                    rec = json.loads(line)
                    self.last_hash = rec["curr_hash"]
                    self.seq = rec["seq"]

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

    def log(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """Append one hash-chained, custodian-signed audit record."""
        with self._lock:
            self.seq += 1
            core = {"seq": self.seq, "ts": time.time(), "prev_hash": self.last_hash, **event}
            curr_hash = hashlib.sha256(canonical_json(core)).hexdigest()
            record = {**core, "curr_hash": curr_hash,
                      "sig": sign({**core, "curr_hash": curr_hash}, self.keys["log_sign_priv"])}
            # Created owner-only, and refuses a symlink at the path, so the
            # custody audit trail cannot be read by other users or redirected.
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
            with os.fdopen(os.open(self.log_path, flags, 0o600), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
            self.last_hash = curr_hash
            return record

    def consume_nonce(self, nonce: str) -> bool:
        with self._lock:
            if nonce in self.nonces:
                return False
            self.nonces.add(nonce)
            self._save(self.nonces_path, sorted(self.nonces))
            return True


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


def build_app(state: CustodianState) -> FastAPI:
    app = FastAPI(title="twin-custodian", version="1.0")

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
            if not body.get(f):
                raise HTTPException(status_code=422, detail=f"missing '{f}'")
        state.register(body["replica_id"], body["customer_sign_pub"])
        state.log({"event": "register_replica", "replica_id": body["replica_id"],
                   "requester": body.get("requester", "customer"), "granted": True})
        return {"registered": body["replica_id"]}

    @app.post("/decrypt")
    def decrypt(body: Dict[str, Any]):
        replica_id = body.get("replica_id")
        primary_id = body.get("primary_id")
        requester = str(body.get("requester", "unknown"))
        refuse: Optional[str] = None

        customer_pub = state.replicas.get(replica_id or "")
        if not customer_pub:
            refuse = "replica not registered with custodian"
        elif not all(k in body for k in ("envelope", "aad", "nonce", "auth_sig")):
            refuse = "missing envelope/aad/nonce/auth_sig"
        else:
            auth_payload = {"replica_id": replica_id, "primary_id": primary_id,
                            "nonce": body["nonce"], "requester": requester}
            if not verify_signature(auth_payload, body["auth_sig"], customer_pub):
                refuse = "customer authorization signature invalid"
            elif not state.consume_nonce(str(body["nonce"])):
                refuse = "nonce replay"

        if refuse:
            state.log({"event": "decrypt", "replica_id": replica_id,
                       "primary_id": primary_id, "requester": requester,
                       "granted": False, "reason": refuse})
            raise HTTPException(status_code=403, detail=refuse)

        try:
            plaintext = open_envelope(body["envelope"], state.keys["recipient_priv"],
                                      body["aad"])
        except CustodyError as exc:
            state.log({"event": "decrypt", "replica_id": replica_id,
                       "primary_id": primary_id, "requester": requester,
                       "granted": False, "reason": f"envelope failed: {exc}"})
            raise HTTPException(status_code=422, detail=str(exc))

        state.log({"event": "decrypt", "replica_id": replica_id,
                   "primary_id": primary_id, "requester": requester, "granted": True})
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
            state.log({"event": "sign_statement", "replica_id": None, "requester": "unknown",
                       "decision_hash": None, "granted": False,
                       "reason": "request body must be an object"})
            raise HTTPException(status_code=422, detail="request body must be an object")
        replica_id = body.get("replica_id")
        requester = str(body.get("requester", "unknown"))
        decision_hash = body.get("decision_hash")
        logged = {"event": "sign_statement", "replica_id": text(replica_id),
                  "requester": requester, "decision_hash": text(decision_hash)}

        def refuse(status: int, why: str):
            state.log({**logged, "granted": False, "reason": why})
            raise HTTPException(status_code=status, detail=why)

        customer_pub = state.replicas.get(replica_id) if isinstance(replica_id, str) else None
        if not customer_pub:
            refuse(403, "replica not registered with custodian")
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
        if not state.consume_nonce(str(body["nonce"])):
            refuse(403, "nonce replay")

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

    @app.get("/audit-log")
    def audit_log(replica_id: Optional[str] = None):
        events = []
        if os.path.exists(state.log_path):
            for line in open(state.log_path):
                if line.strip():
                    rec = json.loads(line)
                    if replica_id is None or rec.get("replica_id") == replica_id:
                        events.append(rec)
        return {"events": events, "log_sign_pub": state.keys["log_sign_pub"]}

    return app


def verify_audit_log(events: list, log_sign_pub: str) -> Dict[str, Any]:
    """Customer/regulator-side verification of the custodian log: hash chain
    intact and every record custodian-signed. Importable; used by the probe."""
    prev = "genesis"
    for rec in events:
        core = {k: v for k, v in rec.items() if k not in ("curr_hash", "sig")}
        expected = hashlib.sha256(canonical_json(core)).hexdigest()
        if rec.get("prev_hash") != prev or rec.get("curr_hash") != expected:
            return {"ok": False, "at_seq": rec.get("seq"), "why": "hash chain break"}
        if not verify_signature({**core, "curr_hash": rec["curr_hash"]}, rec.get("sig", ""),
                                log_sign_pub):
            return {"ok": False, "at_seq": rec.get("seq"), "why": "bad custodian signature"}
        prev = rec["curr_hash"]
    return {"ok": True, "records": len(events)}


def main() -> None:
    home = os.environ.get("TWIN_CUSTODIAN_HOME", os.path.expanduser("~/custodian"))
    port = int(os.environ.get("TWIN_CUSTODIAN_PORT", "8400"))
    uvicorn.run(build_app(CustodianState(home)), host="127.0.0.1", port=port,
                log_level="warning")


if __name__ == "__main__":
    main()

"""
signet_attestation -- row signatures and the head anchor, signed by SIGNET.

With the shared key (ICEBERG_LEDGER_ATTESTATION_KEY) the program that writes the ledger also holds the key that signs
it, and everybody who can check a signature can make one. SIGNET (https://github.com/wking53214/SIGNET) is a separate
program, under its own account, that holds the key and writes down every signature it makes. This module is the
connection. It is off unless configured, and then the writer holds no key at all. With FORTRESS_ENV=production a ledger
that writes does not start without it.

WHAT IT CHANGES

* The writer asks SIGNET for each signature over a Unix socket. No answer, no row: there is no local fallback.
* A signature is Ed25519. A checker needs only SIGNET's registry file and the root public key it pinned, neither of
  which can sign anything.
* Every signature is a line in SIGNET's own log, in a file the writer cannot touch. tools/signed_digests.py lists what
  the ledger says was signed, and `signet match-log` compares the two. A ledger rebuilt and signed again passes
  verify_chain; the first signatures are still in that log.

WHAT IT DOES NOT CHANGE

* A writer that was taken over can still ask for a signature on a false row. It is recorded, not refused.
* SIGNET does not know where the chain ends. It signs any head it is asked to. The log comparison is the check.
* SIGNET serves one machine. Whoever administers that machine controls both programs.

CONFIGURATION

To check signatures (auditor, twin, writer):
  ICEBERG_LEDGER_SIGNET_REGISTRY      path of the signed registry file
  ICEBERG_LEDGER_SIGNET_ROOT_KEY      the root public key, 64 hex, obtained apart from that file
  ICEBERG_LEDGER_SIGNET_MIN_VERSION   refuse a registry older than this version; required with FORTRESS_ENV=production
To sign, in addition (the writer only):
  ICEBERG_LEDGER_SIGNET_SOCKET        SIGNET's socket; setting it turns signing through SIGNET on
  ICEBERG_LEDGER_SIGNET_UID           the account number SIGNET runs as; nothing is sent to any other
Optional, for a registry that serves several ledgers:
  ICEBERG_LEDGER_SIGNET_ROW_PURPOSE   default sentinel-ledger-row
  ICEBERG_LEDGER_SIGNET_HEAD_PURPOSE  default sentinel-ledger-head

Each purpose's label names the ledger, `sentinel-ledger-row/1 <ledger name>` and `sentinel-ledger-head/1 <ledger
name>`, and the label is at the front of everything signed, so one ledger's signature never holds on another.

WHAT A PERSON DID

When the registry lists a purpose with the label `sentinel-ledger-person/1 <ledger name>`, whatever it is called, a row
that records a person's act (canonical_fields.PERSON_RECORD_KINDS) holds only under a key of that purpose, and no other row does. In
SIGNET's config `allowed_uids` then gives that purpose to the accounts the web entrance and the operator's commands run
under, and not to the worker's, so the worker cannot record an approval in a reviewer's name. It counts for the whole
ledger, so list the purpose before the first such row: an earlier one, signed as an ordinary row, no longer holds, and a
reviewer it struck off counts again. The worker does not start on such a ledger until a person has recorded something
under the new purpose (PostgreSQLLedger.require_signed_decisions). A production writer that signs through SIGNET does
not start without the purpose.

The registry is read again whenever the file changes, so a revocation takes effect without a restart.
"""

from __future__ import annotations

import base64
import os
import re
from typing import Any, Dict, Optional, Tuple

from canonical_fields import PERSON_RECORD_KINDS
from deadline import within
from startup_settings import check_profile

ENV_SOCKET = "ICEBERG_LEDGER_SIGNET_SOCKET"
ENV_UID = "ICEBERG_LEDGER_SIGNET_UID"
ENV_REGISTRY = "ICEBERG_LEDGER_SIGNET_REGISTRY"
ENV_ROOT_KEY = "ICEBERG_LEDGER_SIGNET_ROOT_KEY"
ENV_MIN_VERSION = "ICEBERG_LEDGER_SIGNET_MIN_VERSION"
ENV_ROW_PURPOSE = "ICEBERG_LEDGER_SIGNET_ROW_PURPOSE"
ENV_HEAD_PURPOSE = "ICEBERG_LEDGER_SIGNET_HEAD_PURPOSE"

ROW_LABEL = b"sentinel-ledger-row/1 "
HEAD_LABEL = b"sentinel-ledger-head/1 "
PERSON_LABEL = b"sentinel-ledger-person/1 "
FINGERPRINT_PREFIX = "signet:"
#: A registry purpose no key signs for. Its label, signed by the root key, says up to which row a key that was revoked
#: was still its owner's. A checker that does not know it believes nothing that key signed.
CUT_PURPOSE = "sentinel-cut."

#: What a ledger says when it is not set up the one way production accepts.
REQUIRED_IN_PRODUCTION = (
    f"Security Exception: a production profile (FORTRESS_ENV=production) signs its ledger through SIGNET and no other "
    f"way. With a shared key, whoever can check a signature can make one, the writer included. Set {ENV_SOCKET}, "
    f"{ENV_UID}, {ENV_REGISTRY}, {ENV_ROOT_KEY} and {ENV_MIN_VERSION} (the last three are enough to only read), and "
    f"move a shared key this ledger has used to ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS. See DEPLOYMENT.md, Signing "
    f"through SIGNET. Refusing to start.")

#: The signer answers inside the ledger's append lock, so a writer waits at most this long for each signature.
TIMEOUT_S = 5.0


class SignerUnavailable(RuntimeError):
    """SIGNET gave no signature, so nothing was written. `refused`: it answered, and its answer was no, which waiting
    does not change. Otherwise it may answer later."""

    breaker_not_at_fault = True  # the database answered; circuit_breaker.py

    def __init__(self, message: str, refused: bool = False) -> None:
        super().__init__(message)
        self.refused = refused


def cut_label(key_id: str, row_id: int, row_hash: str) -> bytes:
    return f"sentinel-key-held-until/1 {key_id} {row_id} {row_hash}\n".encode("ascii")


def _cuts(registry: Any) -> Dict[str, Tuple[int, str]]:
    """{revoked key id: (row id, that row's hash)}. Only a label that is exactly one cut_label would write, for a key
    that is revoked."""
    found = {}
    for purpose, label in registry.purposes.items():
        key_id = purpose[len(CUT_PURPOSE):]
        entry = registry.entry(key_id) if purpose.startswith(CUT_PURPOSE) else None
        said = re.fullmatch(r"\S+ \S+ ([1-9][0-9]*) ([0-9a-f]{64})\n", label.decode("ascii"))
        if entry is not None and entry.status == "revoked" and said \
                and label == cut_label(key_id, int(said[1]), said[2]):
            found[key_id] = (int(said[1]), said[2])
    return found


def encode_signature(envelope: bytes) -> str:
    """SIGNET's `key id:64 bytes` as text, `<key id>.<base64url without padding>`. A key id may hold a dot, the
    base64url alphabet has none, so the last dot divides them."""
    key_id, _, raw = envelope.partition(b":")
    return f"{key_id.decode('ascii')}.{base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')}"


def decode_signature(text: str) -> Optional[bytes]:
    """The envelope again, or None for anything encode_signature would not have written exactly so."""
    key_id, dot, body = text.rpartition(".")
    if not dot or not key_id or len(body) != 86:
        return None
    try:
        envelope = key_id.encode("ascii") + b":" + base64.b64decode(body + "==", altchars=b"-_", validate=True)
    except ValueError:
        return None
    return envelope if encode_signature(envelope) == text else None


def _ledger_named(label: bytes, prefix: bytes, purpose: str) -> bytes:
    name = label[len(prefix):-1]
    if not label.startswith(prefix) or not name.strip():
        raise RuntimeError(
            f"SIGNET's registry gives purpose {purpose!r} the label {label!r}; this ledger needs "
            f"{prefix.decode()!r} followed by the ledger's name")
    return name


class SignetVerifier:
    """Checks row and head signatures against one registry. Holds nothing that can sign."""

    def __init__(self, registry: Any, row_purpose: str, head_purpose: str) -> None:
        from signet.verify import verifier  # lazy: only a configured ledger needs the package
        for purpose in (row_purpose, head_purpose):
            if purpose not in registry.purposes:
                raise RuntimeError(f"SIGNET's registry does not list the purpose {purpose!r}")
        self.registry = registry
        self.row_purpose, self.head_purpose = row_purpose, head_purpose
        self.row_label = registry.purposes[row_purpose]
        self.head_label = registry.purposes[head_purpose]
        self.ledger = _ledger_named(self.row_label, ROW_LABEL, row_purpose)
        if _ledger_named(self.head_label, HEAD_LABEL, head_purpose) != self.ledger:
            raise RuntimeError("SIGNET's registry names two different ledgers in the row label and the head label")
        self.person_purpose = self._person_purpose()
        self._checks = {p: verifier(registry, p) for p in registry.purposes}
        #: A reader of a chain also has to see that the row named there is in it, with that hash (CutWalk).
        self.held_until = _cuts(registry)

    def _person_purpose(self) -> Optional[str]:
        """None for a ledger that does not sign a person's acts apart. Found by its label, which the root key signed:
        a name taken from the environment let a checker that lacked it call the worker's forgery good."""
        found = [p for p, label in self.registry.purposes.items() if label[:-1] == PERSON_LABEL + self.ledger]
        if len(found) > 1:
            raise RuntimeError(f"SIGNET's registry gives one label to several purposes: {sorted(found)}")
        usual = "sentinel-ledger-person"
        if not found and self.row_purpose == "sentinel-ledger-row" and usual in self.registry.purposes:
            raise RuntimeError(f"SIGNET's registry gives purpose {usual!r} the label {self.registry.purposes[usual]!r}, "
                               f"which does not name the ledger the row label names")
        return found[0] if found else None

    def purpose_of(self, record_kind: Any) -> str:
        """The purpose a row of this kind is signed for."""
        person = self.person_purpose if record_kind in PERSON_RECORD_KINDS else None
        return person or self.row_purpose

    def label_of(self, record_kind: Any) -> bytes:
        return self.registry.purposes[self.purpose_of(record_kind)]

    def key_purpose(self, key_id: Any) -> Optional[str]:
        entry = self.registry.entry(key_id) if isinstance(key_id, str) else None
        return entry.purpose if entry is not None else None

    def row_key(self, text: str, data: bytes, purpose: str) -> Optional[str]:
        """The id of the listed key of this purpose that the row signature holds under, a revoked key included. That
        says the key made it and no more: whether to trust it is `status`."""
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        envelope = decode_signature(text) or b""
        key_id, _, raw = envelope.partition(b":")
        entry = self.registry.entry(key_id.decode("ascii")) if envelope else None
        if entry is None or entry.purpose != purpose:
            return None
        try:
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(entry.public_key)).verify(raw, data)
        except (InvalidSignature, ValueError):
            return None
        return entry.key_id

    def row_key_ids(self) -> Tuple[str, ...]:
        return tuple(e.key_id for e in self.registry.keys.values()
                     if e.purpose in (self.row_purpose, self.person_purpose))

    def status(self, purpose: str, text: str, data: bytes, row_id: Any = None) -> Tuple[Optional[bool], str]:
        """(True, "") when the signature holds; (False, why) when it does not; (None, why) when its key is not one
        the registry trusts for this purpose, so this checker can say nothing about it. `row_id`: the row it is in,
        for a key that was revoked from some row on."""
        envelope = decode_signature(text)
        if envelope is None:
            return False, "the signature is not in SIGNET's form"
        key_id = envelope.partition(b":")[0].decode("ascii")
        entry = self.registry.entry(key_id)
        rows = (self.row_purpose, self.person_purpose)
        if entry is not None and entry.purpose != purpose and entry.purpose in rows and purpose in rows:
            return False, f"SIGNET key {key_id} signs for {entry.purpose}, and a row of this kind needs {purpose}"
        if entry is None or entry.purpose != purpose:
            return None, f"signed by SIGNET key {key_id}, which the registry does not list for {purpose}"
        if entry.status == "revoked":
            until = self.held_until.get(key_id)
            if until is None:
                return None, f"signed by SIGNET key {key_id}, which the registry revoked"
            if type(row_id) is not int or row_id > until[0]:
                return None, f"signed by SIGNET key {key_id}, which the registry revoked after row {until[0]}"
            if self.row_key(text, data, purpose) is None:
                return False, f"the signature does not hold under SIGNET key {key_id}"
            return True, ""
        if self._checks[purpose](data, envelope):
            return True, ""
        return False, f"the signature does not hold under SIGNET key {key_id}"


class CutWalk:
    """Holds a chain to the row each revoked key was cut at. Rows that key signed up to there are believed because
    that row, with that hash, comes after them: a thief with the key and the database could otherwise write the whole
    stretch again. Give `see` every row, oldest first."""

    def __init__(self, signet: Optional[SignetVerifier]) -> None:
        self._due = sorted({cut: key_id for key_id, cut in (signet.held_until if signet else {}).items()}.items())

    def see(self, row: Any) -> Optional[Tuple[Any, str]]:
        """(row id, why), or None."""
        found, row_id = None, row.get("id")
        while self._due and type(row_id) is int and self._due[0][0][0] <= row_id:
            (at, row_hash), key_id = self._due.pop(0)
            if at != row_id or row.get("current_hash") != row_hash:
                found = found or (row_id, f"this is not the chain SIGNET key {key_id} was revoked on: row {at} there "
                                          f"has the hash {row_hash[:16]}..")
        return found

    def end(self) -> Optional[str]:
        """For a reader that knows the chain is whole: it ends before the row a key was cut at."""
        return f"it ends before row {self._due[0][0][0]}, which was on it when SIGNET key {self._due[0][1]} was " \
               f"revoked" if self._due else None


class SignetKey:
    """What a writer holds where it used to hold a key: a way to ask for a signature. Every answer is checked against
    the registry before it is used, so a row no checker would accept is never written."""

    def __init__(self, verifier: SignetVerifier, socket_path: str, uid: int) -> None:
        self.verifier = verifier
        self.socket_path, self.uid = socket_path, uid

    @property
    def fingerprint(self) -> str:
        return FINGERPRINT_PREFIX + self.current_key_id(self.verifier.row_purpose)

    def current_key_id(self, purpose: str) -> str:
        entry = self.verifier.registry.current(purpose)
        if entry is None:
            raise RuntimeError(f"SIGNET's registry has no current key for {purpose!r}")
        return entry.key_id

    def _ask(self, purpose: str, data: bytes) -> str:
        from signet.client import SignetError, SignetRefused, request
        try:
            envelope, _seq = within(TIMEOUT_S, lambda: request(
                self.socket_path, purpose, data, timeout=TIMEOUT_S, expected_uid=self.uid))
        except TimeoutError as exc:
            raise SignerUnavailable(f"no signature, so nothing was written: {exc}") from exc
        except SignetError as exc:
            raise SignerUnavailable(
                f"no signature, so nothing was written: {exc}",
                refused=isinstance(exc, SignetRefused) and exc.code != "busy") from exc
        text = encode_signature(envelope)
        held, why = self.verifier.status(purpose, text, data)
        if held is not True:
            raise SignerUnavailable(
                f"SIGNET answered, but its signature does not check out here ({why}). Is "
                f"{os.environ.get(ENV_REGISTRY)} the registry it serves under?", refused=True)
        return text

    def sign_row(self, data: bytes, record_kind: Any = None) -> str:
        return self._ask(self.verifier.purpose_of(record_kind), data)

    def sign_head(self, data: bytes) -> str:
        return self._ask(self.verifier.head_purpose, data)


def signer_answers(socket_path: str) -> bool:
    """Does SIGNET answer a request, and not with "busy"? A frozen or crowded signer still accepts the connection. For
    a caller that was just told no and is waiting: it asks for a purpose no registry lists, which SIGNET logs as one
    refused request, so this is not for routine health checks."""
    from signet.client import SignetError, SignetRefused, request
    uid = os.environ.get(ENV_UID, "")
    try:
        within(TIMEOUT_S, lambda: request(socket_path, "are-you-there", b"?", timeout=TIMEOUT_S,
                                          expected_uid=int(uid) if uid.isdigit() else None))
    except SignetRefused as exc:
        return exc.code != "busy"
    except (SignetError, TimeoutError):
        return False
    return True


_cache: Dict[Tuple[Any, ...], SignetVerifier] = {}
#: The newest registry version this process has read, by file and root key.
_newest: Dict[Tuple[str, str], int] = {}


def verifier_from_env() -> Optional[SignetVerifier]:
    """The configured verifier, or None. A half-made or broken configuration raises: it is not the same as none."""
    path, root = os.environ.get(ENV_REGISTRY), os.environ.get(ENV_ROOT_KEY)
    if not path and not root:
        return None
    if not path or not root:
        raise RuntimeError(f"{ENV_REGISTRY} and {ENV_ROOT_KEY} go together: a registry is checked with a root key "
                           f"that did not come from it")
    check_profile()
    try:
        from signet.registry import load_registry
    except ImportError as exc:
        raise RuntimeError("SIGNET is configured for this ledger, but the signet package is not installed "
                           "(pip install -r requirements.txt)") from exc
    try:
        stated = os.environ.get(ENV_MIN_VERSION)
        oldest = int(stated or 1)
        if os.environ.get("FORTRESS_ENV") == "production" and (not stated or oldest < 1):
            raise ValueError(f"{ENV_MIN_VERSION} is {stated!r}, and with FORTRESS_ENV=production it must name the "
                             f"newest version published: without it an older registry, from before a key was revoked, "
                             f"can be put back")
        found = os.stat(path)
        key = (path, found.st_mtime_ns, found.st_size, found.st_ino, root, oldest,
               os.environ.get(ENV_ROW_PURPOSE), os.environ.get(ENV_HEAD_PURPOSE))
        if key not in _cache:
            with open(path, "rb") as handle:
                registry = load_registry(handle.read(), root, min_version=oldest)
            made = SignetVerifier(registry, os.environ.get(ENV_ROW_PURPOSE) or "sentinel-ledger-row",
                                  os.environ.get(ENV_HEAD_PURPOSE) or "sentinel-ledger-head")
            if registry.version < _newest.get((path, root), 0):
                raise ValueError(f"it is version {registry.version}, and this process has already read version "
                                 f"{_newest[path, root]}: an older registry was put back")
            _newest[path, root] = registry.version
            _cache.clear()
            _cache[key] = made
        return _cache[key]
    except KeyError:  # another thread cleared it in between
        return verifier_from_env()
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"{ENV_REGISTRY}={path!r} cannot be used: {exc}") from exc


def _own_account() -> int:
    return os.geteuid()


def signer_from_env() -> Optional[SignetKey]:
    """The configured signer, or None when this process does not sign through SIGNET."""
    path = os.environ.get(ENV_SOCKET)
    if not path:
        return None
    verifier = verifier_from_env()
    if verifier is None:
        raise RuntimeError(f"{ENV_SOCKET} is set without {ENV_REGISTRY} and {ENV_ROOT_KEY}: a writer checks every "
                           f"signature it is given")
    uid = os.environ.get(ENV_UID, "")
    if not (uid.isascii() and uid.isdigit()):
        raise RuntimeError(f"{ENV_SOCKET} is set, so {ENV_UID} must be the account number SIGNET runs as: without it "
                           f"any program that takes the socket's place would be asked to sign")
    if os.environ.get("FORTRESS_ENV") == "production" and int(uid) == _own_account():
        raise RuntimeError(f"SIGNET and this process are one account ({uid}), and with FORTRESS_ENV=production they must "
                           f"be two: this process can open SIGNET's keys, and sign without it. See DEPLOYMENT.md")
    if os.environ.get("FORTRESS_ENV") == "production" and verifier.person_purpose is None:
        raise RuntimeError("SIGNET's registry lists no purpose for what a person did (sentinel-ledger-person), and with "
                           "FORTRESS_ENV=production it must: without it the worker can sign an approval in anybody's "
                           "name. See DEPLOYMENT.md")
    return SignetKey(verifier, path, int(uid))

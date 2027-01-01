"""A real ZTS tower and a real Enforcer, with test-only stand-ins for the three things a deployment brings: who signs
grants (an HMAC under a test key), where a grant's status is looked up, and where the letter goes (a list)."""
import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone

from cns.governance import IdentityContext, TrustLevel
from enforcer import (
    ActionEnvelope, AuthorizationStatus, AuthorizationStatusValue, Enforcer, GrantClaims, ProofVerificationError,
    SQLiteReplayStore,
)
from zts import DeterministicIntegrityTower, KineticGovernor
from zts.ledger import ValLedger
from zts.ledger_store import FileLedgerStore
from zts.release import EnforcerReleaseGate

KEY = b"test-only-grant-key-not-production"
POLICY = "letters-v1"
SENDER = IdentityContext(tenant_id="lender-1", subject_id="letters-service", roles=("sender",),
                         trust_level=TrustLevel.VERIFIED, authentication_method="mtls", verified=True, signature="sig")
_CLAIMS = ("subject_id", "action", "target_type", "target_id", "evidence_sha256", "request_id", "parameters_sha256",
           "policy_version", "schema_version")


def now():
    return datetime.now(timezone.utc)


def mint(candidate, key=KEY, **changed):
    """What the approver's own system does: sign a one-minute grant for this candidate."""
    envelope = ActionEnvelope.from_canonical_bytes(candidate.envelope_bytes)
    claims = {name: getattr(envelope, name) for name in _CLAIMS}
    claims.update(issuer_id="tests/approver", nonce=secrets.token_hex(8), issued_at=now().isoformat(),
                  expires_at=(now() + timedelta(seconds=60)).isoformat(), **changed)
    body = json.dumps(claims, sort_keys=True).encode()
    return body + b"." + hmac.new(key, body, hashlib.sha256).hexdigest().encode()


class Verifier:
    verifier_id = "tests/hmac"

    def verify_and_decode(self, proof):
        body, _, mac = proof.rpartition(b".")
        if not body or not hmac.compare_digest(mac, hmac.new(KEY, body, hashlib.sha256).hexdigest().encode()):
            raise ProofVerificationError("bad mac")
        raw = json.loads(body)
        for name in ("issued_at", "expires_at"):
            raw[name] = datetime.fromisoformat(raw[name])
        return GrantClaims(**raw)


class Status:
    revalidator_id = "tests/status"

    def revalidate(self, envelope, claims):
        checked = now()
        return AuthorizationStatus(status=AuthorizationStatusValue.CURRENT, envelope_sha256=envelope.envelope_sha256,
                                   policy_version=envelope.policy_version, checked_at=checked,
                                   valid_until=checked + timedelta(seconds=20))


def build_tower(tmp_path, mailed, **options):
    store = SQLiteReplayStore(tmp_path / "replay.db")
    options = {"require_enforcer": True, "release_sink": lambda text, signature: mailed.append(text),
               "release_gate": EnforcerReleaseGate(
                   Enforcer(verifier=Verifier(), revalidator=Status(), replay_store=store, clock=now),
                   policy_version=POLICY), **options}
    return DeterministicIntegrityTower(
        "default", governor=KineticGovernor(ceiling_seconds=0.001), hmac_key=b"k" * 32, persist_ledger_key=False,
        ledger=ValLedger(key=b"l" * 32, store=FileLedgerStore(tmp_path / "zts.jsonl")), **options)

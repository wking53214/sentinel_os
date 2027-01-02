"""
test_signet_connection -- the ledger signs through SIGNET and holds no key.

With the shared key the writer could do alone what the signature exists to prevent: change
history, sign it again, seal the anchor again, and verify_chain said OK. Here the key is in
another program, and every signature it makes is in that program's own log. The tests run a real
SIGNET (`python -m signet serve`) as its own process, and a real Postgres whose user may create
databases.

SIGNET runs under the test's own account here, so these tests show the connection, not the
separation of accounts. SIGNET's CI shows that.
"""

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

import psycopg2
import pytest

import sentinel_worker
import twin_custody as tc
from cns.gate import subject_digest
from Tests.conftest import PG_CONFIG, before_the_link_check
from Tests.test_anchor_guard import _KEY, _drop_last, _row, world  # noqa: F401  (fixture)
from Tests.test_governed_action_custody import CASES, CASSETTE
from Tests.test_signed_evidence import _grant
from Tests.test_signed_decisions import _CONFIG, SERVICE, _decide, _insert, _rows, harness, verify_receipts  # noqa: F401
from governance import authorized_by_attestation as att
from governance import signet_attestation as sa
from governance.counted_rows import COUNTED, NOT_OURS, RowJudge
from governance_harness import GovernanceHarness
from governance.ledger_postgres import LedgerAnchorError, PostgreSQLLedger
from signet.keys import generate
from signet.log import entries, verify_file

_TOOL = os.path.join(os.path.dirname(verify_receipts.__file__), "signed_digests.py")
_spec = importlib.util.spec_from_file_location("signed_digests", _TOOL)
signed_digests = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(signed_digests)

ROW, HEAD = "sentinel-ledger-row", "sentinel-ledger-head"
NOW = datetime.now(timezone.utc).isoformat()
H = "ab" * 32


class Signet:
    """A real signer: its keys, its config, its log and its process."""

    def __init__(self, root, ledger="test-ledger", head_ledger=None, uid=None):
        self.root, self.ledger = root, ledger
        root.mkdir()
        self.keys = root / "keys"
        self.keys.mkdir(mode=0o700)
        self.public = {k: generate(self.keys, k) for k in ("root.1", "log-1", "row-1", "head-1")}
        self.socket, self.log = root / "s.sock", root / "signatures.log"
        self.uid = os.getuid() if uid is None else uid
        self.version = 0
        self.proc = None
        self.configure(head_ledger=head_ledger)
        self.registry = self.publish()

    def configure(self, row_key="row-1", head_ledger=None, allowed=None):
        self.config = self.root / "config.json"
        uids = [self.uid if allowed is None else allowed]
        self.config.write_text(json.dumps({
            "schema": "signet-config/1", "socket": str(self.socket), "keys_dir": str(self.keys),
            "log": str(self.log), "registry_key_id": "root.1", "log_key_id": "log-1", "purposes": {
                ROW: {"key_id": row_key, "label": f"{ROW}/1 {self.ledger}\n", "allowed_uids": uids},
                HEAD: {"key_id": "head-1", "label": f"{HEAD}/1 {head_ledger or self.ledger}\n",
                       "allowed_uids": uids}}}))

    def publish(self, *extra):
        self.version += 1
        out = self.root / f"registry-{self.version}.json"
        subprocess.run([sys.executable, "-m", "signet", "registry", "--config", str(self.config), "--out",
                        str(out), *extra], check=True, capture_output=True, timeout=60)
        return out

    def start(self):
        self.proc = subprocess.Popen([sys.executable, "-m", "signet", "serve", "--config", str(self.config)],
                                     stderr=subprocess.PIPE, text=True)
        assert "signet: serving" in self.proc.stderr.readline()
        return self

    def stop(self):
        if self.proc is not None:
            self.proc.terminate()
            self.proc.communicate(timeout=10)
            self.proc = None

    def signed(self, purpose=ROW):
        verify_file(self.log)
        return [e["data_sha256"] for e in entries(self.log)
                if e["outcome"] == "signed" and e["purpose"] == purpose]


def _use(monkeypatch, signet, sign=True):
    monkeypatch.setenv(sa.ENV_REGISTRY, str(signet.registry))
    monkeypatch.setenv(sa.ENV_ROOT_KEY, signet.public["root.1"])
    if sign:
        monkeypatch.delenv(att.ENV_KEY, raising=False)
        monkeypatch.setenv(sa.ENV_SOCKET, str(signet.socket))
        monkeypatch.setenv(sa.ENV_UID, str(signet.uid))


@pytest.fixture
def signet(tmp_path, world, monkeypatch):  # noqa: F811
    """A running SIGNET, and a ledger environment that signs through it."""
    box = Signet(tmp_path / "signet").start()
    _use(monkeypatch, box)
    yield box
    box.stop()


def _listed(run, signet):  # noqa: F811
    label = f"{ROW}/1 {signet.ledger}\n".encode()
    return [digest for digest, _ in signed_digests.digests(_rows(run), label)]


def _as_runtime(dbname, **more):
    """A ledger opened with the restricted login alone, as a deployed process opens it."""
    return PostgreSQLLedger(host=PG_CONFIG["host"], port=PG_CONFIG["port"], dbname=dbname,
                            user="ledger_reader", password="", **more)


def _keys():
    return att.attestation_keyset()


# -- signing -------------------------------------------------------------------------------------

def test_every_writer_signs_its_rows_through_signet_and_every_checker_accepts(world, harness, signet):  # noqa: F811
    open_ledger, run, anchor = world
    started = harness()
    ledger = started.ledger
    _decide(started, "S-1")
    decision = _rows(run)[-1]
    ledger.bind_cassette_version("d:n:1", H, H)
    ledger.record_regulatory_cassette_event("regulatory_cassette_inserted", "r:l:1", H, H, "observer", "Reg B", "ann")
    ledger.record_regulatory_disclosure("r:l:1", "Reg B", "c", "flag", "S-1", {"a": 1})
    shadow = ledger.record_recommendation_shadow_run("k", "s", "d:n:1", {"a": 1}, {"b": 2}, "ann")
    ledger.record_recommendation_shadow_score(shadow["current_hash"], {"a": 1}, {"error": 0}, "ann")
    ledger.record_human_selection(decision["current_hash"], "concur", "ann", "looks right")
    ledger.record_outcome_harm_event("d:n:1", decision["current_hash"], "reversed", "S-1", {"a": 1}, NOW, "ann")
    ledger.record_contract_ingest("c:1", "acme", "I-1", "records", NOW)
    ledger.record_floor_policy("lens", "report", "ann")
    ledger.record_reviewer_revocation("r:l:1", "bob", "ann")
    ledger.supersede_decision(decision["id"], "ann", "appeal", {"approved": True})

    rows = _rows(run)
    named = [r for r in rows if r["authorized_by"]]
    assert {r["record_kind"] for r in named} >= {
        "governance_decision", "cassette_binding", "regulatory_cassette_inserted", "regulatory_disclosure",
        "recommendation_shadow_run", "recommendation_shadow_score", "human_selection", "outcome_harm_event",
        "contract_ingest", "reviewer_revocation", "decision_supersession"}
    assert all(r["authorized_by_sig"].startswith("abv4.row-1.") for r in named)
    assert all(tc.verify_row_attestation(r, _keys())[0] == att.STATUS_OK for r in named)
    result = ledger.verify_chain()
    assert result["ok"], result
    assert tc.verify_rows(rows, _keys()) is None
    assert signet.signed() == _listed(run, signet) and len(signet.signed()) == len(named)
    assert json.loads(anchor.read_text())["v"] == tc.HEAD_ANCHOR_VERSION_SIGNET


def test_actions_handed_over_by_an_action_gate_are_signed_through_signet_too(world, signet):  # noqa: F811
    """The observe-perceive custody path (cassettes/governed_action_cassette.py) through the worker's own adapter."""
    open_ledger, run, _ = world
    started = GovernanceHarness({**_CONFIG, "postgres_db": open_ledger.dbname}, CASSETTE,
                                service_identity="sentinel_worker:governed_action")
    try:
        started.regulatory_deck = sentinel_worker._regulatory_deck_from_env(
            started.ledger, CASSETTE.DEFAULT_REGULATORY_LENS, "governed_action")
        adapter = sentinel_worker.GovernanceHarnessJobAdapter(started, require_events=True)
        for case in CASES.values():
            assert adapter.process_call(case)["error"] is None
        decisions = [r for r in _rows(run) if r["record_kind"] == "governance_decision"]
        assert len(decisions) == len(CASES)
        assert all(r["authorized_by_sig"].startswith("abv4.") for r in decisions)
        assert started.ledger.verify_chain()["ok"]
        assert signet.signed() == _listed(run, signet)
    finally:
        started.shutdown()


def test_a_restart_signs_nothing_again(world, signet):  # noqa: F811
    open_ledger, _, _ = world
    _row(open_ledger())
    before = len(signet.signed()), len(signet.signed(HEAD))
    open_ledger()
    assert (len(signet.signed()), len(signet.signed(HEAD))) == before


@pytest.mark.parametrize("column, value", [("reason", "changed"), ("authorized_by", "somebody else")])
def test_a_changed_row_fails_even_with_the_chain_recomputed(world, harness, signet, column, value):  # noqa: F811
    _, run, _ = world
    started = harness()
    _decide(started, "S-1")
    row = {**_rows(run)[-1], column: value}
    row["current_hash"] = tc.recompute_current_hash(row)
    ok, why = tc.deep_verify_row(row, _keys())
    assert not ok and "does not hold" in why


# -- the attack the shared key could not show ----------------------------------------------------

def _rewrite_and_sign_again(run, key):
    """As the database's owner and the writer together: change one decision, recompute every later
    hash, and have every later row signed again."""
    run("ALTER TABLE ledger_entries DISABLE TRIGGER USER")
    prev, changed = None, False
    for row in _rows(run):
        if row["record_kind"] == "governance_decision" and not changed:
            row["reason"], changed = "rewritten", True
        if prev is not None:
            row["previous_hash"] = prev
        if changed and row["authorized_by"]:
            row["authorized_by_sig"] = att.sign_authorized_by(
                row["authorized_by"], row["previous_hash"], row["record_kind"], key, tc.content_prehash_of(row))
        prev = row["current_hash"] = tc.recompute_current_hash(row)
        run("UPDATE ledger_entries SET reason=%s, previous_hash=%s, current_hash=%s, authorized_by_sig=%s "
            "WHERE id=%s", row["reason"], row["previous_hash"], row["current_hash"], row["authorized_by_sig"],
            row["id"])
    run("ALTER TABLE ledger_entries ENABLE TRIGGER USER")


def test_history_rewritten_by_the_owner_and_the_writer_together_is_in_signets_log(world, harness, signet):  # noqa: F811
    _, run, anchor = world
    started = harness()
    for n in range(3):
        _decide(started, f"S-{n}")
    honest = _listed(run, signet)
    assert signet.signed() == honest

    key = att.attestation_key()
    _rewrite_and_sign_again(run, key)
    rows = _rows(run)
    tc.write_head_anchor(str(anchor), rows[-1]["current_hash"], len(rows), key)

    assert started.ledger.verify_chain()["ok"]  # everything on the primary still passes
    assert tc.verify_rows(rows, _keys()) is None
    rewritten = _listed(run, signet)
    left_over = [digest for digest in signet.signed() if digest not in rewritten]
    assert len(left_over) == 3 and set(left_over) <= set(honest)


def test_decisions_cut_off_the_end_are_in_signets_log(world, harness, signet):  # noqa: F811
    _, run, anchor = world
    started = harness()
    for n in range(3):
        _decide(started, f"S-{n}")
    _drop_last(run, 1)
    rows = _rows(run)
    tc.write_head_anchor(str(anchor), rows[-1]["current_hash"], len(rows), att.attestation_key())
    assert started.ledger.verify_chain()["ok"]
    assert len(set(signet.signed()) - set(_listed(run, signet))) == 1


# -- no signature, no row ------------------------------------------------------------------------

def test_with_signet_down_nothing_is_written_and_nothing_signs_instead(world, harness, signet):  # noqa: F811
    _, run, _ = world
    started = harness()
    _decide(started, "S-1")
    before = _rows(run)
    signet.stop()
    with pytest.raises(sa.SignerUnavailable) as caught:
        _decide(started, "S-2")
    assert not caught.value.refused
    assert _rows(run) == before
    signet.start()
    _decide(started, "S-2")
    assert started.ledger.verify_chain()["ok"]


def test_a_caller_signet_does_not_serve_is_refused_for_good(world, signet):  # noqa: F811
    signet.stop()
    signet.configure(allowed=signet.uid + 1)
    signet.start()
    with pytest.raises(sa.SignerUnavailable) as caught:
        att.attestation_key().sign_row(f"{ROW}/1 {signet.ledger}\n{{}}".encode())
    assert caught.value.refused


def test_a_program_in_signets_place_is_sent_nothing(signet, monkeypatch):
    monkeypatch.setenv(sa.ENV_UID, str(signet.uid + 1))
    with pytest.raises(sa.SignerUnavailable, match="nothing was sent"):
        att.attestation_key().sign_row(b"x")


def test_a_signature_the_registry_would_not_accept_is_never_used(world, signet):  # noqa: F811
    generate(signet.keys, "row-2")
    signet.stop()
    signet.configure(row_key="row-2")  # the signer moved on; the ledger still holds the old registry
    signet.start()
    with pytest.raises(sa.SignerUnavailable, match="does not list"):
        att.attestation_key().sign_row(f"{ROW}/1 {signet.ledger}\n{{}}".encode())


# -- the worker ----------------------------------------------------------------------------------

class _Queue:
    prefix = "q"

    def __init__(self, jobs):
        self.jobs, self.given_back, self.acked = list(jobs), [], []

    def claim(self, *args, **kwargs):
        return self.jobs.pop(0) if self.jobs else None

    def fail(self, job, *args, **kwargs):
        self.given_back.append(job.id)
        return sentinel_worker.Outcome.OK, 0

    def ack(self, job):
        self.acked.append(job.id)
        self.worker.stop()
        return sentinel_worker.Outcome.OK


class _Job:
    payload, attempt = {}, 1

    def __init__(self, name):
        self.id = name


def _worker(answers, jobs=("a", "b")):
    class Harness:
        def process_call(self, payload):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    queue = _Queue(_Job(n) for n in jobs)
    worker = sentinel_worker.SentinelWorker(Harness(), queue, claim_wait_s=0)
    worker.start_reaper = lambda: None
    queue.worker = worker
    return worker, queue


def test_a_worker_takes_no_job_until_the_signer_answers_again(monkeypatch):
    """One job pays one attempt for an outage, however long it lasts."""
    monkeypatch.setattr(sentinel_worker, "SIGNER_RETRY_S", 0)
    seen = []

    def answers(_path):
        seen.append(list(queue.given_back))
        return len(seen) == 4
    monkeypatch.setattr(sentinel_worker, "signer_answers", answers)
    worker, queue = _worker([sa.SignerUnavailable("down"), {"error": None}])
    worker.run_forever()
    assert queue.given_back == ["a"] and queue.acked == ["b"]
    assert seen == [["a"]] * 4


def test_a_worker_the_signer_refuses_stops(monkeypatch):
    worker, queue = _worker([sa.SignerUnavailable("no", refused=True)])
    with pytest.raises(sa.SignerUnavailable):
        worker.run_forever()
    assert queue.given_back == ["a"] and [j.id for j in queue.jobs] == ["b"]


def test_the_job_adapter_lets_the_signers_silence_through():
    class Ledger:
        def episode_decision_exists(self, _):
            return False

    class Harness:
        ledger = Ledger()
        from cassettes.mortgage_cassette import MortgageCassette
        cassette = MortgageCassette()

        def process(self, *args, **kwargs):
            raise sa.SignerUnavailable("down")

    with pytest.raises(sa.SignerUnavailable):
        sentinel_worker.GovernanceHarnessJobAdapter(Harness()).process_call({
            "episode_id": "S-1", "requested": {"amount": 300000.0}, "actual": {"amount": 300000.0},
            "outcome_reasons": []})


def test_the_probe_tells_a_listening_signer_from_a_dead_one(signet):
    assert sa.signer_answers(str(signet.socket))
    signet.stop()
    assert not sa.signer_answers(str(signet.socket))


# -- checking without being able to sign ---------------------------------------------------------

def test_an_auditor_with_only_the_registry_can_check_and_cannot_sign(world, harness, signet, monkeypatch):  # noqa: F811
    open_ledger, run, _ = world
    _decide(harness(), "S-1")
    monkeypatch.delenv(sa.ENV_SOCKET)
    monkeypatch.delenv(sa.ENV_UID)
    assert att.attestation_key() is None
    reader = _as_runtime(open_ledger.dbname, read_only=True, append_policy_marker=False)
    try:
        assert reader.verify_chain()["ok"]
    finally:
        reader.close()
    with pytest.raises(RuntimeError, match="refuses to start"):
        open_ledger()


def test_without_the_registry_a_signet_signature_is_an_unknown_key(world, harness, signet, monkeypatch):  # noqa: F811
    _, run, _ = world
    _decide(harness(), "S-1")
    row = _rows(run)[-1]
    status, why = tc.verify_row_attestation(row, _KEY.encode())
    assert status == att.STATUS_UNKNOWN_KEY and "registry" in why


def test_a_revoked_key_stops_counting_without_a_restart(world, harness, signet, monkeypatch):  # noqa: F811
    _, run, _ = world
    started = harness()
    _decide(started, "S-1")
    assert started.ledger.verify_chain()["ok"]
    generate(signet.keys, "row-2")
    signet.configure(row_key="row-2")
    newer = signet.publish("--previous", str(signet.registry), "--root-key", signet.public["root.1"],
                           "--revoke", "row-1")
    os.replace(newer, signet.registry)
    result = started.ledger.verify_chain(mode="audit")
    assert not result["ok"] and any("revoked" in v for v in result["violations"])


def test_a_rotated_key_keeps_its_history_and_marks_the_change(world, harness, signet):  # noqa: F811
    open_ledger, run, _ = world
    _decide(harness(), "S-1")
    generate(signet.keys, "row-2")
    signet.stop()
    signet.configure(row_key="row-2")
    os.replace(signet.publish("--previous", str(signet.registry), "--root-key", signet.public["root.1"]),
               signet.registry)
    signet.start()
    started = harness()
    _decide(started, "S-2")
    assert _rows(run)[-1]["authorized_by_sig"].startswith("abv4.row-2.")
    assert started.ledger.verify_chain()["ok"]
    marked = [r["data"]["key_fingerprint"] for r in _rows(run) if r["record_kind"] == "attestation_policy"]
    assert marked == ["signet:row-1", "signet:row-2"]


def test_a_signature_from_one_ledger_does_not_hold_on_another(tmp_path, signet):
    data = f"{ROW}/1 {signet.ledger}\n{{}}".encode()
    text = att.attestation_key().sign_row(data)
    mine = att.attestation_key().verifier
    assert mine.status(ROW, text, data)[0] is True
    assert mine.status(ROW, text, data.replace(b"test-ledger", b"other-ledger"))[0] is False
    assert mine.status(HEAD, text, data)[0] is None  # nor does a row's key count for an anchor


@pytest.mark.parametrize("change", [
    lambda s: s[:-1] + ("A" if s[-1] != "A" else "B"), lambda s: s + "=", lambda s: s.replace(".", ":"),
    lambda s: s[:-4], lambda s: "", lambda s: s + "\n", lambda s: "é" + s])
def test_a_signature_has_one_spelling(signet, change):
    data = f"{ROW}/1 {signet.ledger}\n{{}}".encode()
    key = att.attestation_key()
    assert key.verifier.status(ROW, change(key.sign_row(data)), data)[0] is not True


def test_the_unused_bits_of_a_signatures_last_letter_must_be_zero(signet):
    """86 letters hold 516 bits and a signature is 512: without this, 16 spellings would all hold."""
    data = f"{ROW}/1 {signet.ledger}\n{{}}".encode()
    key = att.attestation_key()
    text = key.sign_row(data)
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    other = text[:-1] + alphabet[alphabet.index(text[-1]) + 1]
    assert key.verifier.status(ROW, text, data)[0] is True
    assert key.verifier.status(ROW, other, data)[0] is False


def test_a_row_is_never_signed_over_the_name_alone(signet):
    with pytest.raises(ValueError, match="over its content"):
        att.sign_authorized_by("ann", "genesis", "human_selection", att.attestation_key())
    assert signet.signed() == []


# -- switching a ledger that was signed with the shared key --------------------------------------

@pytest.fixture
def switched(tmp_path, world, harness, monkeypatch):  # noqa: F811
    """Two decisions: one under the shared key, then one through SIGNET. The old key is still listed."""
    _decide(harness(), "OLD")
    box = Signet(tmp_path / "signet").start()
    _use(monkeypatch, box)
    monkeypatch.setenv(att.ENV_KEYS_PREVIOUS, _KEY)
    started = harness()
    _decide(started, "NEW")
    yield started, box
    box.stop()


def test_old_rows_still_verify_after_the_switch(world, switched):  # noqa: F811
    _, run, anchor = world
    started, _ = switched
    forms = [r["authorized_by_sig"][:5] for r in _rows(run) if r["record_kind"] == "governance_decision"]
    assert forms == ["abv3.", "abv4."]
    assert started.ledger.verify_chain()["ok"]
    assert tc.verify_rows(_rows(run), _keys()) is None
    assert json.loads(anchor.read_text())["v"] == tc.HEAD_ANCHOR_VERSION_SIGNET


def _add_with_the_old_key(run, kind, data):
    row = {**dict.fromkeys(tc.SHIPPED_COLUMNS), "record_kind": kind, "action_type": kind, "node": "n",
           "reason": "forged", "cassette_version": "c:1", "data": data, "authorized_by": "compliance",
           "previous_hash": _rows(run)[-1]["current_hash"]}
    row["authorized_by_sig"] = att.sign_authorized_by(
        "compliance", row["previous_hash"], kind, _KEY.encode(), tc.content_prehash_of(row))
    row["current_hash"] = tc.recompute_current_hash(row)
    _insert(run, row)


def test_the_old_key_signs_nothing_that_counts_after_the_switch(world, switched):  # noqa: F811
    """Whoever still has the shared key adds a deletion record with it, correctly signed."""
    _, run, _ = world
    started, _ = switched
    _grant(started.ledger)
    _add_with_the_old_key(run, "contract_deletion", {
        "counterparty": "acme-bank", "ingest_id": "I-1", "deleted_at": NOW, "scope": "active",
        "method": "hard delete", "stamp": "attested"})
    assert tc.verify_row_attestation(_rows(run)[-1], _keys())[0] == att.STATUS_OK  # the signature is right
    counted = started.ledger.get_contract_rows("acme-bank")
    assert [r["record_kind"] for r in counted] == ["contract_approval"]
    result = started.ledger.verify_chain(mode="audit")
    assert any("UNATTESTED" in v and "shared key" in v for v in result["violations"])
    failing = tc.verify_rows(_rows(run), _keys())
    assert failing[1] == tc.VIOLATION_UNATTESTED and "shared key" in failing[2]


def test_an_anchor_sealed_with_the_old_key_is_refused_after_the_switch(world, switched):  # noqa: F811
    open_ledger, run, anchor = world
    started, _ = switched
    rows = _rows(run)
    tc.write_head_anchor(str(anchor), rows[-1]["current_hash"], len(rows), _KEY.encode())
    result = started.ledger.verify_chain(mode="audit")
    assert any("sealed with the shared key" in v for v in result["violations"])
    found = tc.check_head_anchor(rows, tc.read_head_anchor(str(anchor)), _keys(), tc.signet_switch_row(rows, _keys()))
    assert found[1] == tc.VIOLATION_TRUNCATED
    assert verify_receipts.verify(rows, tc.read_head_anchor(str(anchor)), _keys())[0] == tc.VIOLATION_TRUNCATED
    with pytest.raises(LedgerAnchorError, match="shared key"):
        open_ledger()


def test_a_forged_signet_signature_does_not_start_the_switch(world, harness, tmp_path, monkeypatch):  # noqa: F811
    """Somebody with the insert login alone must not be able to turn honest rows into violations."""
    _, run, _ = world
    started = harness()
    _decide(started, "OLD")
    box = Signet(tmp_path / "signet")
    _use(monkeypatch, box, sign=False)
    last = _rows(run)[-1]
    for name in (None, "x"):
        row = {**last, "authorized_by": name, "authorized_by_sig": "abv4.row-1." + "A" * 86}
        assert tc.signet_switch_row([row], _keys()) is None


# -- configuration -------------------------------------------------------------------------------

def test_a_writer_that_still_holds_the_shared_key_does_not_start(world, signet, monkeypatch):  # noqa: F811
    open_ledger, _, _ = world
    monkeypatch.setenv(att.ENV_KEY, _KEY)
    with pytest.raises(RuntimeError, match="still set"):
        open_ledger()


@pytest.mark.parametrize("unset, said", [
    (sa.ENV_UID, "account number"), (sa.ENV_ROOT_KEY, "go together"), (sa.ENV_REGISTRY, "go together")])
def test_a_half_made_configuration_does_not_start(world, signet, monkeypatch, unset, said):  # noqa: F811
    open_ledger, _, _ = world
    monkeypatch.delenv(unset)
    with pytest.raises(RuntimeError, match=said):
        open_ledger()


def test_a_registry_under_another_root_or_too_old_is_refused(signet, monkeypatch):
    monkeypatch.setenv(sa.ENV_MIN_VERSION, "2")
    with pytest.raises(RuntimeError, match="cannot be used"):
        att.attestation_keyset()
    monkeypatch.delenv(sa.ENV_MIN_VERSION)
    monkeypatch.setenv(sa.ENV_ROOT_KEY, signet.public["log-1"])
    with pytest.raises(RuntimeError, match="cannot be used"):
        att.attestation_keyset()


def test_labels_must_name_one_ledger(tmp_path, monkeypatch):
    box = Signet(tmp_path / "two", head_ledger="another")
    _use(monkeypatch, box, sign=False)
    with pytest.raises(RuntimeError, match="two different ledgers"):
        att.attestation_keyset()


def test_a_table_too_narrow_for_the_signature_stops_the_start(world, signet):  # noqa: F811
    """A ledger provisioned before this change: the writer may not alter the table, so it says what to run."""
    open_ledger, run, _ = world
    open_ledger()
    run("ALTER TABLE ledger_entries ALTER COLUMN authorized_by_sig TYPE VARCHAR(96) USING NULL")
    with pytest.raises(RuntimeError, match="authorized_by_sig still has an older type"):
        _as_runtime(open_ledger.dbname)
    open_ledger()  # with the owner's login, as scripts/bootstrap_ledger.py has: it widens the column
    _as_runtime(open_ledger.dbname).close()


# -- the offline tools ---------------------------------------------------------------------------

def test_the_offline_tools_need_only_the_registry(world, harness, signet, tmp_path, monkeypatch, capsys):  # noqa: F811
    _, run, anchor = world
    _decide(harness(), "S-1")
    rows = _rows(run)
    export = tmp_path / "export.json"
    export.write_text(json.dumps({"format": verify_receipts.EXPORT_FORMAT, "rows": rows}, default=str))
    for name in (sa.ENV_SOCKET, sa.ENV_UID, sa.ENV_REGISTRY, sa.ENV_ROOT_KEY):
        monkeypatch.delenv(name)
    # the tools set these from their flags; registered here so they are taken back out afterwards
    monkeypatch.setenv(sa.ENV_REGISTRY, "")
    monkeypatch.setenv(sa.ENV_ROOT_KEY, "")
    trust = ["--signet-registry", str(signet.registry), "--signet-root-key", signet.public["root.1"]]
    assert signed_digests.main(["--export", str(export)]) == 2
    assert verify_receipts.main(["--export", str(export), "--anchor", str(anchor)]) == 2
    capsys.readouterr()
    assert verify_receipts.main(["--export", str(export), "--anchor", str(anchor), *trust]) == 0
    assert capsys.readouterr().out.startswith("VERIFIED")
    assert signed_digests.main(["--export", str(export), *trust]) == 0
    lines = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert [digest for digest, _ in lines] == signet.signed()
    assert [int(i) for _, i in lines] == [r["id"] for r in rows if r["authorized_by"]]


def test_what_is_signed_is_the_label_and_the_row_and_nothing_of_the_applicant(signet):
    label = f"{ROW}/1 {signet.ledger}\n".encode()
    data = att.signet_row_payload(label, SERVICE, "p" * 64, "governance_decision", "c" * 64)
    assert data == label + (b'{"authorized_by":"sentinel_worker:mortgage","content_prehash":"' + b"c" * 64
                            + b'","previous_hash":"' + b"p" * 64 + b'","record_kind":"governance_decision"}')
    assert hashlib.sha256(data).hexdigest() != hashlib.sha256(data[len(label):]).hexdigest()


# -- keys that were replaced, revoked or rolled back ----------------------------------------------

def _next_registry(signet, *extra):
    """Publish the next version in place of the registry in use, as the operator does. Returns the old bytes."""
    before = signet.registry.read_bytes()
    os.replace(signet.publish("--previous", str(signet.registry), "--root-key", signet.public["root.1"], *extra),
               signet.registry)
    return before


def _rotate(signet, *extra):
    """SIGNET signs rows with row-2 from here on."""
    generate(signet.keys, "row-2")
    signet.stop()
    signet.configure(row_key="row-2")
    _next_registry(signet, *extra)
    signet.start()


def _add_with_signets_old_key(run, signet, kind, data, key_id="row-1"):
    """A row signed by somebody who copied row-1's private key before it was replaced."""
    from signet.keys import load
    row = {**dict.fromkeys(tc.SHIPPED_COLUMNS), "record_kind": kind, "action_type": kind, "node": "n",
           "reason": "forged", "cassette_version": "c:1", "data": data, "authorized_by": "compliance",
           "previous_hash": _rows(run)[-1]["current_hash"]}
    label = f"{ROW}/1 {signet.ledger}\n".encode()
    payload = att.signet_row_payload(label, "compliance", row["previous_hash"], kind, tc.content_prehash_of(row))
    row["authorized_by_sig"] = "abv4." + sa.encode_signature(
        key_id.encode() + b":" + load(signet.keys, key_id).sign(payload))
    row["current_hash"] = tc.recompute_current_hash(row)
    _insert(run, row)
    return _rows(run)[-1]["id"]


DELETED = {"counterparty": "acme-bank", "ingest_id": "I-1", "deleted_at": NOW, "scope": "active",
           "method": "hard delete", "stamp": "attested"}


def test_a_replaced_key_signs_nothing_that_counts(world, harness, signet):  # noqa: F811
    _, run, _ = world
    _decide(harness(), "S-1")
    _rotate(signet)
    started = harness()
    _decide(started, "S-2")
    assert started.ledger.verify_chain()["ok"] and tc.verify_rows(_rows(run), _keys()) is None
    forged = _add_with_signets_old_key(run, signet, "contract_deletion", DELETED)
    row = _rows(run)[-1]
    assert tc.verify_row_attestation(row, _keys())[0] == att.STATUS_OK  # the signature is right
    assert started.ledger.get_contract_rows("acme-bank") == []
    violations = started.ledger.verify_chain(mode="audit")["violations"]
    assert len(violations) == 1 and violations[0].startswith(f"Entry {forged}: UNATTESTED")
    assert "row-2 replaced" in violations[0]
    assert tc.verify_rows(_rows(run), _keys())[:2] == (forged, tc.VIOLATION_UNATTESTED)
    _decide(started, "S-3")  # and the honest row after it is not blamed
    assert len(started.ledger.verify_chain(mode="audit")["violations"]) == 1


def test_a_row_committed_late_still_ends_the_old_keys_time(world, harness, signet):  # noqa: F811
    """Row ids are handed out before rows are committed. A reader that had looked past the new key's first row kept
    the old key's row for as long as it ran."""
    _, run, _ = world
    started = harness()
    _decide(started, "S-1")
    _rotate(signet)
    run("ALTER TABLE ledger_entries DISABLE TRIGGER USER")
    [(late,)] = run("SELECT nextval(pg_get_serial_sequence('ledger_entries', 'id'))")
    forged = _add_with_signets_old_key(run, signet, "contract_deletion", DELETED)
    assert [r["id"] for r in started.ledger.get_contract_rows("acme-bank")] == [forged]  # nothing says otherwise yet
    judge, conn = RowJudge(_keys()), psycopg2.connect(**{**PG_CONFIG, "dbname": world[0].dbname})
    conn.autocommit = True
    assert judge.judge(conn.cursor(), [forged])[forged][0] == COUNTED
    first = _add_with_signets_old_key(run, signet, "contract_deletion", {**DELETED, "ingest_id": "I-2"}, "row-2")
    run("UPDATE ledger_entries SET id = %s WHERE id = %s", late, first)
    assert [r["id"] for r in started.ledger.get_contract_rows("acme-bank")] == [late]
    assert judge.judge(conn.cursor(), [forged])[forged][0] == NOT_OURS  # what it remembered is asked again
    conn.close()


def test_a_replaced_key_does_not_come_back(world, harness, signet):  # noqa: F811
    """Its rows after the change read like those of somebody who copied it, and for good. So none is written:
    the writer says to make a new key, before SIGNET is asked, and with a new one it goes on."""
    _, run, _ = world
    started = harness()
    _decide(started, "S-1")
    _rotate(signet)
    _decide(started, "S-2")
    signet.stop()
    signet.configure(row_key="row-1")
    _next_registry(signet)
    signet.start()
    before, signed = len(_rows(run)), len(signet.signed())
    with pytest.raises(sa.SignerUnavailable, match="make a new one") as caught:
        _decide(started, "S-3")
    assert caught.value.refused and len(_rows(run)) == before and len(signet.signed()) == signed
    generate(signet.keys, "row-3")
    signet.stop()
    signet.configure(row_key="row-3")
    _next_registry(signet)
    signet.start()
    _decide(started, "S-3")
    assert [d["input_data"]["episode_id"] for d in started.ledger.get_decisions()] == ["S-3", "S-2", "S-1"]
    assert started.ledger.verify_chain()["ok"] and tc.verify_rows(_rows(run), _keys()) is None


def test_a_signer_that_answers_and_does_not_sign_costs_one_attempt(monkeypatch):
    """At its rate SIGNET refuses the probe for another reason, so the worker went on and spent job after job."""
    monkeypatch.setattr(sentinel_worker, "SIGNER_RETRY_S", 0)
    monkeypatch.setattr(sentinel_worker, "signer_answers", lambda _path: True)
    busy = sa.SignerUnavailable("busy")
    worker, queue = _worker([busy, busy, busy, busy, {"error": None}])
    worker.run_forever()
    assert queue.given_back == ["a"] and queue.acked == ["b"]


def test_a_signer_that_does_not_sign_does_not_open_the_databases_breaker():
    from circuit_breaker import CircuitBreaker, CircuitState
    breaker = CircuitBreaker("ledger", failure_threshold=1, reset_timeout_s=60)

    def silent():
        raise sa.SignerUnavailable("down")
    for _ in range(3):
        with pytest.raises(sa.SignerUnavailable):
            breaker.call(silent)
    assert breaker.state is CircuitState.CLOSED


def test_revoking_a_signet_key_does_not_bring_the_shared_key_back(world, switched):  # noqa: F811
    """The switch to SIGNET was the first row whose signature holds today, so a revocation moved it."""
    _, run, _ = world
    started, box = switched
    _add_with_the_old_key(run, "contract_deletion", DELETED)
    forged = _rows(run)[-1]["id"]
    assert started.ledger.get_contract_rows("acme-bank") == []
    _rotate(box, "--revoke", "row-1")
    assert started.ledger.get_contract_rows("acme-bank") == []
    assert any(v.startswith(f"Entry {forged}: UNATTESTED") and "shared key" in v
               for v in started.ledger.verify_chain(mode="audit")["violations"])
    rows = _rows(run)
    assert tc.signet_switch_row(rows, _keys()) < forged


def test_an_older_registry_put_back_is_refused_by_a_running_process(world, harness, signet):  # noqa: F811
    started = harness()
    _decide(started, "S-1")
    generate(signet.keys, "row-2")
    signet.configure(row_key="row-2")
    older = _next_registry(signet, "--revoke", "row-1")
    assert not started.ledger.verify_chain(mode="audit")["ok"]
    signet.registry.write_bytes(older)
    with pytest.raises(RuntimeError, match="an older registry was put back"):
        sa.verifier_from_env()


def test_an_anchor_over_no_rows_vouches_for_none(world, harness, signet):  # noqa: F811
    open_ledger, run, anchor = world
    started = harness()
    _decide(started, "S-1")
    tc.write_head_anchor(str(anchor), "genesis", 0, att.attestation_key())
    assert any("it seals 0 rows" in v for v in started.ledger.verify_chain(mode="audit")["violations"])
    with pytest.raises(LedgerAnchorError, match="seals 0 rows"):
        open_ledger()


# -- a signer that is there and does not answer ---------------------------------------------------

def _listener(path, serve):
    import socket
    import threading
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(8)

    def run():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(conn,), daemon=True).start()
    threading.Thread(target=run, daemon=True).start()
    return server


def test_one_limit_holds_for_the_whole_signature(signet, tmp_path, monkeypatch):
    """One byte at a time is never late for a limit on each read, and the ledger's lock was held throughout."""
    import time

    def drip(conn):
        try:
            for _ in range(200):
                conn.sendall(b"\0")
                time.sleep(0.05)
        except OSError:
            pass
    server = _listener(tmp_path / "slow.sock", drip)
    monkeypatch.setenv(sa.ENV_SOCKET, str(tmp_path / "slow.sock"))
    monkeypatch.setattr(sa, "TIMEOUT_S", 0.5)
    began = time.monotonic()
    with pytest.raises(sa.SignerUnavailable) as failed:
        sa.signer_from_env().sign_row(b"x")
    assert not failed.value.refused and time.monotonic() - began < 2
    assert not sa.signer_answers(str(tmp_path / "slow.sock"))
    server.close()


def test_a_frozen_or_busy_signer_does_not_count_as_back(signet, monkeypatch):
    import signal
    monkeypatch.setattr(sa, "TIMEOUT_S", 0.5)
    signet.proc.send_signal(signal.SIGSTOP)
    try:
        assert not sa.signer_answers(str(signet.socket))  # it still accepts the connection
    finally:
        signet.proc.send_signal(signal.SIGCONT)
    assert sa.signer_answers(str(signet.socket))
    from signet import client

    def busy(*args, **kwargs):
        raise client.SignetRefused("busy", "try again later")
    monkeypatch.setattr(client, "request", busy)
    assert not sa.signer_answers(str(signet.socket))


# -- one bad row does not blind the comparison ----------------------------------------------------

def test_no_row_added_with_the_login_alone_stops_the_export_or_the_list(
        world, harness, signet, tmp_path, monkeypatch, capsys):  # noqa: F811
    import psycopg2
    open_ledger, run, anchor = world
    _decide(harness(), "S-1")
    real = _rows(run)[-1]
    with before_the_link_check(run):
        _insert(run, {**real, "current_hash": "c" * 64, "call_sid": None,
                      "input_data": {**real["input_data"], "episode_id": "copy"}})
        for body in ("1" * 5000, '{"a":' * 3000 + "1" + "}" * 3000, "[1]"):
            run("INSERT INTO ledger_entries (record_kind, action_type, data, authorized_by, authorized_by_sig, previous_hash,"
                " current_hash) VALUES ('contract_deletion', 'x', %s::jsonb, 'x', 'abv4.x', 'x', md5(%s))", body, body)
    monkeypatch.setenv("POSTGRES_DB", open_ledger.dbname)
    export = tmp_path / "export.json"
    monkeypatch.setattr(sys, "argv", ["export_ledger.py", "--out", str(export)])
    from scripts import export_ledger
    psycopg2.extras.register_default_jsonb(globally=True)  # as in a process that opened no ledger
    assert export_ledger.main() == 0
    assert len(json.loads(export.read_text())["rows"]) == len(run("SELECT 1 FROM ledger_entries"))
    capsys.readouterr()
    assert signed_digests.main(["--export", str(export)]) == 1
    said = capsys.readouterr()
    assert [line.split()[0] for line in said.out.splitlines()] == signet.signed()
    assert said.err.count("does not hold") == 4
    offline = verify_receipts.verify(verify_receipts.load_export(str(export)), tc.read_head_anchor(str(anchor)), _keys())
    assert offline[1] == real["id"] + 1


def test_a_new_ledger_has_room_for_more_rows_than_anybody_can_use_up(world):  # noqa: F811
    """A 32-bit id ran out in about 20 minutes of asking the sequence for numbers, and then nothing could be written."""
    world[0]()
    types = dict(world[1]("SELECT attname, format_type(atttypid, atttypmod) FROM pg_attribute "
                          "WHERE attrelid = 'ledger_entries'::regclass AND attname IN ('id', 'supersedes_id')"))
    assert types == {"id": "bigint", "supersedes_id": "bigint"}
    assert world[1]("SELECT seqmax FROM pg_sequence WHERE seqrelid = 'ledger_entries_id_seq'::regclass")[0][0] == 2 ** 63 - 1


# -- what a person did is signed apart -----------------------------------------------------------

PERSON = "sentinel-ledger-person"


class _Apart(Signet):
    """A signer with a third purpose, for a person's acts. `workers` may not use it."""

    def __init__(self, root, person=True):
        self.person, self.person_key, self.worker = person, "person-1", True
        self.purpose, self.person_label = PERSON, f"{PERSON}/1 test-ledger\n"
        super().__init__(root)

    def configure(self, **kwargs):
        super().configure(**kwargs)
        if not (self.keys / f"{self.person_key}.key").exists():
            generate(self.keys, self.person_key)
        config = json.loads(self.config.read_text())
        config["purposes"][self.purpose] = {
            "key_id": self.person_key, "label": self.person_label,
            "allowed_uids": [self.uid if self.person else self.uid + 1]}
        config["purposes"][ROW]["allowed_uids"] = [self.uid if self.worker else self.uid + 1]
        self.config.write_text(json.dumps(config))

    def account_of(self, worker, person):
        """From here on this process runs under an account that may sign for these."""
        self.stop()
        self.worker, self.person = worker, person
        self.configure()
        self.start()


@pytest.fixture
def apart(tmp_path, world, monkeypatch):  # noqa: F811
    box = _Apart(tmp_path / "apart").start()
    _use(monkeypatch, box)
    yield box
    box.stop()


def _acts(ledger, row, anchor=None):
    """Each way to record what a person did."""
    return {"human_selection": lambda: ledger.record_human_selection(row["current_hash"], "override", "Dana", "why"),
            "reviewer_revocation": lambda: ledger.record_reviewer_revocation("lens", "ab" * 32, "Dana"),
            "floor_policy": lambda: ledger.record_floor_policy("lens", "enforced", "Dana"),
            "decision_supersession": lambda: ledger.supersede_decision(
                row["id"], "Dana", "wrong income", {"outcome": "approved"}),
            "contract_approval": lambda: _grant(ledger),
            "regulatory_cassette_removed": lambda: ledger.record_regulatory_cassette_event(
                "regulatory_cassette_removed", "lens:1", "ab" * 32, "cd" * 32, "live", "Reg B", "Dana"),
            "anchor_reseal": lambda: _accept_without_an_anchor(ledger, anchor)}


def _accept_without_an_anchor(ledger, anchor):
    kept = anchor.read_bytes()
    anchor.unlink()
    try:
        ledger.accept_and_reseal_anchor("Dana", "a new place for it")
    finally:
        if not anchor.exists():
            anchor.write_bytes(kept)


def test_the_table_of_acts_is_whole():
    from canonical_fields import PERSON_RECORD_KINDS
    assert set(_acts(None, None)) == set(PERSON_RECORD_KINDS)


def test_the_worker_cannot_record_what_a_person_did(world, harness, apart):  # noqa: F811
    """EXECUTED before this purpose: the worker's account recorded an approval by "Dana" and every check passed."""
    started = harness()
    _decide(started, "S-1")
    row = [r for r in _rows(world[1]) if r["record_kind"] == "governance_decision"][0]
    apart.account_of(worker=True, person=False)
    before = len(_rows(world[1]))
    for kind, act in _acts(started.ledger, row, world[2]).items():
        with pytest.raises(sa.SignerUnavailable) as caught:
            act()
        assert caught.value.refused, kind
    assert len(_rows(world[1])) == before
    _decide(started, "S-2")                                     # its own work goes on


def test_the_web_entrance_starts_and_records_a_review_and_cannot_decide(world, harness, apart):  # noqa: F811
    """Its account may not sign ordinary rows, so the worker has to have started first."""
    started = harness()
    _decide(started, "S-1")
    row = _rows(world[1])[-1]
    apart.account_of(worker=False, person=True)
    entrance = world[0]()
    entrance.record_human_selection(row["current_hash"], "concur", "Dana", "why")
    before = len(_rows(world[1]))
    with pytest.raises((sa.SignerUnavailable, AssertionError)):
        _decide(started, "S-2")
    assert len(_rows(world[1])) == before
    assert entrance.verify_chain(mode="audit")["violations"] == []


def test_a_persons_acts_hold_and_every_checker_agrees(world, harness, apart):  # noqa: F811
    _, run, anchor = world
    started = harness()
    _decide(started, "S-1")
    row = [r for r in _rows(run) if r["record_kind"] == "governance_decision"][0]
    for act in _acts(started.ledger, row, anchor).values():
        act()
    _decide(started, "S-2")
    rows = _rows(run)
    assert started.ledger.verify_chain(mode="audit")["violations"] == []
    assert tc.verify_rows(rows, _keys()) is None
    assert verify_receipts.verify(rows, tc.read_head_anchor(str(anchor)), _keys())[1:3] == (None, None)
    assert len(apart.signed(PERSON)) == 7
    cursor = started.ledger.pool.getconn().cursor()
    assert {answer for answer, _ in RowJudge(_keys()).judge(cursor, rows).values()} == {COUNTED}


@pytest.mark.parametrize("kind, purpose", [("human_selection", ROW), ("governance_decision", PERSON)])
def test_a_signature_for_the_other_purpose_does_not_hold(world, harness, apart, kind, purpose):  # noqa: F811
    """A taken-over worker signs the bytes itself and adds the row with its database login. The web entrance,
    taken over, can do the same and cannot make a decision."""
    started = harness()
    _decide(started, "S-1")
    started.ledger.record_human_selection(_rows(world[1])[-1]["current_hash"], "concur", "Dana", "why")
    rows = _rows(world[1])
    row = dict([r for r in rows if r["record_kind"] == kind][0], previous_hash=rows[-1]["current_hash"])
    if kind == "governance_decision":
        row["input_data"] = {**row["input_data"], "episode_id": "S-2"}
        row["subject_digest"] = subject_digest(row["input_data"])
    verifier = att.attestation_key().verifier
    for label in {verifier.row_label, f"{PERSON}/1 {apart.ledger}\n".encode()}:
        if not label.startswith(purpose.encode()):
            continue
        row["authorized_by_sig"] = "abv4." + att.attestation_key()._ask(purpose, att.signet_row_payload(
            label, row["authorized_by"], row["previous_hash"], kind, tc.content_prehash_of(row)))
    row["current_hash"] = tc.recompute_current_hash(row)
    _insert(world[1], row)
    row_id = _rows(world[1])[-1]["id"]
    whole = _rows(world[1])
    assert "needs" in tc.verify_rows(whole, _keys())[2] and tc.verify_rows(whole, _keys())[0] == row_id
    found = started.ledger.verify_chain(mode="audit")["violations"]
    assert len(found) == 1 and found[0].startswith(f"Entry {row_id}:")
    cursor = started.ledger.pool.getconn().cursor()
    assert RowJudge(_keys()).judge(cursor, [row_id])[row_id][0] == NOT_OURS


def test_each_purpose_changes_its_key_without_the_other(world, harness, apart):  # noqa: F811
    started = harness()

    def both(name):
        _decide(started, name)
        row = [r for r in _rows(world[1]) if r["record_kind"] == "governance_decision"][-1]
        started.ledger.record_human_selection(row["current_hash"], "concur", "Dana", "why")
    both("S-1")
    for n, change in enumerate(("person", "row"), 2):
        apart.stop()
        previous = apart.registry
        if change == "person":
            apart.person_key = "person-2"
            apart.configure()
        else:
            generate(apart.keys, "row-2")
            apart.configure(row_key="row-2")
        new = apart.publish("--previous", str(previous), "--root-key", apart.public["root.1"])
        os.replace(new, previous)
        apart.registry = previous
        apart.start()
        both(f"S-{n}")
    assert started.ledger.verify_chain(mode="audit")["violations"] == []
    assert tc.verify_rows(_rows(world[1]), _keys()) is None


def test_the_comparison_lists_one_purpose_at_a_time(world, harness, apart, tmp_path, monkeypatch, capsys):  # noqa: F811
    started = harness()
    _decide(started, "S-1")
    started.ledger.record_human_selection(_rows(world[1])[-1]["current_hash"], "concur", "Dana", "why")
    export = tmp_path / "export.json"
    monkeypatch.setenv("POSTGRES_DB", world[0].dbname)
    monkeypatch.setattr(sys, "argv", ["export_ledger.py", "--out", str(export)])
    from scripts import export_ledger
    export_ledger.main()
    capsys.readouterr()
    for purpose, more in ((ROW, []), (PERSON, ["--purpose", PERSON])):
        assert signed_digests.main(["--export", str(export), *more]) == 0
        out = capsys.readouterr()
        assert [line.split()[0] for line in out.out.splitlines()] == apart.signed(purpose)
        assert "signed for" in out.err
    assert signed_digests.main(["--export", str(export), "--purpose", HEAD]) == 2


@pytest.mark.parametrize("version", [None, "0", "one"])
def test_production_needs_the_newest_registry_version(signet, monkeypatch, version):
    monkeypatch.setenv("FORTRESS_ENV", "production")
    if version is not None:
        monkeypatch.setenv(sa.ENV_MIN_VERSION, version)
    with pytest.raises(RuntimeError, match="cannot be used"):
        sa.verifier_from_env()


def test_production_needs_the_purpose_for_people(signet, apart, monkeypatch):
    monkeypatch.setenv("FORTRESS_ENV", "production")
    monkeypatch.setattr(sa, "_own_account", lambda: signet.uid + 1)
    monkeypatch.setenv(sa.ENV_MIN_VERSION, "1")
    assert sa.signer_from_env().verifier.person_purpose == PERSON
    _use(monkeypatch, signet)
    assert sa.verifier_from_env().person_purpose is None        # whoever only checks is not stopped
    with pytest.raises(RuntimeError, match="what a person did"):
        sa.signer_from_env()


def _list(box, monkeypatch, **changed):
    """Publish a registry after changing the signer's config."""
    box.stop()
    vars(box).update(changed)
    box.configure()
    box.registry = box.publish("--previous", str(box.registry), "--root-key", box.public["root.1"])
    box.start()
    _use(monkeypatch, box)


def test_the_label_says_which_purpose_is_for_people_and_no_checker_has_to_be_told(
        world, harness, tmp_path, monkeypatch):  # noqa: F811
    """A checker that was not told the name of the purpose once called a worker's forgery good."""
    box = _Apart(tmp_path / "apart")
    box.purpose = "acts"
    box.configure()
    box.registry = box.publish()
    box.start()
    try:
        _use(monkeypatch, box)
        started = harness()
        _decide(started, "S-1")
        assert sa.verifier_from_env().person_purpose == "acts"
        box.account_of(worker=True, person=False)
        with pytest.raises(sa.SignerUnavailable):
            started.ledger.record_human_selection(_rows(world[1])[-1]["current_hash"], "concur", "Dana", "why")
    finally:
        box.stop()


def test_a_purpose_for_people_that_names_another_ledger_is_refused(apart, monkeypatch):
    _list(apart, monkeypatch, person_label=f"{PERSON}/1 tset-ledger\n")
    with pytest.raises(RuntimeError, match="does not name the ledger"):
        sa.verifier_from_env()


def test_listing_the_purpose_late_does_not_silently_undo_what_people_did(world, harness, tmp_path, monkeypatch):  # noqa: F811
    """A reviewer who was struck off counted again after the upgrade, and the worker started."""
    box = _Apart(tmp_path / "apart")
    real = sa.SignetVerifier._person_purpose
    monkeypatch.setattr(sa.SignetVerifier, "_person_purpose", lambda self: None)   # before this version
    box.start()
    try:
        _use(monkeypatch, box)
        started = harness()
        _decide(started, "S-1")
        for who in ("ab", "cd"):
            started.ledger.record_reviewer_revocation("lens", who * 32, "Dana")
        monkeypatch.setattr(sa.SignetVerifier, "_person_purpose", real)
        sa._cache.clear()
        with pytest.raises(RuntimeError, match="reviewer_revocation by Dana.*reviewer_revocation by Dana.*record again"):
            harness()
        world[0]().record_reviewer_revocation("lens", "ab" * 32, "Dana")             # an operator's command does start
        harness()
    finally:
        box.stop()

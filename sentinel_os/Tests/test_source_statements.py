"""The system a case comes from signs it, and nothing the worker holds can stand in for that.

Before this, a worker that was taken over could invent a case, or change one on its way in, and every checker accepted
it (docs/assurance/EVIDENCE_TRUST_REPORT.md, T1 and T2). Each attack here is made with what such a worker holds: its
code, its database login and its SIGNET account. The ledger's own refusals are switched off for it, since a worker that
was taken over would not run them. What must hold is what others check: the primary verifier, the customer's walk, the
auditor's tool and the judge every program asks before it acts on a row.

A real PostgreSQL and a real SIGNET process. Requires a user that may create databases.
"""
import copy
import importlib.util
import json
import os
import subprocess
import sys

import psycopg2
import pytest

import twin_custody as tc
from Tests.conftest import PG_CONFIG
from Tests.test_anchor_guard import world  # noqa: F401  (fixture)
from Tests.test_signed_decisions import _CONFIG, SERVICE, _rows, _Yes, verify_receipts
from Tests.test_signet_connection import PERSON, _Apart, _use
from Tests.test_submission_job_ids import _body
from canonical_fields import SOURCE_RECEIVED_AT_KEY, SOURCE_STATEMENTS_KEY
from cassettes.mortgage_cassette import MortgageCassette
from governance import signet_attestation as sa
from governance.authorized_by_attestation import KeySet, attestation_keyset, signet_row_payload
from governance.counted_rows import COUNTED, RowJudge
from governance.ledger_postgres import PostgreSQLLedger, SourceRefused
from governance.source_statement import SourceWalk, sign
from governance_harness import GovernanceHarness
from sentinel_worker import SOURCE_REFUSED, GovernanceHarnessJobAdapter
from signet.keys import generate, load
from twin_detector import OptionADecryptor, run_detection
from witness_checks import FLOORS

_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "evidence_source.py")
_spec = importlib.util.spec_from_file_location("evidence_source", _SCRIPT)
evidence_source = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(evidence_source)
LEDGER = "test-ledger"


class Sources:
    """The source's own machine, and the root key holder's."""

    def __init__(self, root, box):
        self.box, self.keys, self.count = box, root / "source-keys", 0
        self.keys.mkdir(mode=0o700)

    def register(self, name="core_banking", role="observer", key_id="bank-1"):
        path = self.keys / f"{key_id}.key"
        public = (load(self.keys, key_id).public_key().public_bytes_raw().hex() if path.exists()
                  else generate(self.keys, key_id))
        assert self.run("register", "--source", name, "--role", role, "--key-id", key_id, "--public-key", public) == 0
        return self

    def revoke(self, key_id="bank-1", *until):
        assert self.run("revoke", "--key-id", key_id, *(until or ("--nothing-counts",))) == 0

    def run(self, command, *args):
        version = json.loads(self.box.registry.read_text())["registry"]["version"]
        return evidence_source.main([command, "--registry", str(self.box.registry), "--root-dir", str(self.box.keys),
                                     "--root-key-id", "root.1", "--current-version", str(version), *args])

    def signed(self, body, name="core_banking", role="observer", key_id="bank-1", ledger=LEDGER, **more):
        self.count += 1
        envelope = sign(body, source=name, role=role, ledger=ledger, key=load(self.keys, key_id), key_id=key_id,
                        sequence=more.pop("sequence", self.count), **more)
        return {**body, "source_statements": [*body.get("source_statements", []), envelope]}


def _case(episode_id, amount=250000.0, event="d", source="core_banking:eod", **more):
    body = _body(episode_id, amount, event, **more)
    body["events"][0]["source"] = source
    return body


@pytest.fixture
def place(world, tmp_path, monkeypatch):  # noqa: F811
    """A worker that signs through SIGNET, a registered source, and the floor that requires it."""
    open_ledger, run, _ = world
    box = _Apart(tmp_path / "signet").start()
    _use(monkeypatch, box)
    monkeypatch.setenv(sa.ENV_MIN_VERSION, "1")
    sources = Sources(tmp_path, box).register()
    harness = GovernanceHarness({**_CONFIG, "postgres_db": open_ledger.dbname}, MortgageCassette(), decider=_Yes(),
                                service_identity=SERVICE)
    adapter = GovernanceHarnessJobAdapter(harness, require_events=True)
    adapter.run, adapter.dbname, adapter.sources, adapter.ledger = run, open_ledger.dbname, sources, harness.ledger
    yield adapter
    harness.shutdown()
    box.stop()


def _require(place):
    assert place.ledger.record_floor_policy("source", "enforced", "Dana")["status"] != "unchanged"


def _taken_over(monkeypatch):
    """The worker no longer refuses anything for want of a source."""
    for name in ("_source_fault", "_source_fault_on_chain", "source_fault"):
        monkeypatch.setattr(PostgreSQLLedger, name, lambda *a, **k: None)


def _customers_detector(rows, keys):
    """What the customer runs on their own sealed copy (twin_detector), holding public keys only."""
    private, public = tc.generate_recipient_keypair()
    replica = [{"primary_id": r["id"], "previous_hash": r["previous_hash"], "current_hash": r["current_hash"],
                "envelope": tc.seal(tc.canonical_json(r), public, {"replica_id": "r1", "primary_id": r["id"],
                                                                   "current_hash": r["current_hash"]})} for r in rows]
    feed = [{"id": r["id"], "previous_hash": r["previous_hash"], "current_hash": r["current_hash"], "t": None,
             "cassette_snapshot": r.get("cassette_snapshot")} for r in rows]
    return run_detection(replica, feed, [], sla_seconds=0, replica_id="r1", decryptor=OptionADecryptor(private),
                         keys=keys)


def _every_checker(place, monkeypatch):
    """Each reader's answer about the newest decision. They must all be one answer: (holds, why)."""
    rows, keys = _rows(place.run), attestation_keyset()
    decision = [r for r in rows if r["record_kind"] == "governance_decision"][-1]["id"]
    primary = place.ledger.verify_chain(mode="full")
    customer = tc.verify_rows(rows, keys)
    detector = _customers_detector(rows, KeySet(None, signet=keys.signet))
    assert detector["witness_checks"].get("signatures") == "checked", detector
    assert (detector["verdict"] == "CLEAN") == (customer is None), detector
    conn = psycopg2.connect(**{**PG_CONFIG, "dbname": place.dbname})
    judged, why = RowJudge(keys).judge(conn.cursor(), [decision])[decision]
    conn.close()
    with monkeypatch.context() as no_anchor:      # its own tests are elsewhere, and it would answer first
        no_anchor.setattr(tc, "check_head_anchor", lambda *a, **k: None)
        auditor = verify_receipts.verify(rows, {}, keys)
    if customer is None:
        assert primary["ok"] and auditor[0] == "VERIFIED" and judged == COUNTED, (primary, auditor, judged, why)
        return True, ""
    assert detector["witness_checks"]["reasons"][0] == f"rows: entry {customer[0]} UNATTESTED ({customer[2]})"
    assert customer[0] == auditor[1] and customer[2] == auditor[2] and customer[1] == auditor[0] == "UNATTESTED"
    assert primary["violations"] == [f"Entry {customer[0]}: UNATTESTED ({customer[2]})"]
    assert (customer[0] == decision) == (judged != COUNTED), (customer, judged, why)
    return False, customer[2]


# --- the honest path -----------------------------------------------------------------------------------------------

def test_a_signed_case_is_recorded_and_every_checker_agrees(place, monkeypatch):
    _require(place)
    sent = place.sources.signed(_case("L-1"))
    assert place.process_call(sent)["error"] is None
    output = [r for r in _rows(place.run) if r["record_kind"] == "governance_decision"][-1]["decision_output"]
    assert output[SOURCE_STATEMENTS_KEY] == sent["source_statements"] and output[SOURCE_RECEIVED_AT_KEY] > 0
    assert _every_checker(place, monkeypatch) == (True, "")
    assert place.process_call(sent)["error"] == "duplicate_sid", "a redelivery is still a duplicate"
    fix = place.sources.signed(_case("L-1", 240000.0, "d2", correction=True))
    assert place.process_call(fix)["error"] is None
    assert _every_checker(place, monkeypatch) == (True, "")


def test_two_sources_each_vouch_for_their_own(place, monkeypatch):
    """A bureau signs its report without knowing the case. An AI signs its own claim, and it is kept apart from fact."""
    place.sources.register("bureau", "observer", "bureau-1").register("ai_desk", "actor", "ai-1")
    _require(place)
    body = _case("L-2")
    extra = {**body["events"][0], "source": "bureau", "event_id": "L-2:b", "fields": {"score": 700.0}}
    claim = {**body["events"][0], "source": "ai_desk:v4", "event_id": "L-2:a", "provenance": "attested",
             "fields": {"amount": 250000.0}}
    body["events"] += [extra, claim]
    body = place.sources.signed(body, "bureau", key_id="bureau-1", whole=False)
    body = place.sources.signed(body, "ai_desk", "actor", "ai-1", whole=False)
    assert place.process_call(place.sources.signed(body))["error"] is None
    assert _every_checker(place, monkeypatch) == (True, "")


def test_without_the_floor_an_unsigned_case_is_recorded_as_before(place, monkeypatch):
    assert place.process_call(_case("L-3"))["error"] is None
    assert _every_checker(place, monkeypatch) == (True, "")


# --- a worker that does what it should refuses -----------------------------------------------------------------------

def test_the_worker_refuses_before_it_asks_the_governor(place, monkeypatch):
    _require(place)
    monkeypatch.setattr(place.harness, "process", lambda *a, **k: pytest.fail("asked"))
    answer = place.process_call(_case("L-4"))
    assert answer["error"] == SOURCE_REFUSED and "no source signed this one" in answer["detail"]
    late = place.sources.signed(_case("L-5"), issued_at=99999999999999)
    assert "has not come yet" in place.process_call(late)["detail"]


def test_the_ledger_refuses_by_itself_and_under_its_lock(place, monkeypatch):
    """The floor can be raised between the worker's question and the write."""
    _require(place)
    monkeypatch.setattr(place.ledger, "source_fault", lambda *a, **k: None)
    with pytest.raises(SourceRefused, match="no source signed this one"):
        from Tests.test_observed_event_layer import _events, _record
        from Tests.test_verdict_receipts import _params
        monkeypatch.setenv("ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE", "1")
        place.ledger.append_decision(_record("L-6"), governance_params=_params(), observed_events=_events("L-6"))
    assert place.process_call(_case("L-7"))["error"] == SOURCE_REFUSED


def test_without_the_early_question_the_ledger_still_refuses(place, monkeypatch):
    """The early question saves a fee. It is not what keeps an unsigned or altered case out."""
    _require(place)
    monkeypatch.delattr(PostgreSQLLedger, "source_fault")
    before = len(_rows(place.run))
    altered = place.sources.signed(_case("L-8"))
    altered["events"][0]["fields"]["amount"] = 90000.0
    for body in (_case("L-9"), altered):
        assert place.process_call(body)["error"] == SOURCE_REFUSED
    assert len(_rows(place.run)) == before
    assert place.process_call(place.sources.signed(_case("L-10")))["error"] is None


def test_the_floor_waits_for_a_source(world, tmp_path, monkeypatch):  # noqa: F811
    box = _Apart(tmp_path / "signet").start()
    _use(monkeypatch, box)
    ledger = world[0]()
    try:
        with pytest.raises(ValueError, match="lists no source"):
            ledger.record_floor_policy("source", "enforced", "Dana")
    finally:
        ledger.close()
        box.stop()


# --- a worker that was taken over ------------------------------------------------------------------------------------

def _changed(change):
    def attack(s):
        body = s.signed(_case("A-1"))
        change(body)
        return body
    return attack


def _with(**changes):
    """Edit the signed statement itself."""
    return _changed(lambda b: b["source_statements"][0]["statement"].update(changes))


def _reuse(s):
    """A real statement about one case, put on another."""
    return {**_case("A-1"), "source_statements": s.signed(_case("REAL"))["source_statements"]}


def _own_key(s):
    """Signed by a key the worker made, under the source's name."""
    generate(s.keys, "mine")
    return s.signed(_case("A-1"), key_id="mine")


def _named(s):
    """Signed by the worker's key, which says it is the source's."""
    body = _own_key(s)
    body["source_statements"][0]["signature"] = body["source_statements"][0]["signature"].replace("mine.", "bank-1.")
    return body


def _worker_signs(s):
    """SIGNET, asked from the worker's own account for the source's purpose and then for its own."""
    from signet.client import SignetError, request
    with pytest.raises(SignetError):
        request(str(s.box.socket), "sentinel-source.core_banking", b"sentinel-source-observer/1 core_banking",
                timeout=5, expected_uid=s.box.uid)
    return _named(s)


def _other_speaks(s):
    """A listed source states an event that names another one."""
    s.register("bureau", "observer", "bureau-1")
    body = _case("A-1")
    body["events"][0]["source"] = "bureau"
    signed = s.signed(body, "bureau", key_id="bureau-1")
    for item in signed["events"]:
        item["source"] = "core_banking"
    return signed


def _actor(provenance, whole):
    def attack(s):
        s.register("ai_desk", "actor", "ai-1")
        body = _case("A-1", source="ai_desk")
        body["events"][0]["provenance"] = provenance
        return s.signed(body, "ai_desk", "actor", "ai-1", whole=whole)
    return attack


def _revoked(s):
    body = s.signed(_case("A-1"))
    s.revoke()
    return body


ATTACKS = {
    "invented": (lambda s: _case("A-1"), "no source signed the case"),
    "invented, with an empty list": (lambda s: {**_case("A-1"), "source_statements": []}, "not a list that fits"),
    "the figure changed": (_changed(lambda b: b["events"][0]["fields"].update(amount=90000.0)), "is not what"),
    "what was asked for changed": (_changed(lambda b: b["requested"].update(amount=260000.0)), "is not the one"),
    "the reason changed": (_changed(lambda b: b.update(outcome_reasons=["another reason altogether, in words"])),
                           "is not the one"),
    "an attribute added": (_changed(lambda b: b.update(attributes={"note": "x"})), "is not the one"),
    "the event's source renamed": (_changed(lambda b: b["events"][0].update(source="core_banking:other")),
                                   "is not what"),
    "an event added": (_changed(lambda b: b["events"].append({**b["events"][0], "event_id": "A-1:x"})),
                       "not exactly those of the case"),
    "a real statement on another case": (_reuse, "not exactly those of the case"),
    "the statement edited": (_with(sequence=77), "does not hold"),
    "the statement for another ledger": (lambda s: s.signed(_case("A-1"), ledger="other"), "does not hold"),
    "a key of its own": (_own_key, "does not list"),
    "a key of its own, renamed": (_named, "does not hold"),
    "SIGNET asked for the source's signature": (_worker_signs, "does not hold"),
    "one source in another's name": (_other_speaks, "each of its events exactly once"),
    "an AI's claim as a fact": (_actor("verified", False), "give the case as a whole"),
    "an AI gives the case": (_actor("attested", True), "may state its own claims and not the case"),
    "a revoked key": (_revoked, "revoked"),
}


@pytest.mark.parametrize("name", ATTACKS)
def test_a_false_case_is_found_by_every_checker(place, monkeypatch, name):
    attack, expected = ATTACKS[name]
    _require(place)
    body = attack(place.sources)
    _taken_over(monkeypatch)
    answer = place.process_call(body)
    assert answer["error"] is None and answer["ledger_write_failed"] is False, "the worker writes what it likes"
    holds, why = _every_checker(place, monkeypatch)
    assert not holds and expected in why, why


def test_an_actor_may_not_stamp_its_claim_a_fact(place, monkeypatch):
    """Beside a case an observer gives, so that the stamp alone is wrong."""
    place.sources.register("ai_desk", "actor", "ai-1")
    _require(place)
    body = _case("A-2")
    body["events"].append({**body["events"][0], "source": "ai_desk", "event_id": "A-2:ai", "fields": {"income": 9.0}})
    body = place.sources.signed(place.sources.signed(body, "ai_desk", "actor", "ai-1", whole=False))
    assert "what an actor says of itself" in place.process_call(body)["detail"]
    _taken_over(monkeypatch)
    assert place.process_call(body)["error"] is None
    assert "what an actor says of itself" in _every_checker(place, monkeypatch)[1]


def test_a_statement_that_does_not_hold_is_found_without_the_floor(place, monkeypatch):
    body = place.sources.signed(_case("A-3"))
    body["events"][0]["fields"]["amount"] = 90000.0
    _taken_over(monkeypatch)
    assert place.process_call(body)["error"] is None
    assert "is not what" in _every_checker(place, monkeypatch)[1]


def test_a_signed_correction_cannot_be_turned_on_another_case(place, monkeypatch):
    _require(place)
    place.process_call(place.sources.signed(_case("V-1")))
    place.process_call(place.sources.signed(_case("V-2")))
    other = [r for r in _rows(place.run) if r["record_kind"] == "governance_decision"][0]["current_hash"]
    fix = place.sources.signed(_case("V-2", 240000.0, "d2", correction=True))
    monkeypatch.setattr(place.ledger, "latest_episode_decision_hash", lambda episode_id: other)
    assert "about the same episode" in place.process_call(fix)["detail"]
    _taken_over(monkeypatch)
    assert place.process_call(fix)["error"] is None
    assert "about the same episode" in _every_checker(place, monkeypatch)[1]


def test_a_signed_correction_cannot_be_turned_on_nothing(place, monkeypatch):
    """The decision it corrects would stay in force beside it. The ledger's own code does not write such a row, so this
    one is put in with SQL, signed by SIGNET as the worker may ask."""
    _require(place)
    place.process_call(place.sources.signed(_case("V-3")))
    assert place.process_call(place.sources.signed(_case("V-3", 240000.0, "d2", correction=True)))["error"] is None
    rows = _rows(place.run)
    at = max(i for i, r in enumerate(rows) if r["record_kind"] == "governance_decision")
    decision = {**rows[at], "replaces_hash": "ab" * 32}
    signet, raw = attestation_keyset().signet, load(place.sources.box.keys, "row-1")
    decision["authorized_by_sig"] = "abv4." + sa.encode_signature(b"row-1:" + raw.sign(signet_row_payload(
        signet.label_of("governance_decision"), decision["authorized_by"], decision["previous_hash"],
        "governance_decision", tc.content_prehash_of(decision))))
    decision["current_hash"] = tc.recompute_current_hash(decision)
    event = {**rows[at + 1], "previous_hash": decision["current_hash"]}
    event["current_hash"] = tc.recompute_current_hash(event)
    for row in (decision, event):
        place.run("ALTER TABLE ledger_entries DISABLE TRIGGER ALL; UPDATE ledger_entries SET replaces_hash = %s, "
                  "authorized_by_sig = %s, previous_hash = %s, current_hash = %s WHERE id = %s; "
                  "ALTER TABLE ledger_entries ENABLE TRIGGER ALL", row["replaces_hash"], row["authorized_by_sig"],
                  row["previous_hash"], row["current_hash"], row["id"])
    conn = psycopg2.connect(**{**PG_CONFIG, "dbname": place.dbname})
    assert RowJudge(attestation_keyset()).judge(conn.cursor(), [decision["id"]])[decision["id"]][0] != COUNTED
    conn.close()
    for found in (tc.verify_rows(_rows(place.run), attestation_keyset())[2],
                  " ".join(place.ledger.verify_chain(mode="full")["violations"])):
        assert "about the same episode" in found, found


def test_a_decision_is_not_replaced_without_a_signed_correction(place, monkeypatch):
    _require(place)
    place.process_call(place.sources.signed(_case("V-3")))
    unsigned = place.sources.signed(_case("V-3", 1.0, "d2"))       # the source says nothing of a correction
    unsigned["correction"] = True                                   # the worker does
    assert "did not sign a correction" in place.process_call(unsigned)["detail"]
    _taken_over(monkeypatch)
    assert place.process_call(unsigned)["error"] is None
    assert "did not sign a correction" in _every_checker(place, monkeypatch)[1]


def test_the_same_signed_case_cannot_be_recorded_twice(place, monkeypatch):
    """The database refuses an event id a second time, whoever asks."""
    _require(place)
    sent = place.sources.signed(_case("V-4"))
    assert place.process_call(sent)["error"] is None
    before = len(_rows(place.run))
    _taken_over(monkeypatch)
    for name in ("episode_decision_exists", "_decision_block"):
        monkeypatch.setattr(place.ledger, name, lambda *a, **k: None)
    assert place.process_call(copy.deepcopy(sent))["ledger_write_failed"] is True
    assert len(_rows(place.run)) == before


def test_the_worker_cannot_lower_the_floor(place, monkeypatch):
    """Its SIGNET account may not sign a person's act, and with its database login alone the row is not believed."""
    _require(place)
    place.sources.box.account_of(worker=True, person=False)
    with pytest.raises(sa.SignerUnavailable):
        place.ledger.record_floor_policy("source", "report", "Dana")
    monkeypatch.setattr(sa.SignetVerifier, "purpose_of", lambda self, kind: self.row_purpose)
    assert place.ledger.record_floor_policy("source", "report", "Dana")["status"] != "unchanged", "it signs as itself"
    monkeypatch.undo()
    _use(monkeypatch, place.sources.box)
    assert place.ledger.floor_enforced_since("source") is not None
    _taken_over(monkeypatch)
    assert place.process_call(_case("A-9"))["error"] is None
    found = place.ledger.verify_chain(mode="full")["violations"]
    assert any("no source signed the case" in v for v in found) and any("needs " + PERSON in v for v in found)


def test_a_person_can_release_the_floor(place, monkeypatch):
    _require(place)
    place.ledger.record_floor_policy("source", "report", "Dana")
    assert place.process_call(_case("L-8"))["error"] is None
    assert _every_checker(place, monkeypatch) == (True, "")


def test_a_dropped_case_shows_as_a_gap(place):
    """The worker can still lose a case. It cannot lose one from the middle unseen."""
    for n in (1, 2, 5):
        assert place.process_call(place.sources.signed(_case(f"G-{n}"), sequence=n))["error"] is None
    result = place.ledger.verify_chain()
    assert result["ok"] and result["unaccounted"] == ["Source core_banking: statement 3 to 4 is not on this chain"]


def test_a_decision_without_its_last_event_fails_a_whole_chain_and_waits_in_a_growing_one(place):
    place.process_call(place.sources.signed(_case("W-1")))
    rows, keys = _rows(place.run)[:-1], attestation_keyset()
    assert tc.verify_rows(rows, keys) is None
    assert tc.verify_rows(rows, keys, whole=True)[1] == "UNATTESTED"


def test_a_checker_without_the_registry_does_not_pass_what_it_cannot_check(place, monkeypatch):
    place.process_call(place.sources.signed(_case("W-2")))
    rows = _rows(place.run)
    walk = SourceWalk(KeySet(None))
    assert [found[1] for found in map(walk.see, rows) if found] == [
        "there is no registry here to check its source statements with"]
    blind = SourceWalk(None)
    assert not any(map(blind.see, rows)), "a reader given no keys says nothing about signatures"


def test_a_customer_with_no_registry_is_told_that_no_signature_was_checked(place, monkeypatch):
    """A statement signed by nobody's key passes there, so the report may not read as if it were checked."""
    body = _own_key(place.sources)
    _taken_over(monkeypatch)
    assert place.process_call(body)["error"] is None
    rows = _rows(place.run)
    blind = _customers_detector(rows, None)
    assert blind["verdict"] == "CLEAN" and blind["witness_checks"]["signatures"].startswith("not checked")
    assert _customers_detector(rows, attestation_keyset())["verdict"] == "FINDINGS"


def test_the_auditors_tool_holds_an_enforced_floor_as_the_ledger_does(place, monkeypatch):
    """It used to print VERIFIED for a decision the ledger's own check fails (T7)."""
    assert place.process_call(_case("F-1"))["error"] is None
    place.ledger.record_floor_policy("evidence", "enforced", "Dana")
    place.require_events = False
    bare = {k: v for k, v in _case("F-2").items() if k != "events"}
    assert place.process_call({**bare, "actual": {"granted": True, "amount": 250000.0}})["error"] is None
    rows, keys = _rows(place.run), attestation_keyset()
    primary = place.ledger.verify_chain(mode="full")["violations"]
    with monkeypatch.context() as no_anchor:
        no_anchor.setattr(tc, "check_head_anchor", lambda *a, **k: None)
        word, row_id, why, _ = verify_receipts.verify(rows, {}, keys)
    assert word == "UNEVIDENCED" and len(primary) == 1 and primary[0].startswith(f"Entry {row_id}: UNEVIDENCED (")
    assert why.split(";")[0] in primary[0]
    assert word in verify_receipts.VERDICTS and set(verify_receipts.FLOOR_WORDS) == {n for n, _ in FLOORS}


# --- the registry ------------------------------------------------------------------------------------------------------

def test_a_second_key_replaces_the_first_and_keeps_what_it_signed(place, monkeypatch):
    _require(place)
    place.process_call(place.sources.signed(_case("K-1")))
    place.sources.register(key_id="bank-2")
    assert place.process_call(place.sources.signed(_case("K-2"), key_id="bank-2"))["error"] is None
    assert _every_checker(place, monkeypatch) == (True, "")


def test_signets_own_rotation_keeps_the_sources(place):
    """`signet registry` writes the next version from its config, which does not know them."""
    box = place.sources.box
    generate(box.keys, "row-2")
    box.configure()
    config = json.loads(box.config.read_text())
    config["purposes"]["sentinel-ledger-row"]["key_id"] = "row-2"
    box.config.write_text(json.dumps(config))
    out = box.root / "next.json"
    subprocess.run([sys.executable, "-m", "signet", "registry", "--config", str(box.config), "--previous",
                    str(box.registry), "--root-key", box.public["root.1"], "--out", str(out)], check=True, timeout=60)
    body = json.loads(out.read_text())["registry"]
    assert "sentinel-source.core_banking" in body["purposes"]
    assert {k["key_id"]: k["status"] for k in body["keys"]}["bank-1"] == "current"


@pytest.mark.parametrize("args", [
    ("register", "--source", "core_banking", "--role", "actor", "--key-id", "x", "--public-key", "ab" * 32),
    ("register", "--source", "two words", "--role", "actor", "--key-id", "x", "--public-key", "ab" * 32),
    ("register", "--source", "new", "--role", "actor", "--key-id", "row-1", "--public-key", "ab" * 32),
    ("revoke", "--key-id", "row-1", "--nothing-counts"), ("revoke", "--key-id", "nobody", "--nothing-counts")])
def test_the_registry_command_refuses_and_leaves_the_registry_as_it_was(place, args):
    before = place.sources.box.registry.read_bytes()
    assert place.sources.run(*args) == 1
    assert place.sources.box.registry.read_bytes() == before


def test_the_command_signs_what_the_worker_accepts(place, tmp_path, capsys):
    _require(place)
    sent = tmp_path / "case.json"
    sent.write_text(json.dumps(_case("C-1")))
    capsys.readouterr()
    assert evidence_source.main(["sign", "--keys-dir", str(place.sources.keys), "--key-id", "bank-1", "--source",
                                 "core_banking", "--ledger", LEDGER, "--sequence", "1", str(sent)]) == 0
    assert place.process_call(json.loads(capsys.readouterr().out))["error"] is None

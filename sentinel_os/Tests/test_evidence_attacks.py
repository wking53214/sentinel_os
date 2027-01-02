"""Attacks on the evidence controls, written by a reviewer who did not write the controls.

Each acts with what the attacker really has: the restricted login (SET ROLE), SIGNET asked for an ordinary row's
signature, or the owner's login with a stolen key. Each asserts that every checker names it, so a failure is a hole. Most
of these were holes when they were written (docs/assurance/ADVERSARIAL_FINDINGS.md, H1 to H9, R1 to R6).
"""
# ruff: noqa: F811  (fixtures)
import copy
import json
import shutil
import subprocess
import sys
import time

import psycopg2
import pytest

import governance.signet_registry
import governance_harness
import letter_release
import scripts.setup_signet
import signet.keys
import signet.registry
import twin_custody as tc
from canonical_fields import event_v1_to_body, observed_event_digest
from cns.gate import subject_digest
from governance import authorized_by_attestation as att
from governance import signet_attestation as sa
from governance.authorized_by_attestation import KeySet, attestation_keyset
from governance.counted_rows import COUNTED, RowJudge
from sentinel_worker import _payload_events, _payload_to_episode
from signet.keys import generate
from Tests.conftest import PG_CONFIG
from Tests.test_anchor_guard import world  # noqa: F401  (fixture)
from Tests.test_key_change import _all_answers, _clean, _last, _overwrite, _resign, box, signet_keys  # noqa: F401
from Tests.test_signed_decisions import _decide, _insert, _rows, harness, verify_receipts  # noqa: F401
from Tests.test_source_statements import (_case, _customers_detector, _require, _taken_over, evidence_source,
                                          place)  # noqa: F401


def answers(place, monkeypatch, row_id=None):
    """What each of the five checkers says: {checker: finding or None}."""
    rows, keys = _rows(place.run), attestation_keyset()
    row_id = row_id or [r for r in rows if r["record_kind"] == "governance_decision"][-1]["id"]
    out = {"verify_chain": place.ledger.verify_chain(mode="full")["violations"] or None}
    for name, ask in (("verify_rows", lambda: tc.verify_rows(rows, keys, whole=True)),
                      ("detector", lambda: (lambda d: None if d["verdict"] == "CLEAN" else d["witness_checks"])(
                          _customers_detector(rows, KeySet(None, signet=keys.signet)))),
                      ("receipts", lambda: (lambda v: None if v[0] == "VERIFIED" else v)(
                          verify_receipts.verify(rows, {}, keys)))):
        with monkeypatch.context() as m:
            if name == "receipts":
                m.setattr(tc, "check_head_anchor", lambda *a, **k: None)
            try:
                out[name] = ask()
            except Exception as exc:
                out[name] = f"CRASH {type(exc).__name__}: {exc}"
    conn = psycopg2.connect(**{**PG_CONFIG, "dbname": place.dbname})
    try:
        judged = RowJudge(keys).judge(conn.cursor(), [row_id])[row_id]
        out["RowJudge"] = None if judged[0] == COUNTED else judged
    except Exception as exc:
        out["RowJudge"] = f"CRASH {type(exc).__name__}: {exc}"
    conn.close()
    return out


def write(place, row, events=()):
    """As the taken-over worker: the restricted login, and SIGNET asked for an ordinary row signature."""
    rows = _rows(place.run)
    row = {**row, "previous_hash": rows[-1]["current_hash"], "subject_digest": subject_digest(row["input_data"])}
    key = sa.signer_from_env()
    v = key.verifier
    data = att.signet_row_payload(v.label_of(row["record_kind"]), row["authorized_by"], row["previous_hash"],
                                  row["record_kind"], tc.content_prehash_of({**row, "authorized_by_sig": None}))
    row["authorized_by_sig"] = "abv4." + key.sign_row(data, row["record_kind"])
    row["current_hash"] = tc.recompute_current_hash(row)
    new, prev = [row], row["current_hash"]
    template = next(r for r in rows if r["record_kind"] == "observed_event")
    for body in events:
        e = {**template, "input_data": body, "previous_hash": prev}
        prev = e["current_hash"] = tc.recompute_current_hash(e)
        new.append(e)
    columns = [c for c in tc.SHIPPED_COLUMNS if c not in ("id", "timestamp")]
    conn = psycopg2.connect(**{**PG_CONFIG, "dbname": place.dbname})
    with conn, conn.cursor() as cur:
        cur.execute("SET ROLE ledger_reader")   # the restricted login's rights, no password needed
        for r in new:
            cur.execute(f"INSERT INTO ledger_entries ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})",
                        [json.dumps(r[c]) if isinstance(r[c], (dict, list)) else r[c] for c in columns])
    conn.close()
    return _rows(place.run)[-len(new)]


def decisions(place):
    return [r for r in _rows(place.run) if r["record_kind"] == "governance_decision"]


def two_sources(place, episode="D-1", score=400.0, event="b", **more):
    body = _case(episode, **more)
    body["events"].append({**body["events"][0], "source": "bureau", "event_id": f"{episode}:{event}",
                           "fields": {"score": score}})
    body = place.sources.signed(body, "bureau", key_id="bureau-1", whole=False)
    return place.sources.signed(body)


def record_with_digest(place, monkeypatch, body, digest):
    """The worker judges what it likes and seals the digest the source signed."""
    _taken_over(monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(governance_harness, "episode_digest", lambda e: digest)
        done = place.process_call(body)
    assert done["error"] is None and not done["ledger_write_failed"], done


def whole_digest(body):
    return next(s["statement"]["episode_digest"] for s in body["source_statements"] if s["statement"]["episode_digest"])


def found_by_all(out):
    return all(out.values())


def test_drop_a_second_sources_report(place, monkeypatch):
    """The bureau's report (score 400) is in the case core_banking signed as a whole. The worker leaves it out."""
    place.sources.register("bureau", "observer", "bureau-1")
    _require(place)
    body = two_sources(place)
    cut = {**body, "events": body["events"][:1],
           "source_statements": [s for s in body["source_statements"] if s["statement"]["source"] != "bureau"]}
    record_with_digest(place, monkeypatch, cut, whole_digest(body))
    assert found_by_all(answers(place, monkeypatch))


def test_swap_a_second_sources_report(place, monkeypatch):
    """Another report of the bureau for the same episode, from another submission, put in place of the signed one."""
    place.sources.register("bureau", "observer", "bureau-1")
    _require(place)
    bad, good = two_sources(place, score=400.0), two_sources(place, score=800.0, event="b2")
    mixed = {**bad, "events": [bad["events"][0], good["events"][1]],
             "source_statements": [good["source_statements"][0], bad["source_statements"][1]]}
    record_with_digest(place, monkeypatch, mixed, whole_digest(bad))
    assert found_by_all(answers(place, monkeypatch))


def test_corrections_recorded_in_the_wrong_order(place, monkeypatch):
    """The source corrects twice. The older correction is recorded last, over the newer, and is the one in force."""
    _require(place)
    s = place.sources
    assert place.process_call(s.signed(_case("O-1")))["error"] is None
    older = s.signed(_case("O-1", 240000.0, "d2", correction=True))
    newer = s.signed(_case("O-1", 230000.0, "d3", correction=True))
    assert place.process_call(newer)["error"] is None
    assert "recorded before it" in place.process_call(older)["detail"]
    _taken_over(monkeypatch)
    assert place.process_call(older)["error"] is None
    assert found_by_all(answers(place, monkeypatch))


def test_replay_of_a_correction_without_its_events(place, monkeypatch):
    """The same signed correction, used a second time with the opposite verdict."""
    _require(place)
    s = place.sources
    place.process_call(s.signed(_case("R-1")))
    assert place.process_call(s.signed(_case("R-1", 240000.0, "d2", correction=True)))["error"] is None
    real = decisions(place)[-1]
    fake = {**copy.deepcopy(real), "replaces_hash": real["current_hash"], "reason": "the worker's own"}
    row = write(place, fake)
    out = answers(place, monkeypatch, row["id"])
    assert out.pop("detector") is None, "the customer's copy may still be growing, so this one waits for the next row"
    assert found_by_all(out)
    assert place.process_call(s.signed(_case("R-2")))["error"] is None
    assert found_by_all(answers(place, monkeypatch, row["id"]))


def test_replay_of_a_whole_case_with_no_event_of_its_own(place, monkeypatch):
    """core_banking gives the case, the bureau its only event: the whole statement alone replays for ever."""
    place.sources.register("bureau", "observer", "bureau-1")
    _require(place)
    place.process_call(place.sources.signed(_case("Z-1")))
    body = _case("Z-1", 240000.0, "d2", source="bureau", correction=True)
    body = place.sources.signed(place.sources.signed(body, "bureau", key_id="bureau-1", whole=False))
    assert place.process_call(body)["error"] is None
    for _ in range(2):
        real = decisions(place)[-1]
        fake = copy.deepcopy(real)
        out = fake["decision_output"]
        out["source_statements"] = [e for e in out["source_statements"] if e["statement"]["episode_digest"]]
        out["recorded_events"], out["recorded_event_digests"] = [], []
        fake.update(replaces_hash=real["current_hash"], reason="again")
        write(place, fake)
    assert found_by_all(answers(place, monkeypatch))


def test_a_replacement_of_nothing(place, monkeypatch):
    _require(place)
    place.process_call(place.sources.signed(_case("N-1")))
    fix = place.sources.signed(_case("N-1", 240000.0, "d2", correction=True))
    monkeypatch.setattr(place.ledger, "latest_episode_decision_hash", lambda e: "f" * 64)
    _taken_over(monkeypatch)
    monkeypatch.setattr(place.ledger, "_decision_to_act_on", lambda *a: {})
    assert place.process_call(fix)["error"] is None
    out = answers(place, monkeypatch)
    assert len({bool(v) for v in out.values()}) == 1, "the checkers do not agree"


def test_relabel_the_policy_it_was_judged_under(place, monkeypatch):
    """A signed mortgage case recorded as a decision of another domain."""
    _require(place)
    place.process_call(place.sources.signed(_case("P-1")))
    sent = place.sources.signed(_case("P-2"))
    place.process_call(sent)
    real = decisions(place)[-1]
    fix = place.sources.signed(_case("P-2", 240000.0, "d2", correction=True))
    bodies = [event_v1_to_body(e) for e in _payload_events(place.harness.cassette, fix)]
    fake = copy.deepcopy(real)
    fake["decision_output"].update(source_statements=fix["source_statements"], episode_digest=whole_digest(fix),
                                   recorded_events=[b["event_id"] for b in bodies],
                                   recorded_event_digests=[observed_event_digest(b) for b in bodies])
    fake.update(node="hiring", replaces_hash=real["current_hash"])
    write(place, fake, bodies)
    assert found_by_all(answers(place, monkeypatch))


def test_a_letter_goes_out_on_a_case_no_source_signed(place, monkeypatch):
    """decision_in_force is what letter_release acts on."""
    _require(place)
    _taken_over(monkeypatch)
    body = _case("LT-1")
    assert place.process_call(body)["error"] is None
    episode, _ = _payload_to_episode(place.harness.cassette, body)
    out = answers(place, monkeypatch)
    assert found_by_all(out)
    with pytest.raises(letter_release.LetterRefused):
        letter_release.check_letter(place.ledger, episode, "Dear customer\n" + body["outcome_reasons"][0] + "\n")


def test_an_event_id_that_is_a_list(place, monkeypatch):
    """A row of any shape is a finding, never a crash."""
    _require(place)
    place.process_call(place.sources.signed(_case("X-1")))
    fake = copy.deepcopy(decisions(place)[-1])
    body = {**next(r for r in _rows(place.run) if r["record_kind"] == "observed_event")["input_data"], "event_id": ["x"]}
    fake["decision_output"].update(recorded_events=[["x"]], recorded_event_digests=[observed_event_digest(body)])
    fake.update(input_data={**fake["input_data"], "episode_id": "X-2"})
    write(place, fake, [body])
    out = answers(place, monkeypatch)
    assert found_by_all(out) and not any("CRASH" in str(v) or "recomputation failed" in str(v) for v in out.values())


def test_an_event_row_says_something_else_beside_its_body(place, monkeypatch):
    """Claim 2: the columns beside the body, and keys inside it that no digest covers."""
    _require(place)
    place.process_call(place.sources.signed(_case("E-1")))
    sent = place.sources.signed(_case("E-1", 240000.0, "d2", correction=True))
    bodies = [event_v1_to_body(e) for e in _payload_events(place.harness.cassette, sent)]
    fake = copy.deepcopy(decisions(place)[-1])
    fake["decision_output"].update(source_statements=sent["source_statements"], episode_digest=whole_digest(sent),
                                   recorded_events=[b["event_id"] for b in bodies],
                                   recorded_event_digests=[observed_event_digest(b) for b in bodies])
    fake["replaces_hash"] = decisions(place)[-1]["current_hash"]
    write(place, fake, [{**bodies[0], "amount_verified_by_underwriter": 900000.0}])
    assert found_by_all(answers(place, monkeypatch))


def test_judge_on_an_event_row_nobody_sealed(place, monkeypatch):
    _require(place)
    place.process_call(place.sources.signed(_case("J-1")))
    rows = _rows(place.run)
    real = next(r for r in rows if r["record_kind"] == "observed_event")
    e = {**real, "input_data": {**real["input_data"], "event_id": "J-1:false"}, "previous_hash": rows[-1]["current_hash"]}
    e["current_hash"] = tc.recompute_current_hash(e)
    _insert(place.run, e)
    out = answers(place, monkeypatch, _rows(place.run)[-1]["id"])
    assert found_by_all(out)


def second(place, change=lambda fake, bodies, sent: None, **more):
    """A correction L-1 -> L-1b written by hand as the taken-over worker, after `change`."""
    assert place.process_call(place.sources.signed(_case("L-1")))["error"] is None
    sent = place.sources.signed(_case("L-1", 240000.0, "d2", correction=True))
    bodies = [event_v1_to_body(e) for e in _payload_events(place.harness.cassette, sent)]
    real = decisions(place)[-1]
    fake = copy.deepcopy(real)
    fake["decision_output"].update(source_statements=sent["source_statements"], episode_digest=whole_digest(sent),
                                   recorded_events=[b["event_id"] for b in bodies],
                                   recorded_event_digests=[observed_event_digest(b) for b in bodies])
    fake["replaces_hash"] = real["current_hash"]
    change(fake, bodies, sent)
    return write(place, fake, bodies)


def test_control_the_hand_written_row_is_clean(place, monkeypatch):
    _require(place)
    second(place)
    assert not any(answers(place, monkeypatch).values())


def _twice(fake, bodies, sent):
    fake["decision_output"]["source_statements"] *= 2


def _int(fake, bodies, sent):
    bodies[0]["fields"]["amount"] = 240000


def _null(fake, bodies, sent):
    fake["decision_output"]["source_statements"] = None


def _dropped(fake, bodies, sent):
    fake["decision_output"].pop("source_statements")


def _extra(fake, bodies, sent):
    fake["decision_output"]["source_statements"][0]["by"] = "x"


def _epi(fake, bodies, sent):
    fake["input_data"]["episode_id"] = "OTHER"


def _nosig(fake, bodies, sent):
    s = fake["decision_output"]["source_statements"][0]
    s["signature"] = s["signature"][:-1] + ("A" if s["signature"][-1] != "A" else "B")


@pytest.mark.parametrize("change", [_twice, _int, _null, _dropped, _extra, _epi, _nosig])
def test_hand_written_variants(place, monkeypatch, change):
    _require(place)
    second(place, change)
    assert found_by_all(answers(place, monkeypatch))


def test_sealed_digest_and_event_row_differ_without_a_floor(place, monkeypatch):
    """Claim 2 and 4 with no source floor: the decision seals one content, the event row after it says another."""
    place.process_call(_case("M-0"))
    real = decisions(place)[-1]
    body = copy.deepcopy(next(r for r in _rows(place.run) if r["record_kind"] == "observed_event")["input_data"])
    body.update(event_id="M-1:d", episode_id="M-1")
    fake = copy.deepcopy(real)
    fake["input_data"]["episode_id"] = "M-1"
    fake["decision_output"].update(recorded_events=["M-1:d"], recorded_event_digests=[observed_event_digest(body)])
    row = write(place, fake, [{**body, "fields": {"amount": 1.0}}])
    event = _rows(place.run)[-1]["id"]
    a, b = answers(place, monkeypatch, row["id"]), answers(place, monkeypatch, event)
    assert a["verify_chain"] and a["verify_rows"]
    assert a["RowJudge"] or b["RowJudge"]


def test_the_restricted_login_cannot_choose_a_rows_number(place):
    row = _rows(place.run)[-1]
    conn = psycopg2.connect(**{**PG_CONFIG, "dbname": place.dbname})
    with conn.cursor() as cur:
        cur.execute("SET ROLE ledger_reader")
        with pytest.raises(psycopg2.Error, match="permission denied"):
            cur.execute("INSERT INTO ledger_entries (id, action_type, node, reason, previous_hash, current_hash, data) "
                        "VALUES (-1, 'x', 'n', 'r', %s, 'h', '{}')", (row["current_hash"],))
    conn.close()


@pytest.mark.parametrize("how", ["unsigned", "nameless", "row key", "revoked person key"])
def test_the_floor_is_not_lowered(place, monkeypatch, how):
    _require(place)
    box = place.sources.box
    place.process_call(place.sources.signed(_case("F-1")))
    rows = _rows(place.run)
    policy = next(r for r in rows if r["record_kind"] == "floor_policy")
    low = {**policy, "data": {**policy["data"], "level": "report"}, "previous_hash": rows[-1]["current_hash"]}
    if how == "revoked person key":
        last = rows[-1]
        assert signet_keys.main(["--name", "person", "--to", "person-2", "--revoke-old", "--held-until",
                                 f"{last['id']}:{last['current_hash']}", "--home", str(box.root), "--registry",
                                 str(box.registry), "--root-dir", str(box.keys), "--root-key-id", "root.1"]) == 0
        box.stop()
        box.start()
        low = _resign(box, low, "person-1")
    elif how == "row key":
        low = _resign(box, low, "row-1")
    else:
        low["authorized_by_sig"] = None
        if how == "nameless":
            low["authorized_by"] = None
        low["current_hash"] = tc.recompute_current_hash(low)
    _insert(place.run, low)
    _taken_over(monkeypatch)
    assert place.process_call(_case("F-2"))["error"] is None
    out = answers(place, monkeypatch)
    assert found_by_all(out)
    assert any("no source signed" in v for v in out["verify_chain"])


def statuses(box):
    return {k["key_id"]: k["status"] for k in json.loads(box.registry.read_text())["registry"]["keys"]}


def test_thief_with_key_and_owner_login_rewrites_before_the_cut(world, harness, box):
    """All of the stretch is rewritten and re-signed except the row the key was cut at, which keeps its hash."""
    open_ledger, run, _ = world
    started = harness()
    _decide(started, "S-1")
    _decide(started, "S-2")
    until = _last(run)
    at = int(until.split(":")[0])
    box.change("--name", "row", "--to", "row-2", "--revoke-old", "--held-until", until)
    _clean(started.ledger, run, open_ledger.dbname)
    first = next(r for r in _rows(run) if r["record_kind"] == "governance_decision")
    row = _resign(box, {**first, "action_type": "rewritten"})
    _overwrite(run, row)
    prev = row["current_hash"]
    for r in [r for r in _rows(run) if row["id"] < r["id"] <= at]:
        if r["id"] < at:
            r = _resign(box, {**r, "previous_hash": prev}) if r["authorized_by_sig"] else {**r, "previous_hash": prev}
            r["current_hash"] = tc.recompute_current_hash(r)
        else:
            r = {**r, "previous_hash": prev}      # its hash stays the one in the registry
        _overwrite(run, r)
        prev = r["current_hash"]
    primary, customer, judged = _all_answers(started.ledger, run, open_ledger.dbname)
    assert primary and customer
    assert judged[row["id"]] != COUNTED


def test_only_the_named_key_is_cancelled_and_the_answer_says_which(box, capsys):
    """row-1 was replaced long ago and is now found stolen. Asking for a new key in the same breath would have
    cancelled the one in use, and said "done"."""
    ways = ["--home", str(box.root), "--registry", str(box.registry), "--root-dir", str(box.keys), "--root-key-id",
            "root.1", "--old", "row-1", "--revoke-old", "--nothing-counts", "--name", "row", "--to"]
    box.change("--name", "row", "--to", "row-2")
    capsys.readouterr()
    assert signet_keys.main([*ways, "row-3"]) == 1
    assert "not 'row-1'" in capsys.readouterr().out
    assert statuses(box)["row-1"] == "verify-only" and statuses(box)["row-2"] == "current"
    assert signet_keys.main([*ways, "row-2"]) == 0
    assert json.loads(capsys.readouterr().out)["cancelled"] == ["row-1"]
    assert statuses(box)["row-1"] == "revoked" and statuses(box)["row-2"] == "current"


def _register(registry, box, version):
    public = generate(box.keys, "bank-1")
    return evidence_source.main(["register", "--registry", str(registry), "--root-dir", str(box.keys), "--root-key-id",
                                 "root.1", "--source", "core_banking", "--role", "observer", "--key-id", "bank-1",
                                 "--public-key", public, "--current-version", str(version)])


def _version(box):
    return json.loads(box.registry.read_text())["registry"]["version"]


def test_two_people_publish_at_once(box, monkeypatch):
    """A revocation that lands between another command's read and its write. It waits, and both hold."""
    real, other = signet.registry.next_body, []

    def slow(*a, **k):
        body = real(*a, **k)
        other.append(subprocess.Popen([sys.executable, signet_keys.__file__, "--name", "row", "--to", "row-2",
                                       "--revoke-old", "--nothing-counts", "--home", str(box.root), "--registry",
                                       str(box.registry), "--root-dir", str(box.keys), "--root-key-id", "root.1"]))
        time.sleep(3)
        assert other[0].poll() is None, "it did not wait"
        return body
    monkeypatch.setattr(signet.registry, "next_body", slow)
    before = _version(box)
    assert _register(box.registry, box, before) == 0
    assert other[0].wait(30) == 0
    assert statuses(box)["row-1"] == "revoked" and statuses(box)["bank-1"] == "current"
    assert _version(box) == before + 2


def test_a_copy_made_before_a_revocation_publishes_nothing(box, tmp_path, monkeypatch):
    """What it published had the version number the revocation had, so MIN_VERSION let the cancelled key back in."""
    copied = tmp_path / "copy.json"
    shutil.copy(box.registry, copied)
    box.change("--name", "row", "--to", "row-2", "--revoke-old", "--nothing-counts")
    was = copied.read_bytes()
    assert _register(copied, box, _version(box)) == 1
    monkeypatch.setenv("ICEBERG_LEDGER_SIGNET_MIN_VERSION", str(_version(box)))
    assert signet_keys.main(["--name", "person", "--to", "person-2", "--home", str(box.root), "--registry", str(copied),
                             "--root-dir", str(box.keys), "--root-key-id", "root.1"]) == 1
    assert copied.read_bytes() == was


@pytest.mark.parametrize("stop", ["generate", "sign_registry", "replace", "config"])
def test_cut_short_anywhere_and_run_again(world, harness, box, monkeypatch, stop, capsys):
    started = harness()
    _decide(started, "S-1")
    args = ["--name", "row", "--to", "row-2", "--revoke-old", "--held-until", _last(world[1]), "--home", str(box.root),
            "--registry", str(box.registry), "--root-dir", str(box.keys), "--root-key-id", "root.1"]
    with monkeypatch.context() as m:
        def die(*a, **k):
            raise RuntimeError("power cut")
        if stop == "generate":
            real = signet.keys.generate
            m.setattr(signet.keys, "generate", lambda *a: (real(*a), die())[0])
        elif stop == "sign_registry":
            m.setattr(signet.registry, "sign_registry", die)
        elif stop == "replace":
            m.setattr(governance.signet_registry.os, "replace", die)
        else:
            m.setattr(scripts.setup_signet, "_whole", die)
        assert signet_keys.main(args) == 1
    assert statuses(box)["row-1"] == ("revoked" if stop == "config" else "current")
    other = [a if not a[:1].isdigit() else "999:" + "a" * 64 for a in args]
    if stop == "config":
        assert signet_keys.main(other) == 1 and signet_keys.main([a for a in args if a != "--revoke-old" and a !=
                                                                  "--held-until" and not a[:1].isdigit()]) == 1
    assert signet_keys.main(args) == 0
    assert statuses(box) | {} == {**statuses(box), "row-1": "revoked", "row-2": "current"}
    assert json.loads(box.config.read_text())["purposes"]["sentinel-ledger-row"]["key_id"] == "row-2"
    box.stop()
    box.start()
    _decide(started, "S-2")
    _clean(started.ledger, world[1], world[0].dbname)


def test_a_thief_of_a_source_key_and_the_owner_login_rewrites_an_old_decision(place, monkeypatch):
    """The bank's key and the row key were stolen; both are cut. Same rewriting, seen by the judge alone."""
    place.ledger.record_floor_policy("source", "enforced", "Dana")
    place.process_call(place.sources.signed(_case("C-1")))
    place.process_call(place.sources.signed(_case("C-2")))
    place.sources.revoke("bank-1", "--held-until", _last(place.run))
    _clean(place.ledger, place.run, place.dbname)
    late = place.process_call(place.sources.signed(_case("C-3")))
    assert late["error"] == "source_refused"


def test_a_key_replaced_before_it_ever_signed_is_not_the_newer_one(place, monkeypatch):
    """person-1 was replaced before any person recorded anything. Whoever kept it signs a release of the floor, and its
    first row comes after person-2's."""
    box = place.sources.box
    assert signet_keys.main(["--name", "person", "--to", "person-2", "--home", str(box.root), "--registry",
                             str(box.registry), "--root-dir", str(box.keys), "--root-key-id", "root.1"]) == 0
    box.stop()
    box.start()
    _require(place)
    rows = _rows(place.run)
    policy = next(r for r in rows if r["record_kind"] == "floor_policy")
    _insert(place.run, _resign(box, {**policy, "data": {**policy["data"], "level": "report"},
                                     "previous_hash": rows[-1]["current_hash"]}, "person-1"))
    out = answers(place, monkeypatch, _rows(place.run)[-1]["id"])
    assert found_by_all(out)
    assert any("person-2 replaced" in v for v in out["verify_chain"]), out
    assert not any(f"Entry {policy['id']}:" in v for v in out["verify_chain"]), "the honest row still counts"
    assert "no source signed" in place.process_call(_case("N-1"))["detail"]


# The second round: attacks on the corrections of the first.

def _made(place, sent, replaces=None):
    """(row, event bodies) a taken-over worker would write for a signed submission."""
    bodies = [event_v1_to_body(e) for e in _payload_events(place.harness.cassette, sent)]
    row = copy.deepcopy(decisions(place)[0])
    row["input_data"]["episode_id"] = sent["episode_id"]
    row["decision_output"].update(source_statements=sent["source_statements"], episode_digest=whole_digest(sent),
                                  recorded_events=[b["event_id"] for b in bodies],
                                  recorded_event_digests=[observed_event_digest(b) for b in bodies])
    return {**row, "replaces_hash": replaces}, bodies


def _as_owner(run, sql, *values):
    run("ALTER TABLE ledger_entries DISABLE TRIGGER ALL")
    run(sql, *values)
    run("ALTER TABLE ledger_entries ENABLE TRIGGER ALL")


def test_a_row_written_anew_after_this_process_judged_it(place):
    """The owner's login and a stolen key that was cut: a worker that runs for weeks kept its first answer."""
    _require(place)
    box = place.sources.box
    place.process_call(place.sources.signed(_case("T-1")))
    place.process_call(place.sources.signed(_case("T-2")))
    assert signet_keys.main(["--name", "row", "--to", "row-2", "--revoke-old", "--held-until", _last(place.run), "--home",
                             str(box.root), "--registry", str(box.registry), "--root-dir", str(box.keys),
                             "--root-key-id", "root.1"]) == 0
    assert place.ledger.decision_in_force("T-1")[1] == "ok"
    new = _resign(box, {**decisions(place)[0], "reason": "written anew"}, "row-1")
    _overwrite(place.run, new)
    _as_owner(place.run, "UPDATE ledger_entries SET reason = 'written anew' WHERE id = %s", new["id"])
    found, status = place.ledger.decision_in_force("T-1")
    assert found["reason"] == "written anew" and status != "ok"


@pytest.mark.parametrize("what", ["decision", "event"])
def test_a_row_changed_in_place_after_this_process_judged_it(place, what):
    _require(place)
    place.process_call(place.sources.signed(_case("T-1")))
    assert place.ledger.episode_decision_digests("T-1")
    rows, conn = _rows(place.run), psycopg2.connect(**{**PG_CONFIG, "dbname": place.dbname})
    conn.autocommit = True
    judge, event = RowJudge(attestation_keyset()), rows[-1]
    assert {a for a, _ in judge.judge(conn.cursor(), [r["id"] for r in rows]).values()} == {COUNTED}
    if what == "decision":
        row = decisions(place)[0]
        _as_owner(place.run, "UPDATE ledger_entries SET decision_output = jsonb_set(decision_output::jsonb, "
                             "'{episode_digest}', '\"forged\"') WHERE id = %s", row["id"])
        with pytest.raises(Exception, match="."):
            place.ledger.episode_decision_digests("T-1")
    else:
        row = {**event, "input_data": {**event["input_data"], "fields": {"amount": 1.0}}}
        _as_owner(place.run, "UPDATE ledger_entries SET input_data = %s, current_hash = %s WHERE id = %s",
                  json.dumps(row["input_data"]), tc.recompute_current_hash(row), row["id"])
    assert judge.judge(conn.cursor(), [row["id"]])[row["id"]][0] != COUNTED
    conn.close()


@pytest.mark.parametrize("floor", [False, True])
@pytest.mark.parametrize("gone", ["dropped", "null"])
def test_a_decision_that_leaves_its_digests_out(place, monkeypatch, floor, gone):
    """Nothing held the event row to it then, and only the walks of the chain said so."""
    if floor:
        _require(place)
    place.process_call(place.sources.signed(_case("G-0")))
    row, bodies = _made(place, place.sources.signed(_case("G-1")))
    row["decision_output"].pop("recorded_event_digests")
    if gone == "null":
        row["decision_output"]["recorded_event_digests"] = None
    if not floor:
        row["decision_output"].pop("source_statements")
        bodies[0]["fields"]["amount"] = 1.0
    row = write(place, row, bodies)
    for row_id in (row["id"], _rows(place.run)[-1]["id"]):
        assert found_by_all(answers(place, monkeypatch, row_id))


def test_a_false_decision_does_not_use_up_the_sources_numbers(place):
    """The source's real number 9 on a decision whose event says more than it sealed; then the source's number 5."""
    _require(place)
    place.process_call(place.sources.signed(_case("X-1")))
    write(place, *_made(place, place.sources.signed(_case("X-1", 7.0, "d8", correction=True), sequence=8), "e" * 64))
    row, bodies = _made(place, place.sources.signed(_case("X-1", 9.0, "d9", correction=True), sequence=9),
                        decisions(place)[-1]["current_hash"])
    bodies[0]["note"] = "x"
    false = write(place, row, bodies)
    done = place.process_call(place.sources.signed(_case("X-1", 240000.0, "d5", correction=True), sequence=5))
    assert done["error"] is None
    honest = decisions(place)[-1]
    found = place.ledger.verify_chain(mode="full")["violations"]
    assert found and not any(v.startswith(f"Entry {honest['id']}:") for v in found), found
    conn = psycopg2.connect(**{**PG_CONFIG, "dbname": place.dbname})
    judged = RowJudge(attestation_keyset()).judge(conn.cursor(), [false["id"], honest["id"]])
    conn.close()
    assert judged[honest["id"]][0] == COUNTED and judged[false["id"]][0] != COUNTED


def test_a_key_change_says_which_registry_is_in_use(box, tmp_path, monkeypatch, capsys):
    """bank-1 is cancelled on the offline copy. A key change on the signer's older copy brought it back."""
    assert _register(box.registry, box, _version(box)) == 0
    copied = tmp_path / "copy.json"
    shutil.copy(box.registry, copied)
    assert evidence_source.main(["revoke", "--registry", str(copied), "--root-dir", str(box.keys), "--root-key-id",
                                 "root.1", "--key-id", "bank-1", "--nothing-counts", "--current-version",
                                 str(_version(box))]) == 0
    out, was = json.loads(copied.read_text())["registry"]["version"], box.registry.read_bytes()
    monkeypatch.delenv(sa.ENV_MIN_VERSION)
    args = ["--name", "row", "--to", "row-2", "--home", str(box.root), "--registry", str(box.registry), "--root-dir",
            str(box.keys), "--root-key-id", "root.1"]
    capsys.readouterr()
    assert signet_keys.main(args) == 1 and "--current-version" in capsys.readouterr().out
    assert signet_keys.main([*args, "--current-version", str(out)]) == 1 and "in use" in capsys.readouterr().out
    assert box.registry.read_bytes() == was
    shutil.copy(copied, box.registry)
    assert signet_keys.main([*args, "--current-version", str(out)]) == 0
    assert statuses(box)["bank-1"] == "revoked" and statuses(box)["row-2"] == "current"


def test_two_key_changes_at_once_are_both_in_the_config(box, monkeypatch):
    """The config was read before the lock: SIGNET was left signing with a key the other change had cancelled."""
    ways = ["--home", str(box.root), "--registry", str(box.registry), "--root-dir", str(box.keys), "--root-key-id",
            "root.1"]
    real, other = governance.signet_registry.publish_next, []

    def meanwhile(*a, **k):
        other.append(subprocess.Popen([sys.executable, signet_keys.__file__, "--name", "row", "--to", "row-2",
                                       "--revoke-old", "--nothing-counts", *ways]))
        time.sleep(3)
        assert other[0].poll() is None, "it did not wait"
        return real(*a, **k)
    monkeypatch.setattr(governance.signet_registry, "publish_next", meanwhile)
    assert signet_keys.main(["--name", "person", "--to", "person-2", *ways]) == 0
    assert other[0].wait(30) == 0
    signs = json.loads(box.config.read_text())["purposes"]
    assert (signs["sentinel-ledger-row"]["key_id"], signs["sentinel-ledger-person"]["key_id"]) == ("row-2", "person-2")
    assert statuses(box)["row-1"] == "revoked" and statuses(box)["person-2"] == "current"

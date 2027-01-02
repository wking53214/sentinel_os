"""Replacing a signing key, and cancelling a stolen one without losing what its owner signed.

Revoking used to void everything a key ever signed, so one theft made every honest decision stop counting
(docs/assurance/EVIDENCE_TRUST_REPORT.md, T8), and there was no command for either (T11). The thief here has the key
itself, the worker's database login, and in the last part the database owner's.

A real PostgreSQL and a real SIGNET process. Requires a user that may create databases.
"""
import importlib.util
import json
import os

import psycopg2
import pytest

import twin_custody as tc
from Tests.conftest import PG_CONFIG
from Tests.test_anchor_guard import world  # noqa: F401  (fixture)
from Tests.test_signed_decisions import _decide, _insert, _rows, harness  # noqa: F401  (fixture)
from Tests.test_signet_connection import _Apart, _use
from Tests.test_source_statements import Sources, _case, place  # noqa: F401  (fixture)
from governance import authorized_by_attestation as att
from governance import signet_attestation as sa
from governance.counted_rows import COUNTED, NOT_OURS, RowJudge
from cns.gate import subject_digest
from signet.keys import load

_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "signet_keys.py")
_spec = importlib.util.spec_from_file_location("signet_keys", _SCRIPT)
signet_keys = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(signet_keys)


class Box(_Apart):
    """Laid out as setup_signet.py leaves it: the root key lives apart."""

    def change(self, *args, expect=0):
        done = signet_keys.main([*args, "--home", str(self.root), "--registry", str(self.registry),
                                 "--root-dir", str(self.keys), "--root-key-id", "root.1"])
        assert done == expect
        if not expect:
            self.stop()
            self.start()


@pytest.fixture
def box(tmp_path, world, monkeypatch):  # noqa: F811
    made = Box(tmp_path / "signet").start()
    _use(monkeypatch, made)
    monkeypatch.setenv(sa.ENV_MIN_VERSION, "1")
    yield made
    made.stop()


def _last(run):
    row = _rows(run)[-1]
    return f"{row['id']}:{row['current_hash']}"


def _all_answers(ledger, run, dbname):
    """(primary violations, customer's walk, auditor's verdict, {row id: judged})."""
    rows, keys = _rows(run), att.attestation_keyset()
    conn = psycopg2.connect(**{**PG_CONFIG, "dbname": dbname})
    judged = RowJudge(keys).judge(conn.cursor(), [r["id"] for r in rows])
    conn.close()
    return (ledger.verify_chain(mode="full")["violations"], tc.verify_rows(rows, keys, whole=True),
            {row_id: answer for row_id, (answer, _) in judged.items()})


def _clean(ledger, run, dbname):
    primary, customer, judged = _all_answers(ledger, run, dbname)
    assert primary == [] and customer is None, (primary, customer)
    assert set(judged.values()) == {COUNTED}


def test_a_new_key_takes_over_and_the_old_rows_still_count(world, harness, box):  # noqa: F811
    open_ledger, run, _ = world
    started = harness()
    _decide(started, "S-1")
    box.change("--name", "row", "--to", "row-2")
    _decide(started, "S-2")
    decisions = [r for r in _rows(run) if r["record_kind"] == "governance_decision"]
    assert [r["authorized_by_sig"].split(".")[1] for r in decisions] == ["row-1", "row-2"]
    _clean(started.ledger, run, open_ledger.dbname)


def test_it_may_be_run_again_and_finishes_what_was_cut_short(box):
    """Stopped after the registry was published and before SIGNET was told."""
    before = box.config.read_text()
    box.change("--name", "row", "--to", "row-2")
    told, registry = box.config.read_text(), box.registry.read_bytes()
    box.config.write_text(before)
    box.change("--name", "row", "--to", "row-2")
    assert box.config.read_text() == told and box.registry.read_bytes() == registry


def test_every_key_can_be_made_anew_when_all_are_lost(world, harness, box):  # noqa: F811
    """The root key and the config, which holds no secret, are left."""
    started = harness()
    _decide(started, "S-1")
    for name in ("row", "person", "head", "log"):
        (box.keys / f"{name}-1.key").unlink()
    for name in ("row", "person", "head", "log"):
        signet_keys.main(["--name", name, "--to", f"{name}-9", "--home", str(box.root), "--registry",
                          str(box.registry), "--root-dir", str(box.keys), "--root-key-id", "root.1"])
    box.stop()
    box.start()
    _decide(started, "S-2")
    _clean(started.ledger, world[1], world[0].dbname)


@pytest.mark.parametrize("args,why", [
    (("--name", "row", "--to", "row-1"), "in use already"),
    (("--name", "row", "--to", "head-1"), "one key for one purpose"),
    (("--name", "row", "--to", "row-1", "--old", "head-1", "--revoke-old", "--nothing-counts"), "in use already")])
def test_it_refuses_and_changes_nothing(box, capsys, args, why):
    before = box.config.read_bytes(), box.registry.read_bytes()
    box.change(*args, expect=1)
    assert why in json.loads(capsys.readouterr().out)["reason"]
    assert (box.config.read_bytes(), box.registry.read_bytes()) == before


@pytest.mark.parametrize("args", [
    ("--name", "row", "--to", "row-2", "--revoke-old"),
    ("--name", "row", "--to", "row-2", "--nothing-counts"),
    ("--name", "row", "--to", "row-2", "--revoke-old", "--held-until", "7:abc"),
    ("--name", "log", "--to", "log-2", "--revoke-old", "--held-until", "7:" + "a" * 64),
    ("--name", "head", "--to", "head-2", "--revoke-old", "--held-until", "7:" + "a" * 64)])
def test_a_cancelled_key_has_to_say_what_still_counts(box, args):
    with pytest.raises(SystemExit) as caught:
        signet_keys.main([*args, "--home", str(box.root), "--registry", str(box.registry), "--root-dir",
                          str(box.keys)])
    assert caught.value.code == 2


def _forged(box, run, previous_hash=None):
    """A decision the thief makes up and signs with the stolen key."""
    rows = _rows(run)
    row = dict(next(r for r in rows if r["record_kind"] == "governance_decision"))
    row["input_data"] = {**row["input_data"], "episode_id": "FORGED"}
    row["subject_digest"] = subject_digest(row["input_data"])
    return _resign(box, {**row, "previous_hash": previous_hash or rows[-1]["current_hash"]})


def _resign(box, row, key_id="row-1"):
    signet = att.attestation_keyset().signet
    data = att.signet_row_payload(signet.label_of(row["record_kind"]), row["authorized_by"], row["previous_hash"],
                                  row["record_kind"], tc.content_prehash_of(row))
    raw = load(box.keys, key_id).sign(data)
    row = {**row, "authorized_by_sig": "abv4." + sa.encode_signature(key_id.encode() + b":" + raw)}
    return {**row, "current_hash": tc.recompute_current_hash(row)}


def test_after_a_theft_the_honest_rows_count_and_the_later_ones_do_not(world, harness, box):  # noqa: F811
    open_ledger, run, _ = world
    started = harness()
    _decide(started, "S-1")
    until = _last(run)
    box.change("--name", "row", "--to", "row-2", "--revoke-old", "--held-until", until)
    _clean(started.ledger, run, open_ledger.dbname)
    _decide(started, "S-2")
    _clean(started.ledger, run, open_ledger.dbname)

    _insert(run, _forged(box, run))
    forged = _rows(run)[-1]["id"]
    primary, customer, judged = _all_answers(started.ledger, run, open_ledger.dbname)
    assert any(v.startswith(f"Entry {forged}:") and "revoked after row" in v for v in primary), primary
    assert customer[0] == forged and judged.pop(forged) != COUNTED
    assert set(judged.values()) == {COUNTED}


def test_nothing_counts_when_that_is_what_was_said(world, harness, box):  # noqa: F811
    started = harness()
    _decide(started, "S-1")
    box.change("--name", "row", "--to", "row-2", "--revoke-old", "--nothing-counts")
    primary, customer, judged = _all_answers(started.ledger, world[1], world[0].dbname)
    assert primary and customer and COUNTED not in {
        judged[r["id"]] for r in _rows(world[1]) if r["authorized_by_sig"]}


def test_a_thief_with_the_database_cannot_write_the_old_stretch_again(world, harness, box):  # noqa: F811
    """The key signs, the owner's login lifts the locks, every hash is made anew. Only the hash in the registry,
    which the root key signed, is out of reach."""
    open_ledger, run, _ = world
    started = harness()
    _decide(started, "S-1")
    until = _last(run)
    box.change("--name", "row", "--to", "row-2", "--revoke-old", "--held-until", until)
    rows = _rows(run)
    at = next(i for i, r in enumerate(rows) if r["record_kind"] == "governance_decision")
    again, prev = [], rows[at]["previous_hash"]
    for i, row in enumerate(rows[at:]):
        row = {**row, "previous_hash": prev}
        if i == 0:
            row["action_type"] = "rewritten"
        row = _resign(box, row) if row["authorized_by_sig"] else {
            **row, "current_hash": tc.recompute_current_hash(row)}
        again.append(row)
        prev = row["current_hash"]
    false = rows[:at] + again
    keys = att.attestation_keyset()
    assert all(tc.deep_verify_row(r, keys)[0] for r in false), "each row, by itself, is good"
    row_id, kind, why = tc.verify_rows(false, keys)
    assert (row_id, kind) == (int(until.split(":")[0]), tc.VIOLATION_TAMPERED) and "was revoked on" in why
    assert tc.verify_rows(rows[:-1], keys) is None, "a copy still growing is not accused"
    assert tc.verify_rows(rows[:-1], keys, whole=True)[1] == tc.VIOLATION_TRUNCATED

    for row in again:
        _overwrite(run, row)
    primary, _, judged = _all_answers(started.ledger, run, open_ledger.dbname)
    assert any("was revoked on" in v for v in primary)
    assert all(judged[r["id"]] != COUNTED for r in again)


def _overwrite(run, row):
    run("ALTER TABLE ledger_entries DISABLE TRIGGER ALL; UPDATE ledger_entries SET action_type = %s, "
        "previous_hash = %s, current_hash = %s, authorized_by_sig = %s WHERE id = %s; "
        "ALTER TABLE ledger_entries ENABLE TRIGGER ALL",
        row["action_type"], row["previous_hash"], row["current_hash"], row["authorized_by_sig"], row["id"])


def test_a_row_slipped_in_before_the_cut_is_not_acted_on(world, harness, box):  # noqa: F811
    """Ids have gaps. The link guard refuses it; with the guard off, the judge still asks for its place."""
    open_ledger, run, _ = world
    started = harness()
    _decide(started, "S-1")
    run("SELECT nextval(pg_get_serial_sequence('ledger_entries', 'id'))")
    gap = _rows(run)[-1]["id"] + 1
    _decide(started, "S-2")
    until = _last(run)
    box.change("--name", "row", "--to", "row-2", "--revoke-old", "--held-until", until)
    _clean(started.ledger, run, open_ledger.dbname)
    before = [r for r in _rows(run) if r["id"] < gap][-1]
    false = {**_forged(box, run, before["current_hash"]), "id": gap}
    columns = [c for c in tc.SHIPPED_COLUMNS if c != "timestamp"]
    insert = f"INSERT INTO ledger_entries ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})"
    values = [json.dumps(false[c]) if isinstance(false[c], (dict, list)) else false[c] for c in columns]
    with pytest.raises(psycopg2.Error, match="does not link to the newest row"):
        run(insert, *values)
    run("ALTER TABLE ledger_entries DISABLE TRIGGER ALL")
    run(insert, *values)
    primary, customer, judged = _all_answers(started.ledger, run, open_ledger.dbname)
    assert judged[gap] == NOT_OURS and primary and customer


def test_an_old_checker_believes_nothing_a_revoked_key_signed(world, harness, box):  # noqa: F811
    """One that does not know about a cut sees only "revoked", which is the safe way to be out of date."""
    started = harness()
    _decide(started, "S-1")
    box.change("--name", "row", "--to", "row-2", "--revoke-old", "--held-until", _last(world[1]))
    signet = att.attestation_keyset().signet
    signet.held_until.clear()
    try:
        assert tc.verify_rows(_rows(world[1]), att.KeySet(None, signet=signet)) is not None
    finally:
        sa._cache.clear()


def test_a_cut_on_a_key_that_is_not_revoked_or_badly_written_is_no_cut(box):
    registry = att.attestation_keyset().signet.registry
    for purposes in ({sa.CUT_PURPOSE + "row-1": sa.cut_label("row-1", 5, "a" * 64)},
                     {sa.CUT_PURPOSE + "nobody": sa.cut_label("nobody", 5, "a" * 64)}):
        fake = type(registry)(registry.version, {**registry.purposes, **purposes}, registry.keys, registry.approvals)
        assert sa._cuts(fake) == {}
    box.change("--name", "row", "--to", "row-2", "--revoke-old", "--nothing-counts")
    registry = att.attestation_keyset().signet.registry
    for label in (sa.cut_label("row-2", 5, "a" * 64), b"sentinel-key-held-until/1 row-1 05 " + b"a" * 64 + b"\n",
                  sa.cut_label("row-1", 5, "a" * 64)[:-1] + b" \n"):
        fake = type(registry)(registry.version, {**registry.purposes, sa.CUT_PURPOSE + "row-1": label},
                              registry.keys, registry.approvals)
        assert sa._cuts(fake) == {}, label


def test_a_stolen_source_key_is_cut_the_same_way(place, monkeypatch):  # noqa: F811
    place.ledger.record_floor_policy("source", "enforced", "Dana")
    assert place.process_call(place.sources.signed(_case("C-1")))["error"] is None
    place.sources.revoke("bank-1", "--held-until", _last(place.run))
    _clean(place.ledger, place.run, place.dbname)
    late = place.process_call(place.sources.signed(_case("C-2")))
    assert late["error"] == "source_refused" and "revoked after row" in late["detail"]
    place.sources.register(key_id="bank-2")
    assert place.process_call(place.sources.signed(_case("C-3"), key_id="bank-2"))["error"] is None
    _clean(place.ledger, place.run, place.dbname)

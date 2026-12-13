"""The customer's key declaration, through a real twin receiver.

The unit tests (test_customer_key_declaration.py) hold the custodian's log
to declarations shaped as the receiver serves them. These run the same
check end to end: the command keeps a declaration in a real twin receiver's
custody log, the probe reads it back over the receiver's read route, and the
custodian's log is held to it. They need PostgreSQL, as every twin suite
does (the shared `setup` fixture asks for `test_ledger`).

Run: pytest Tests/test_customer_key_declaration_twin.py -q
"""
import importlib.util
import os

import twin_custody as tc
import twin_probe
from twin_custodian import OPERATOR_SECRET_ENV
from Tests.test_custodian_checkpoint_twin import CUSTODIAN, RECEIVER, setup  # noqa: F401
from Tests.test_custodian_enrollment import enroll_replica

SECRET = "custodian-operator-test-secret"


def _script():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "record_key_declaration", os.path.join(here, "scripts", "record_key_declaration.py"))
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


def _declare(s, version, authorized, retired=()):
    token, key = s["tmp"] / "ship.tok", s["tmp"] / "declaration.key"
    token.write_text("tok\n")
    key.write_text(s["decl_priv"] + "\n")
    argv = ["--receiver-url", RECEIVER, "--replica-id", s["rid"],
            "--ship-token-file", str(token), "--declaration-key-file", str(key),
            "--version", str(version)]
    argv += [a for k in authorized for a in ("--authorized", k)]
    argv += [a for k in retired for a in ("--retired", k)]
    return _script().main(argv)


def _attest(s):
    events = twin_probe.twin_custody_events(RECEIVER, s["rid"], "read-tok")
    declaration = twin_probe.assess_key_declaration(events, s["rid"], s["decl_pub"])
    return twin_probe.custodian_attestation(CUSTODIAN, s["rid"], s["log_key"],
                                            key_declaration=declaration)


def test_a_declaration_kept_by_the_command_reads_back_and_holds(setup, capsys):  # noqa: F811
    s = setup
    s["decl_priv"], s["decl_pub"] = tc.generate_signing_keypair()
    assert _declare(s, 1, [s["pub"]]) == 0
    assert twin_probe.verify_custody_log(RECEIVER, s["rid"], "read-tok")["ok"] is True
    report = _attest(s)
    assert report["findings"] == [] and report["key_declaration"]["version"] == 1
    # a malformed declaration is refused before anything is sent
    assert _declare(s, 2, [s["pub"]], retired=["not-authorized"]) == 2
    capsys.readouterr()


def test_the_operators_key_swap_is_caught_through_the_twin(setup, monkeypatch, capsys):  # noqa: F811
    s = setup
    s["decl_priv"], s["decl_pub"] = tc.generate_signing_keypair()
    assert _declare(s, 1, [s["pub"]]) == 0
    monkeypatch.setenv(OPERATOR_SECRET_ENV, SECRET)
    s["custodian"].post("/revoke-key", json={"replica_id": s["rid"], "customer_sign_pub": s["pub"]},
                        headers={"Authorization": f"Bearer {SECRET}"})
    rogue_priv, rogue_pub = tc.generate_signing_keypair()
    assert enroll_replica(s["custodian"], s["state"], s["rid"], rogue_priv, rogue_pub).status_code == 200
    # whoever holds the ship token declares the rogue key with a key of its own
    other_priv, _ = tc.generate_signing_keypair()
    twin_probe.keep_key_declaration_in_twin(
        RECEIVER, s["rid"], "tok", other_priv,
        twin_probe.key_declaration_detail(2, [s["pub"], rogue_pub]))
    report = _attest(s)
    assert report["key_declaration"]["version"] == 1 and report["key_declaration"]["ignored"]
    assert any("never declared" in f and tc.fingerprint(rogue_pub) in f
               for f in report["findings"])
    capsys.readouterr()

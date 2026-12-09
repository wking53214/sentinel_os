"""Step 88: scripts/verify_ledger.py prints the unobligated report (step 76)
as a "?" line, like the other reports, without changing the exit code.

Run: pytest Tests/test_verify_ledger_unobligated.py -q
"""
import importlib.util
import os
import sys

import governance.ledger_postgres as lp


class _Ledger:
    def __init__(self, **_):
        self.pool = self

    def closeall(self):
        pass

    def verify_chain(self, mode):
        return {"ok": True, "entries": 2, "violations": [], "unscreened": [],
                "unevidenced": [], "downgraded": [],
                "unobligated": ["Entry 2: UNOBLIGATED (owes none)"]}


def test_the_audit_prints_an_unobligated_decision(monkeypatch, capsys):
    monkeypatch.setattr(lp, "PostgreSQLLedger", _Ledger)
    monkeypatch.setenv("POSTGRES_PASSWORD", "unused-in-this-test")
    monkeypatch.setenv("ICEBERG_LEDGER_RUNTIME_PASSWORD", "unused-in-this-test")
    monkeypatch.setattr(sys, "argv", ["verify_ledger.py"])
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "scripts", "verify_ledger.py")
    spec = importlib.util.spec_from_file_location("verify_ledger_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main() == 0
    assert "  ? Entry 2: UNOBLIGATED (owes none)" in capsys.readouterr().out

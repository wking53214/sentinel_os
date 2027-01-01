"""tools/verify_receipts.py on files somebody else made: a verdict, never a traceback."""
import json

import pytest

from Tests.test_anchor_guard import _KEY, world  # noqa: F401  (fixture)
from Tests.test_signed_decisions import _decide, harness, verify_receipts  # noqa: F401  (fixture)
from governance import authorized_by_attestation as att
from scripts import export_ledger


@pytest.fixture
def files(world, harness, tmp_path, monkeypatch):  # noqa: F811
    started = harness()
    _decide(started, "S-1")
    conn = started.ledger.pool.getconn()
    export = json.loads(json.dumps(export_ledger.export_rows(conn), default=str))
    started.ledger.pool.putconn(conn)
    monkeypatch.setenv(att.ENV_KEY, _KEY)

    def check(export_text=None, **anchor):
        (tmp_path / "e.json").write_text(export_text or json.dumps(export))
        (tmp_path / "a.json").write_text(json.dumps({**json.loads(world[2].read_text()), **anchor}))
        return verify_receipts.main(["--export", str(tmp_path / "e.json"), "--anchor", str(tmp_path / "a.json"),
                                     "--trusted-fingerprints", att.key_fingerprint(_KEY.encode())])
    return export, check


@pytest.mark.parametrize("anchor", [{"entries": "many"}, {"entries": 3.9}, {"entries": None}, {"entries": True},
                                    {"hmac": "\u00e9" * 64}, {"hmac": None}])
def test_an_anchor_no_writer_makes_is_a_verdict(files, capsys, anchor):
    _, check = files
    assert check() == 0 and capsys.readouterr().out.startswith("VERIFIED")
    assert check(**anchor) == 1 and capsys.readouterr().out.startswith("TRUNCATED")


def test_an_export_that_names_a_field_twice_is_refused(files, capsys):
    """A person reads the first value and the check used the last."""
    export, check = files
    text = json.dumps(export).replace('"approved": ', '"approved": "no", "approved": ', 1)
    assert text != json.dumps(export) and check(text) == 1
    assert "twice" in capsys.readouterr().out


def test_an_id_written_as_text_is_an_id(files, capsys):
    export, check = files
    export["rows"][0]["id"] = str(export["rows"][0]["id"])
    assert check(json.dumps(export)) == 0 and capsys.readouterr().out.startswith("VERIFIED")

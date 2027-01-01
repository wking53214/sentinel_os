"""The review routes and the worker must open the same ledger. The routes passed no address, so with the database on
another machine (docker-compose.yml) they looked for it on their own."""
import human_review_ledger
from governance import ledger_postgres


def test_the_review_routes_open_the_configured_ledger(monkeypatch):
    opened = []
    monkeypatch.setattr(ledger_postgres, "PostgreSQLLedger", lambda **kw: opened.append(kw))
    for name, value in (("POSTGRES_HOST", "db"), ("POSTGRES_PORT", "6000"), ("POSTGRES_DB", "other")):
        monkeypatch.setenv(name, value)
    human_review_ledger.get_human_review_ledger.__wrapped__()
    for name in ("POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_DB"):
        monkeypatch.delenv(name)
    human_review_ledger.get_human_review_ledger.__wrapped__()
    assert opened == [{"host": "db", "port": 6000, "dbname": "other"},
                      {"host": "localhost", "port": 5432, "dbname": "iceberg"}]

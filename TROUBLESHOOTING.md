# Troubleshooting Guide

Common problems getting the Sentinel OS kernel and its test suite running, and
how to fix them.

> The authoritative, always-current setup is [`.github/workflows/tests.yml`](.github/workflows/tests.yml):
> it installs PostgreSQL and Redis, provisions the `iceberg` role/database and
> the twin OS identities, generates a TLS cert, and runs the suite. If a recipe
> here disagrees with that file, that file is right.
>
> The standalone IVR simulator (`iceberg_complete_simulator.py`) and its
> `Domain/` `Sim/` `Engines/` `Model/` `observe/` tree moved to the
> [GSA-815](https://github.com/wking53214/GSA-815) repo. Simulator recipes apply
> there, not here.

---

## Contents

1. [PostgreSQL connection issues](#postgresql-connection-issues)
2. [Python & dependency problems](#python--dependency-problems)
3. [TLS certificate issues](#tls-certificate-issues)
4. [Test failures](#test-failures)
5. [Ledger attestation and receipts](#ledger-attestation-and-receipts)
6. [Docker issues](#docker-issues)
7. [Claude API key problems](#claude-api-key-problems)
8. [Logging & debug](#logging--debug)
9. [Getting help](#getting-help)

---

## PostgreSQL connection issues

The test suite connects as the OS-mapped role `iceberg` to a database `iceberg`,
using **peer authentication** over a Unix socket. Set that up once:

```bash
sudo -u postgres psql -c "CREATE ROLE iceberg WITH LOGIN SUPERUSER PASSWORD 'iceberg';"
sudo -u postgres psql -c "CREATE DATABASE iceberg OWNER iceberg;"
```

### "could not connect to server: Connection refused"

PostgreSQL is not running.

```bash
sudo systemctl start postgresql   # Linux (systemd)
sudo service postgresql start     # Linux (dev container / WSL)
brew services start postgresql    # macOS

pg_isready                        # should print "accepting connections"
```

### "FATAL: role 'iceberg' does not exist" / "database 'iceberg' does not exist"

Run the two `CREATE` statements above. Verify:

```bash
sudo -u postgres psql -c "\du"                       # role list
sudo -u postgres psql -c "\l" | grep iceberg         # database list
```

### "FATAL: Peer authentication failed for user 'iceberg'"

You are connecting as an OS user that Postgres cannot map to the `iceberg` role.
Either run the tests as an OS user named `iceberg`, or connect over TCP with the
password instead:

```bash
psql "host=localhost user=iceberg password=iceberg dbname=iceberg" -c "SELECT 1;"
```

### "could not translate host name 'redis'/'ledger' to address"

You are running outside Docker but pointing at Docker-internal hostnames. Use
`localhost` from the host machine; the `redis` / `ledger` names only resolve
inside the compose network.

---

## Python & dependency problems

### "No module named 'cassettes'" / "No module named 'episode'"

You are running from the wrong directory. The kernel modules are imported
flat. Run from **inside `sentinel_os/`**:

```bash
cd sentinel_os
python3 -m pytest .
```

### "No module named 'conservation_kernel'"

`conservation_kernel` is a git-pinned dependency (not on PyPI). Reinstall:

```bash
pip install -r sentinel_os/requirements.txt
```

Subprocess-spawning tests (`test_sentinel_worker.py`,
`test_queue_identity_converter.py`) need it importable by a fresh interpreter,
not just on your shell's `PYTHONPATH`. A real `pip install` into the active
environment is required, a `--target` directory is not enough.

### "pip install fails" / dependency version mismatch

```bash
python3 --version            # 3.11+ (CI runs 3.12)
pip install --upgrade pip
pip install -r sentinel_os/requirements.txt

# anthropic's SDK currently needs httpx pinned below 0.28 (see the CI workflow)
pip install "httpx<0.28"
```

### "Wrong cns or dit installed"

Symptoms: `ModuleNotFoundError: No module named 'cns.DateTimeX'` when importing
`cns`, or `Tests/test_dependency_provenance.py` failing with "installed from a
package index".

Cause: `cns` and `dit` are also the names of unrelated packages on PyPI, and
both import under the same names. `requirements.txt` installs ours by GitHub
address, but a command such as `pip install -U cns`, or another project in the
same environment that asks for `cns` or `dit` by name, replaces ours with the
PyPI package.

Fix, in a virtual environment used only for this repo:

```bash
pip uninstall -y cns dit
pip install -r sentinel_os/requirements.txt
```

Keep a different environment for anything that needs the PyPI `dit` (the
information-theory package). If you are deliberately working from a local
checkout of a sibling repo, set `SENTINEL_ALLOW_LOCAL_DEPS=1` and the check
skips instead of failing.

---

## TLS certificate issues

### "FileNotFoundError: ... 'certs/cert.pem'"

The TLS-dependent tests need a local cert. `certs/` is gitignored on purpose.

```bash
mkdir -p sentinel_os/certs
openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout sentinel_os/certs/key.pem -out sentinel_os/certs/cert.pem \
  -days 1 -subj "/CN=sentinel-dev"
```

### "SSL: CERTIFICATE_VERIFY_FAILED" / expired cert

Regenerate with the command above. For a real deployment use a CA-issued
certificate and point `CERT_FILE` / `KEY_FILE` at it (see `sentinel_os/DEPLOYMENT.md`).

---

## Test failures

### Tests that `skip` with "requires PostgreSQL" / "requires Redis"

Expected when the infrastructure isn't reachable. The suite skips with a
reason rather than passing silently. Start PostgreSQL and Redis (see above), and
they run.

### `test_twin_live.py` collection errors ("FileNotFoundError")

`test_twin_live.py` needs the three twin OS identities and their peer-auth roles.
Provision them (idempotent), then run as root:

```bash
sudo sentinel_os/scripts/twin_ensure_services.sh
cd sentinel_os && sudo -E env "PATH=$PATH" python3 -m pytest test_twin_live.py -v
```

To run the rest of the suite without them: `python3 -m pytest . --ignore=test_twin_live.py`.

### A single test fails with `AssertionError`

```bash
cd sentinel_os
python3 -m pytest Tests/test_file.py::test_name -vvs --tb=long
```

### Suite is flaky under load

One wall-clock latency assertion is known to be timing-sensitive and passes in
isolation. Suites that use persistent PostgreSQL/Redis can also fail if the
daemon is reaped mid-run. Restart both and re-run.

---

## Ledger attestation and receipts

### "authorized_by attestation is enforced by default ... Refusing to start"

Since TACK Layer 5 the ledger tags every accountable claim with an HMAC under
the attestation key, and refuses to start without that key. Outside production, set one (a distinct key per
environment, never committed). In production see the next entry:

```bash
export ICEBERG_LEDGER_ATTESTATION_KEY="$(openssl rand -hex 32)"
```

On a developer's own machine, and nowhere else, enforcement can be switched
off. This prints a warning at startup naming the risk: claims are written
unsigned, no marker is appended, and a verifier cannot tell those rows from
tampered ones.

```bash
export ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE=1
```

`ICEBERG_LEDGER_REQUIRE_ATTESTATION=0` does **not** switch it off any more;
the override above is the only opt-out.

### "ICEBERG_LEDGER_ANCHOR_PATH ... not writable" / "unsigned anchor"

The head anchor is sealed after every append and its location is checked at
boot. Point the variable at a file in a directory the ledger process can
write, outside the database, and make sure the attestation key is set (the
anchor is authenticated with it). In the compose profile this is the worker's
`ledger_anchor` volume.

With `FORTRESS_ENV=production` the variable is required: unset or empty, the
ledger refuses to start with "Security Exception: a production profile
(FORTRESS_ENV=production) requires ICEBERG_LEDGER_ANCHOR_PATH".

### "The ledger does not match its head anchor"

The rows the anchor sealed are not in the database any more, or the anchor
file is missing or does not verify. The writer stops with `LedgerAnchorError`
and does not start again; the anchor is left as it was. A row being written at
that moment is saved, and the message names it. Treat it as an incident: keep
the writers stopped, copy the anchor file and follow section 12 of the
operations runbook (`docs/pass3/`). Innocent causes are possible: a
development database that was dropped while its anchor file stayed, a restore
from an older backup, and a key rotation that did not keep the old key in
`ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS` (add it back). Moving or deleting
the anchor file does not clear it when the ledger holds rows. The way on, and
the command that records who accepted the ledger and why, is in
`sentinel_os/DEPLOYMENT.md`, "When the ledger and its anchor disagree".

### The test suite and the key

`sentinel_os/conftest.py` sets a test-only attestation key when none is
configured, so the suite runs enforced. Tests that exercise the unenforced
path set the dev override themselves.

### Verifying a ledger offline

Export the rows, then verify the export against the anchor with the key and
its fingerprint. The command opens no database connection and exits zero
only on `VERIFIED`; otherwise it names one of `TAMPERED`, `TRANSPLANTED`,
`SEED_FORGED`, `TRUNCATED`, `UNATTESTED` with the first failing row.

```bash
python3 sentinel_os/scripts/export_ledger.py --out ledger-export.json
python3 tools/verify_receipts.py --export ledger-export.json \
    --anchor /path/to/ledger.anchor \
    --trusted-fingerprints <keyfp> --key-file /path/to/keys.txt
```

---

## Docker issues

The governed lane is `docker compose up -d` from `sentinel_os/`. It starts five
services: `ledger` (PostgreSQL), `redis`, `ingress` (`api_server_v2.py`, port
**8000**), `signet` (the signer), and `worker`.

### "ICEBERG_API_KEYS ... before starting the governed lane"

The `ingress` service publishes port 8000 to the host, so it requires API keys :
`docker compose up` stops before starting anything if they're unset:

```bash
export ICEBERG_API_KEYS="yourkey:yourname"
docker compose up -d
```

### "set POSTGRES_PASSWORD" or "set ICEBERG_LEDGER_RUNTIME_PASSWORD"

Neither password has a default. `docker compose up` needs both (the ledger
database, and the restricted role the worker connects as), and the worker
needs the two settings `signet-setup` prints:

```bash
export POSTGRES_PASSWORD="choose-one"
export ICEBERG_LEDGER_RUNTIME_PASSWORD="choose-another"
docker compose run --rm signet-setup --ledger <name>   # once; then set what it prints
docker compose run --rm ledger-bootstrap   # once
docker compose up -d
```

`scripts/ledger_backup_verify.sh` needs both too. `scripts/verify_ledger.py`
needs only the second. See `sentinel_os/.env.example`.

### "signs its ledger through SIGNET and no other way", or "ICEBERG_LEDGER_SIGNET_REGISTRY and ICEBERG_LEDGER_SIGNET_ROOT_KEY go together"

Production does not start on a shared key. Run `signet-setup` once and put the
two settings it prints in `.env`. See "Signing through SIGNET" in
`sentinel_os/DEPLOYMENT.md`.

### "dependency failed to start: container sentinel-signet is unhealthy"

`docker compose logs signet` says why. "SIGNET is not set up" means that
`signet-setup` was never run. Jobs the ingress took meanwhile wait in the queue.

### The worker keeps restarting: "nobody has required that on this ledger yet"

In production only cases signed by the system they come from are recorded, and the worker waits until a person has required it.
Register that system and record the floor: [Who may say what a case is](sentinel_os/DEPLOYMENT.md#who-may-say-what-a-case-is).
The worker then starts by itself.

### The worker stops with "is not ready for the runtime account" or "Cannot connect to the ledger as the runtime account"

Nobody has set this database up for this version, or the runtime password
changed. The worker cannot fix it: it does not hold the owner login. Run
`docker compose run --rm ledger-bootstrap`, then start the worker. See
"Provisioning the ledger database" in `sentinel_os/DEPLOYMENT.md`.

### The worker stops with "does not accept the database owner login"

`POSTGRES_PASSWORD` is set in the worker's environment. Take it out; only the
database container and the bootstrap use it.

### "Cannot connect to Docker daemon"

```bash
sudo systemctl start docker      # Linux
open -a Docker                   # macOS
```

### "docker-compose: command not found"

Use the v2 subcommand: `docker compose` (space, not hyphen).

### "port 5432 is already allocated"

A host PostgreSQL is using the port. Either stop it (`sudo systemctl stop
postgresql`) or remap the `ledger` service's published port in
`docker-compose.yml`.

### A service won't start

```bash
docker compose logs ledger       # or redis / ingress / signet / worker
docker compose down -v           # -v also drops the volumes, SIGNET's keys with them: never on a ledger you keep
docker compose up -d
```

### Health check

```bash
curl -fs http://localhost:8000/health
```

---

## Claude API key problems

The Claude governor class is imported from `claude_governance_api`, which is not
in this repo (it lives in the [GSA-815](https://github.com/wking53214/GSA-815)
repo). This kernel does read `CLAUDE_API_KEY`: the sentinel worker and the
recommendation-impact runner pass it to that class. If you are running the IVR
application layer and its governor calls fail:

- A missing or invalid key makes the governor **fail closed**: it returns
  `approved=false`, `risk_level=critical`. That is the designed behaviour
  (documented in GSA-815; not verified in this repo), not a bug to route around.
- Check the key format (`sk-ant-...`) and that outbound HTTPS to
  `api.anthropic.com` works.

---

## Logging & debug

```bash
export LOG_LEVEL=DEBUG
python3 -m pytest Tests/test_file.py::test_name -vvs   # -s shows log output
```

The ledger is in PostgreSQL, not a log file. Inspect it directly:

```bash
psql "host=localhost user=iceberg password=iceberg dbname=iceberg" \
  -c "SELECT id, action_type, created_at FROM ledger_entries ORDER BY id DESC LIMIT 10;"
```

---

## Getting help

1. Search the [issues](https://github.com/wking53214/sentinel_os/issues).
2. Check [`README.md`](README.md) (overview) and
   [`sentinel_os/DEPLOYMENT.md`](sentinel_os/DEPLOYMENT.md) (env vars, TLS, ports).
3. Open an issue with: the problem, steps to reproduce, the full traceback, and
   your environment (OS, Python version, `main` commit).

### Debugging commands

```bash
uname -a && python3 --version && pip list
pg_isready && redis-cli ping
psql "host=localhost user=iceberg password=iceberg dbname=iceberg" -c "SELECT version();"
docker compose ps
```

#!/usr/bin/env bash
# Back up the governance ledger, then prove the backup restores AND that the
# hash chain survives the round trip. A backup you have not restored and
# verified is not a backup.
#
#   scripts/ledger_backup_verify.sh [OUTFILE]
#
# OUTFILE defaults to ledger-<UTC-timestamp>.dump (custom pg_dump format).
# Reads POSTGRES_HOST/PORT/DB/USER (defaults localhost:5432 iceberg/iceberg)
# and POSTGRES_PASSWORD (the owner's: required, no default), so run it where backups are made,
# never in the writer. The copy is restored without grants; scripts/bootstrap_ledger.py gives the
# restricted account its access there, and scripts/verify_ledger.py then reads it as that account.
# Both need ICEBERG_LEDGER_RUNTIME_PASSWORD (required, no default: the live value, because the
# account belongs to the whole server). Both passwords are checked up front. Needs pg_dump / pg_restore / createdb /
# dropdb on PATH and CREATEDB on the connecting role. The throwaway verify database is
# always dropped, success or failure.
set -euo pipefail

HOST="${POSTGRES_HOST:-localhost}"
PORT="${POSTGRES_PORT:-5432}"
DB="${POSTGRES_DB:-iceberg}"
USER="${POSTGRES_USER:-iceberg}"
export PGPASSWORD="${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is not set}"
: "${ICEBERG_LEDGER_RUNTIME_PASSWORD:?ICEBERG_LEDGER_RUNTIME_PASSWORD is not set (verify_ledger.py needs it)}"
OUT="${1:-ledger-$(date -u +%Y%m%dT%H%M%SZ).dump}"
VERIFY_DB="ledger_verify_$$"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Everything the owner login does runs without a way to sign in its environment.
NO_KEY=(env -u ICEBERG_LEDGER_SIGNET_SOCKET)
for name in $(compgen -e ICEBERG_LEDGER_ATTESTATION_KEY || true); do NO_KEY+=(-u "$name"); done

cleanup() { "${NO_KEY[@]}" dropdb -h "$HOST" -p "$PORT" -U "$USER" --if-exists "$VERIFY_DB" >/dev/null 2>&1 || true; }
trap cleanup EXIT

echo "[1/3] pg_dump ${USER}@${HOST}:${PORT}/${DB}  ->  ${OUT}"
"${NO_KEY[@]}" pg_dump -h "$HOST" -p "$PORT" -U "$USER" -Fc --no-owner --no-privileges "$DB" -f "$OUT"
echo "      $(du -h "$OUT" | cut -f1)"

echo "[2/3] restore into a throwaway database (${VERIFY_DB})"
"${NO_KEY[@]}" createdb -h "$HOST" -p "$PORT" -U "$USER" "$VERIFY_DB"
"${NO_KEY[@]}" pg_restore -h "$HOST" -p "$PORT" -U "$USER" -d "$VERIFY_DB" --no-owner --no-privileges "$OUT" \
  || echo "      (pg_restore reported non-fatal warnings -- verify_chain below is the real check)"

echo "[3/3] verify_chain() on the restored copy"
export ICEBERG_LEDGER_RUNTIME_USER="${ICEBERG_LEDGER_RUNTIME_USER:-ledger_reader}"
ready="$("${NO_KEY[@]}" \
  POSTGRES_DB="$VERIFY_DB" python3 "${HERE}/bootstrap_ledger.py")" || { echo "$ready"; exit 1; }
env -u POSTGRES_PASSWORD -u PGPASSWORD \
  POSTGRES_DB="$VERIFY_DB" python3 "${HERE}/verify_ledger.py"

echo
echo "OK -- ${OUT} restores and its hash chain verifies clean."
echo "Note: a clean verify_chain() here does NOT prove the source was never"
echo "tampered before the dump -- that is what the independently-held twin is"
echo "for. See AUDIT_PLAYBOOK.md."

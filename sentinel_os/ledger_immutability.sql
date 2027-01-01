-- ============================================================================
-- Ledger Immutability Protection: Append-Only, Tamper-Evident Ledger
-- ============================================================================
-- Start-up compares the four function bodies below, character for character,
-- with what the database holds, and refuses to start on a difference. To change
-- one, apply this file to each database as the table owner before the new code
-- starts.

-- Block UPDATE operations on ledger_entries
-- Rationale: A tamper-evident ledger must be append-only. Allowing updates
-- defeats the hash chain and makes verification meaningless.
CREATE OR REPLACE FUNCTION block_ledger_update()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'ledger_entries is append-only: UPDATE not permitted on row id=%', OLD.id;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS prevent_ledger_update ON ledger_entries;
CREATE TRIGGER prevent_ledger_update
BEFORE UPDATE ON ledger_entries
FOR EACH ROW
EXECUTE FUNCTION block_ledger_update();


-- Block DELETE operations on ledger_entries
-- Rationale: A tamper-evident ledger must be immutable. Deletes erase audit
-- history and break the hash chain. All decisions (approvals and rejections)
-- must remain in the record forever.
CREATE OR REPLACE FUNCTION block_ledger_delete()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'ledger_entries is immutable: DELETE not permitted on row id=%', OLD.id;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS prevent_ledger_delete ON ledger_entries;
CREATE TRIGGER prevent_ledger_delete
BEFORE DELETE ON ledger_entries
FOR EACH ROW
EXECUTE FUNCTION block_ledger_delete();


-- Block TRUNCATE on ledger_entries
-- Rationale: row-level BEFORE DELETE/UPDATE triggers above do NOT fire on
-- TRUNCATE (Postgres fires TRUNCATE triggers separately, statement-level
-- only). Without this, TRUNCATE ledger_entries; empties the entire
-- tamper-evident audit trail in one statement, bypassing both triggers
-- above entirely -- confirmed live: it succeeded even with both row
-- triggers installed and even as a non-owner role, because TRUNCATE only
-- requires TRUNCATE privilege on the table, not row-trigger permission.
CREATE OR REPLACE FUNCTION block_ledger_truncate()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'ledger_entries is append-only: TRUNCATE not permitted';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS prevent_ledger_truncate ON ledger_entries;
CREATE TRIGGER prevent_ledger_truncate
BEFORE TRUNCATE ON ledger_entries
FOR EACH STATEMENT
EXECUTE FUNCTION block_ledger_truncate();


-- Refuse a row that does not link to the newest row
-- Rationale: an account that may add rows could leave one uncommitted, or with
-- any link it liked, and the honest row after it was then out of place for good.
-- The lock is the one every writer takes, so a writer waits for an open insert
-- and then links to it. The number is compared because it is drawn before the
-- lock is held. Any isolation level but the default would compare with the
-- newest row of some time ago. A row with no hash could not be linked to.
-- The search path is fixed, or a session could give the name "text" another
-- meaning and have both links cut short before they are compared.
-- Whether current_hash is the hash of the content is not checked here:
-- verify_chain reports a row where it is not.
CREATE OR REPLACE FUNCTION check_ledger_link()
RETURNS TRIGGER AS $$
DECLARE
    newest_id BIGINT := 0;
    newest_hash TEXT := 'genesis';
    newest RECORD;
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('ledger_entries'));
    IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'ledger_entries takes rows at isolation level read committed only';
    END IF;
    SELECT id, current_hash INTO newest FROM public.ledger_entries ORDER BY id DESC LIMIT 1;
    IF FOUND THEN
        newest_id := newest.id;
        newest_hash := newest.current_hash;
    END IF;
    IF NEW.current_hash IS NULL OR NEW.id <= newest_id
            OR NEW.previous_hash IS DISTINCT FROM newest_hash THEN
        RAISE EXCEPTION 'ledger_entries: the row does not link to the newest row (id=%)', newest_id;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp;

DROP TRIGGER IF EXISTS check_ledger_link ON ledger_entries;
CREATE TRIGGER check_ledger_link
BEFORE INSERT ON ledger_entries
FOR EACH ROW
EXECUTE FUNCTION check_ledger_link();


-- ============================================================================
-- Optional: Create a non-superuser role for the application
-- ============================================================================
-- This provides defense-in-depth: even if someone tries to run UPDATE/DELETE
-- via the app connection, the role lacks the permission AND the triggers
-- will also block it.
--
-- To use this, update the app to connect as 'ledger_reader' instead of 'iceberg'.
-- Then the app cannot UPDATE/DELETE even if a developer tries to, and cannot
-- escape to superuser operations.

-- Create the read-only ledger role (if it doesn't exist)
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ledger_reader') THEN
    CREATE ROLE ledger_reader WITH LOGIN;
  END IF;
END
$$;

-- Grant minimal permissions: SELECT and INSERT only
GRANT USAGE ON SCHEMA public TO ledger_reader;
GRANT SELECT ON ledger_entries TO ledger_reader;
-- INSERT on every column except id and timestamp: the database fills both. An
-- account that could choose a number could add a row in front of rows already
-- there, and the rules that hold "from this row forward" would take it for an
-- old one. One that could choose a time could store a date Python cannot read,
-- and no program could read that row's kind of record again.
REVOKE INSERT ON ledger_entries FROM ledger_reader;
DO $$
BEGIN
  EXECUTE (
    SELECT format('GRANT INSERT (%s) ON public.ledger_entries TO ledger_reader',
                  string_agg(quote_ident(attname), ', ' ORDER BY attnum))
    FROM pg_attribute
    WHERE attrelid = 'public.ledger_entries'::regclass
      AND attnum > 0 AND NOT attisdropped AND attname NOT IN ('id', 'timestamp'));
END
$$;
GRANT USAGE, SELECT ON SEQUENCE ledger_entries_id_seq TO ledger_reader;

-- Explicitly deny UPDATE and DELETE (defense-in-depth)
REVOKE UPDATE, DELETE, TRUNCATE ON ledger_entries FROM ledger_reader;
REVOKE ALL ON SEQUENCE ledger_entries_id_seq FROM ledger_reader;
GRANT USAGE, SELECT ON SEQUENCE ledger_entries_id_seq TO ledger_reader;

-- ============================================================================
-- Setting the ledger_reader password
-- ============================================================================
-- CREATE ROLE above intentionally does not set a password inline (don't want
-- a credential baked into a file that gets committed to version control).
-- Set it out-of-band after applying this file, from the same
-- ICEBERG_LEDGER_RUNTIME_PASSWORD value the app reads at startup:
--
--     python3 set_ledger_reader_password.py
--
-- (reads ICEBERG_LEDGER_RUNTIME_PASSWORD from the environment, connects as
-- the schema-owning superuser, and issues ALTER ROLE ledger_reader WITH
-- PASSWORD ...). Re-run it any time the password rotates.

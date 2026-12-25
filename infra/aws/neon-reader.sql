-- Read-only login archi_move_reader, for copying our two databases from Neon to AWS.
-- Neon > the production project > SQL Editor, signed in as the owner of the tables. Running any part twice changes nothing.
--   In user_data:   A, B and C.
--   In archi_data:  B and C. If archi_data is in another Neon project: A, B and C there too.
-- Then: Roles > archi_move_reader > Reset password, and paste the new password into the AWS secret archi/neon-reader.

-- A. The login. Its first password is random, is shown to nobody and is replaced by "Reset password".
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'archi_move_reader') THEN
        EXECUTE format('CREATE ROLE archi_move_reader LOGIN PASSWORD %L',
                       gen_random_uuid()::text || upper(gen_random_uuid()::text) || '+Aa1');
    END IF;
END $$;

-- B. May read every table and sequence that this database has now. Nothing that is made later, and no writing.
DO $$
DECLARE
    thing text;
BEGIN
    FOR thing IN
        SELECT format('CONNECT ON DATABASE %I', current_database())
        UNION ALL SELECT format('USAGE ON SCHEMA %I', nspname) FROM pg_namespace WHERE nspname !~ '^pg_|^information_schema$'
        UNION ALL SELECT format('SELECT ON %s %I.%I', CASE relkind WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END, nspname, relname)
            FROM pg_class c JOIN pg_namespace n ON n.oid = relnamespace
            WHERE relkind IN ('r', 'p', 'v', 'm', 'f', 'S') AND nspname !~ '^pg_|^information_schema$'
    LOOP
        BEGIN
            EXECUTE format('GRANT %s TO archi_move_reader', thing);
        EXCEPTION WHEN insufficient_privilege THEN
            NULL;   -- belongs to someone else: C names it
        END;
    END LOOP;
END $$;

-- C. Must answer one line that begins with "ok". Any other line names what archi_move_reader cannot read, or could change.
WITH things AS (
    SELECT format('%I.%I', nspname, relname) AS name, pg_get_userbyid(relowner) AS owner, relrowsecurity,
           relkind = 'S' AS is_sequence, c.oid, has_schema_privilege('archi_move_reader', n.oid, 'USAGE') AS enters
    FROM pg_class c JOIN pg_namespace n ON n.oid = relnamespace
    WHERE relkind IN ('r', 'p', 'm', 'f', 'S') AND nspname !~ '^pg_|^information_schema$'
), problems AS (
    SELECT 'NOT READABLE: ' || name || ', owned by ' || owner AS line FROM things WHERE NOT enters OR NOT
        CASE WHEN is_sequence THEN has_sequence_privilege('archi_move_reader', oid, 'SELECT')
             ELSE has_table_privilege('archi_move_reader', oid, 'SELECT') END
    UNION ALL SELECT 'ROWS MAY BE HIDDEN by row security: ' || name FROM things WHERE relrowsecurity
    UNION ALL SELECT 'COULD BE CHANGED by archi_move_reader: ' || name FROM things WHERE NOT is_sequence
        AND has_table_privilege('archi_move_reader', oid, 'INSERT, UPDATE, DELETE, TRUNCATE')
)
SELECT line FROM problems
UNION ALL
SELECT format('ok: archi_move_reader reads all %s tables and sequences of %s', count(*), current_database())
    FROM things HAVING NOT EXISTS (SELECT FROM problems);

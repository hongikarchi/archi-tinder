"""Read-only size / extension / connection report for one PostgreSQL database.

Usage (from backend/, with its venv):
    python ../docs/research/2026-12-aws-move/measure_db.py DB_
    python ../docs/research/2026-12-aws-move/measure_db.py BUILDINGS_DB_

The argument is the prefix of the HOST/PORT/NAME/USER/PASSWORD/SSLMODE variables.
Exported variables win; missing ones come from ./.env. The session is forced
read-only and no host, user or password is ever printed (errors show the
exception class only, because psycopg messages contain the host).
"""
import os
import sys

import psycopg
from dotenv import load_dotenv

QUERIES = [
    ('version / limits', """
        SELECT current_setting('server_version') AS version,
               current_setting('max_connections') AS max_connections,
               current_setting('shared_buffers') AS shared_buffers,
               current_setting('transaction_read_only') AS session_read_only,
               pg_size_pretty(pg_database_size(current_database())) AS db_size,
               pg_database_size(current_database()) AS db_bytes"""),
    ('role is read-only?', """
        SELECT rolsuper, rolcreatedb, rolcreaterole,
               (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                 WHERE c.relkind = 'r' AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                   AND has_table_privilege(c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE')) AS writable_tables
          FROM pg_roles WHERE rolname = current_user"""),
    ('extensions', 'SELECT extname, extversion FROM pg_extension ORDER BY 1'),
    ('tables (estimated rows)', """
        SELECT n.nspname || '.' || c.relname AS table, c.reltuples::bigint AS est_rows,
               pg_size_pretty(pg_relation_size(c.oid)) AS heap,
               pg_size_pretty(pg_table_size(c.oid) - pg_relation_size(c.oid)) AS toast_etc,
               pg_size_pretty(pg_indexes_size(c.oid)) AS indexes,
               pg_size_pretty(pg_total_relation_size(c.oid)) AS total
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE c.relkind IN ('r', 'm') AND n.nspname NOT IN ('pg_catalog', 'information_schema')
         ORDER BY pg_total_relation_size(c.oid) DESC"""),
    ('indexes >= 1 MB', """
        SELECT i.relname AS index, t.relname AS table, am.amname AS method,
               pg_size_pretty(pg_relation_size(i.oid)) AS size
          FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid
          JOIN pg_class t ON t.oid = x.indrelid JOIN pg_am am ON am.oid = i.relam
          JOIN pg_namespace n ON n.oid = t.relnamespace
         WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
           AND pg_relation_size(i.oid) >= 1048576
         ORDER BY pg_relation_size(i.oid) DESC"""),
    ('connections now (client backends, all databases)', """
        SELECT coalesce(datname, '-') AS db, coalesce(state, 'hidden') AS state, count(*)
          FROM pg_stat_activity WHERE backend_type = 'client backend' GROUP BY 1, 2 ORDER BY 3 DESC"""),
]


def show(cur, title, sql):
    print(f'\n## {title}')
    try:
        cur.execute(sql)
    except psycopg.Error as exc:
        print(f'({type(exc).__name__})')
        return
    print(' | '.join(c.name for c in cur.description))
    for row in cur.fetchall():
        print(' | '.join(str(v) for v in row))


def main(prefix):
    load_dotenv('.env')
    env = lambda key, default='': os.getenv(prefix + key, default)  # noqa: E731
    try:
        conn = psycopg.connect(
            host=env('HOST'), port=env('PORT', '5432'), dbname=env('NAME'), user=env('USER'),
            password=env('PASSWORD'), sslmode=env('SSLMODE', 'require'), connect_timeout=20,
            autocommit=True,
            options='-c default_transaction_read_only=on -c statement_timeout=120000')
    except psycopg.Error as exc:
        sys.exit(f'connect failed: {type(exc).__name__}')
    with conn, conn.cursor() as cur:
        for title, sql in QUERIES:
            show(cur, title, sql)
        print('\n## exact row counts')
        cur.execute("""SELECT quote_ident(n.nspname) || '.' || quote_ident(c.relname)
                         FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE c.relkind = 'r' AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                          AND has_table_privilege(c.oid, 'SELECT') ORDER BY 1""")
        for (table,) in cur.fetchall():
            try:
                cur.execute(f'SELECT count(*) FROM {table}')
                print(table, '|', cur.fetchone()[0])
            except psycopg.Error as exc:
                print(table, '|', type(exc).__name__)


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1] not in ('DB_', 'BUILDINGS_DB_'):
        sys.exit(__doc__)
    main(sys.argv[1])

"""Sign in as each job's login and check what it can and cannot do. Every statement is rolled back.

    python3 db_roles.py --env FILE --side TARGET              user_data and archi_data
    python3 db_roles.py --env FILE --side SOURCE --suffix _back
"""
import argparse

import psycopg2

import common

ROWS = {'SELECT', 'INSERT', 'UPDATE', 'DELETE'}
LOGINS = [   # login, its database, the one it must not enter, rights on every table, may create tables
    ('make_web', 'archi_data', 'user_data', {'SELECT'}, False),
    ('make_web_app', 'user_data', 'archi_data', ROWS, False),
    ('make_db_loader', 'archi_data', 'user_data', ROWS | {'TRUNCATE'}, True),
]
parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--side', required=True)
parser.add_argument('--suffix', default='')
args = common.start(parser)
failed = 0


def check(what, good):
    global failed
    failed += not good
    print(f'{"ok  " if good else "FAIL"} {what}')


def allowed(conn, sql):
    try:
        common.rows(conn, 'BEGIN')
        common.rows(conn, sql)
        return True
    except psycopg2.errors.InsufficientPrivilege:
        return False
    finally:
        common.rows(conn, 'ROLLBACK')


for login, own, other, rights, creates in LOGINS:
    if f'{args.side}_DB_LOGIN_PASSWORD_{login.upper()}' not in common.cfg:
        continue   # make_db_loader does not exist on the old server
    try:
        common.connect_as(args.side, other + args.suffix, login)
        check(f'{login}: refused by {other}', False)
    except psycopg2.OperationalError as error:
        two_servers = common.setting(args.side, own, 'HOST') != common.setting(args.side, other, 'HOST')   # it may be unknown there
        check(f'{login}: refused by {other}', 'permission denied for database' in str(error)
              or two_servers and 'password authentication failed' in str(error))
    conn = common.connect_as(args.side, own + args.suffix, login)
    names = [t for (t,) in common.rows(conn, "SELECT oid::regclass::text FROM pg_class WHERE relkind = 'r' "
                                             "AND relnamespace = 'public'::regnamespace")]
    for right in sorted(ROWS | {'TRUNCATE'}):
        having = common.rows(conn, "SELECT count(*) FROM unnest(%s) t WHERE has_table_privilege(t, %s)", (names, right))[0][0]
        want = len(names) if right in rights else 0
        check(f'{login}: {right} on {having} of {len(names)} tables, expected {want}', names and having == want)
    check(f'{login}: reads every table', all(allowed(conn, f'SELECT 1 FROM {t} LIMIT 1') for t in names))
    check(f'{login}: delete {"works" if "DELETE" in rights else "refused"}',
          allowed(conn, f'DELETE FROM {names[0]} WHERE false') == ('DELETE' in rights))
    check(f'{login}: create table {"works" if creates else "refused"}', allowed(conn, 'CREATE TABLE probe (i int)') == creates)
    [(strangers, total)] = common.rows(conn, """SELECT count(*) FILTER (WHERE relowner <> datdba), count(*)
        FROM pg_class JOIN pg_database ON datname = current_database() WHERE relnamespace = 'public'::regnamespace""")
    check(f'{own}: {total - strangers} of {total} tables, indexes and sequences belong to the database owner', strangers == 0)
    [(rows_later, sequences_later)] = common.rows(conn, """SELECT count(*) FILTER (WHERE defaclobjtype = 'r' AND privilege_type = ANY(%s)),
        count(*) FILTER (WHERE defaclobjtype = 'S' AND privilege_type = 'USAGE')
        FROM pg_database, pg_default_acl, aclexplode(defaclacl) WHERE datname = current_database() AND defaclrole = datdba
        AND defaclnamespace = 0 AND grantee = current_user::regrole""", (list(rights),))
    if not creates:   # whoever creates a table owns it and needs no grant
        check(f'{login}: {rows_later} of {len(rights)} rights on tables that are created later', rows_later == len(rights))
    if creates:
        check(f'{login}: may change {names[0]}', allowed(conn, f'ALTER TABLE {names[0]} ADD COLUMN probe int'))
    if login == 'make_web_app':
        [(bad, total)] = common.rows(conn, """SELECT count(*) FILTER (WHERE NOT has_sequence_privilege(oid, 'USAGE')), count(*)
            FROM pg_class WHERE relkind = 'S' AND relnamespace = 'public'::regnamespace""")
        check(f'{login}: may use {total - bad} of {total} sequences, and later ones', bad == 0 and total > 0 and sequences_later == 1)
print(f'{failed} failed')
raise SystemExit(bool(failed))

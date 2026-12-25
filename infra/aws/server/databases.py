"""The databases on RDS, as its admin, who is no superuser. Every command may be repeated.

    prepare     logins with the made passwords, both databases, empty, then the marked part of trial-init.sql. Does not ask Neon
    match DB    before the first copy: if Neon sorts texts in another way, this database is made again like that
    enter       the admin joins make_db_loader, which owns archi_data, and can work in it
    leave       and is shut out of it again
    release     both databases may be overwritten by db_copy.py again. What people wrote into them since the switch is lost then
"""
import argparse
import re
import subprocess
import sys

import psycopg2
from psycopg2.extensions import encrypt_password

sys.path.insert(0, '/aws-move')
import common  # noqa: E402

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('what', choices=['prepare', 'match', 'enter', 'leave', 'release'])
parser.add_argument('db', nargs='?')
args = common.start(parser)
admin = common.connect('TARGET', 'postgres', 'ADMIN')


def locale_of(conn, name):
    """The order of texts, and with it their indexes, depends on this."""
    return common.rows(conn, 'SELECT datlocprovider, datcollate, datctype, datlocale FROM pg_database WHERE datname = %s', (name,))


def is_live(name):
    return common.rows(admin, "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s", (name,)) == [('aws-move: live',)]


def create_database(name, owner, provider='c', collate='C.UTF-8', ctype='C.UTF-8', locale=None):   # Neon's own default
    if locale_of(admin, name):
        print(f'{name}: exists')
        return
    own = "LOCALE_PROVIDER builtin BUILTIN_LOCALE '{}' LC_COLLATE 'C' LC_CTYPE 'C'"
    if provider == 'c':
        wanted = f"LOCALE_PROVIDER libc LC_COLLATE '{collate}' LC_CTYPE '{ctype}'"
    elif provider == 'b':
        wanted = own.format(locale)
    else:
        sys.exit(f'STOPPED: {name} on Neon uses the locale provider "{provider}" ({locale}), which nothing here was tried with')
    create = f"CREATE DATABASE {name} OWNER {owner} TEMPLATE template0 ENCODING 'UTF8' "
    try:
        common.rows(admin, create + wanted)
    except psycopg2.Error as error:
        if 'locale name' not in str(error) or collate.lower().replace('-', '') != 'c.utf8':
            raise
        wanted = own.format('C.UTF-8')   # the same order, from PostgreSQL itself instead of the system's library
        common.rows(admin, create + wanted)
    print(f'{name}: made with {wanted}')


def psql(sql):
    subprocess.run(['psql', '-qX', '-v', 'ON_ERROR_STOP=1'], input=sql, text=True, check=True, env=common.pg_env('TARGET', 'user_data', 'ADMIN'))


def match(name):
    def sorts_by(provider, collate, _, locale):   # C.UTF-8 is the same order from the system's library and from PostgreSQL itself
        name = locale or collate
        return 'C.UTF-8' if name.lower().replace('-', '') == 'c.utf8' else f'{name} ({provider})'

    [neon], [here] = locale_of(common.connect('SOURCE', name), name), locale_of(admin, name)
    theirs, ours = sorts_by(*neon), sorts_by(*here)
    if theirs == ours:
        return
    if is_live(name):
        sys.exit(f'STOPPED: {name} is live and sorts by {ours}, Neon by {theirs}')
    print(f'{name}: Neon sorts by {theirs}, so it is made again')
    common.rows(admin, 'GRANT make_db_loader TO CURRENT_USER')
    common.rows(admin, f'DROP DATABASE {name} WITH (FORCE)')
    prepare({name: neon})


def prepare(locales={}):
    with open('/trial-init.sql', encoding='utf-8') as f:
        script = f.read().partition('-- From here on:')[2].partition('\n')[2]
    existing = {name for (name,) in common.rows(admin, 'SELECT rolname FROM pg_roles')}

    def login(match):   # only a verifier is sent: statements can end up in the server's log
        name = match[1]
        verifier = encrypt_password(common.cfg[f'TARGET_DB_LOGIN_PASSWORD_{name.upper()}'], name, admin, 'scram-sha-256')
        return f"{'ALTER' if name in existing else 'CREATE'} ROLE {name} LOGIN PASSWORD '{verifier}';"

    script, logins = re.subn(r"CREATE ROLE (\w+) +LOGIN PASSWORD 'local';", login, script)
    before, made, after = script.partition('CREATE DATABASE archi_data OWNER make_db_loader;')
    if logins != 3 or not made or "'local'" in script:
        sys.exit('STOPPED: trial-init.sql has changed, this script no longer understands it')
    create_database('user_data', common.cfg['TARGET_DB_ADMIN'], *locales.get('user_data', ()))
    psql(before)
    create_database('archi_data', 'make_db_loader', *locales.get('archi_data', ()))
    psql(after)
    print('logins and grants: done')


if args.what == 'prepare':
    prepare()
elif args.what == 'match':
    match(args.db)
elif args.what == 'release':
    for db in ('user_data', 'archi_data'):
        if is_live(db):
            common.rows(admin, f"COMMENT ON DATABASE {db} IS 'aws-move: copied'")
            print(f'{db}: may be overwritten')
else:
    common.rows(admin, {'enter': 'GRANT make_db_loader TO CURRENT_USER', 'leave': 'REVOKE make_db_loader FROM CURRENT_USER'}[args.what])

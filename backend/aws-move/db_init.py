"""Prepare empty databases with their logins and grants.

    python3 db_init.py --env FILE target    both databases on the target: backend/trial-init.sql, with the source's locale
    python3 db_init.py --env FILE back      way back after the switch: user_data_back and archi_data_back on the source server
"""
import argparse
import subprocess

import common

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('what', choices=['target', 'back'])
args = common.start(parser)

[(locale,)] = common.rows(common.connect('SOURCE', 'user_data'),
                          "SELECT datcollate FROM pg_database WHERE datname = 'user_data'")
as_source = f"TEMPLATE template0 ENCODING 'UTF8' LOCALE '{locale}'"

if args.what == 'target':
    with open('/trial-init.sql', encoding='utf-8') as f:
        script = f.read()
    plain = 'CREATE DATABASE archi_data OWNER make_db_loader;'
    if plain not in script:
        raise SystemExit(f'trial-init.sql has changed: "{plain}" is gone')
    script = f'CREATE DATABASE user_data {as_source};\n' + script.replace(plain, f'{plain[:-1]} {as_source};')
    with common.phase('prepare target: roles, databases, grants'):
        subprocess.run(['psql', '-qX', '-v', 'ON_ERROR_STOP=1'], input=script, text=True, check=True,
                       env=common.pg_env('TARGET', 'postgres', 'SUPER'))
else:
    with common.phase('prepare way back: databases, grants'):
        for db, login, grants in (
                ('user_data_back', 'make_web_app', ['SELECT, INSERT, UPDATE, DELETE ON TABLES', 'USAGE, SELECT ON SEQUENCES']),
                ('archi_data_back', 'make_web', ['SELECT ON TABLES'])):
            server = common.connect('SOURCE', db.removesuffix('_back'), 'ADMIN')   # next to the database it replaces
            if not common.rows(server, 'SELECT FROM pg_database WHERE datname = %s', (db,)):   # a rerun finds it
                common.rows(server, f'CREATE DATABASE {db} {as_source}')
            common.rows(server, f'REVOKE CONNECT ON DATABASE {db} FROM PUBLIC')
            common.rows(server, f"GRANT CONNECT ON DATABASE {db} TO {login}, {common.cfg['SOURCE_DB_READER']}")
            new = common.connect('SOURCE', db, 'ADMIN')
            for grant in grants:
                common.rows(new, f'ALTER DEFAULT PRIVILEGES GRANT {grant} TO {login}')
            for kind in ('TABLES', 'SEQUENCES'):
                common.rows(new, f"ALTER DEFAULT PRIVILEGES GRANT SELECT ON {kind} TO {common.cfg['SOURCE_DB_READER']}")
        common.rows(new, 'CREATE EXTENSION IF NOT EXISTS vector')

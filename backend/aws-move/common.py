"""Shared by the scripts here: settings from one explicit env file, the local-only guard, timing, connections."""
import contextlib
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

import psycopg2

# A name here says nothing about what answers: a tunnel to a real server also ends on localhost. See `reached`.
LOCAL = {'localhost', '127.0.0.1', '::1', 'source-db', 'target-db', 'source-files', 'target-files'}
WORK = '/work'
cfg = {}
reached = {}   # 'SIDE:database': what that server says about itself


def start(parser):
    """Parse the arguments, read the env file, refuse anything that is not local. Nothing has connected before this."""
    parser.add_argument('--env', required=True, metavar='FILE', help='the only place settings are read from')
    parser.add_argument('--allow-remote', action='store_true', help='allow hosts that are not on this PC (the real move)')
    args = parser.parse_args()
    for name in list(os.environ):   # libpq, rclone and AWS tools would otherwise pick these up
        if re.match('PG|DB_|BUILDINGS_DB_|DATABASE_URL|AWS_|R2_|RCLONE_', name):
            del os.environ[name]
    with open(args.env, encoding='utf-8') as f:
        cfg.update(line.rstrip('\n').split('=', 1) for line in f if '=' in line and not line.startswith('#'))
    places = []
    for side in ('SOURCE', 'TARGET'):
        url = urlsplit(cfg[f'{side}_FILES_URL'])
        places += [(side, 'database', setting(side, db, 'HOST'), setting(side, db, 'PORT')) for db in ('user_data', 'archi_data')]
        places += [(side, 'files', url.hostname, url.port)]
    for side, what, host, _ in places:
        if host not in LOCAL and not args.allow_remote:
            sys.exit(f'REFUSED: the {side} {what} host is not local. Nothing was contacted.')
    if {p[1:] for p in places if p[0] == 'SOURCE'} & {p[1:] for p in places if p[0] == 'TARGET'}:
        sys.exit('REFUSED: source and target are the same server. Nothing was contacted.')
    return args


def setting(side, db, name):
    """<side>_DB_<name>, or <side>_DB_<name>_ARCHI_DATA where archi_data (and archi_data_back) is on a server of its own."""
    return cfg.get(f"{side}_DB_{name}_{db.removesuffix('_back').upper()}", cfg[f'{side}_DB_{name}'])


def pg_env(side, db, user='READER', options=''):
    """Environment for one PostgreSQL client. READER sessions cannot write, whatever the login may do."""
    if user == 'READER':
        options += ' -c default_transaction_read_only=on'
    return {'PGHOST': setting(side, db, 'HOST'), 'PGPORT': setting(side, db, 'PORT'), 'PGDATABASE': db,
            'PGSSLMODE': cfg[f'{side}_DB_SSLMODE'], 'PGUSER': setting(side, db, user),
            'PGPASSWORD': setting(side, db, f'{user}_PASSWORD'), 'PGOPTIONS': options.strip(),
            'PATH': os.environ['PATH']}


def connect(side, db, user='READER', options=''):
    env = pg_env(side, db, user, options)
    conn = psycopg2.connect(host=env['PGHOST'], port=env['PGPORT'], dbname=db, sslmode=env['PGSSLMODE'],
                            user=env['PGUSER'], password=env['PGPASSWORD'], options=env['PGOPTIONS'])
    conn.autocommit = True
    if f'{side}:{db}' not in reached:
        [(kind, version, database)] = rows(conn, """SELECT CASE
            WHEN EXISTS (SELECT FROM pg_roles WHERE rolname = 'rds_superuser') THEN 'Amazon RDS'
            WHEN EXISTS (SELECT FROM pg_roles WHERE rolname = 'neon_superuser') THEN 'Neon' ELSE 'plain PostgreSQL' END,
            split_part(version(), ' ', 2), (SELECT oid FROM pg_database WHERE datname = current_database())""")
        try:
            [(server,)] = rows(conn, 'SELECT system_identifier FROM pg_control_system()')
        except psycopg2.errors.InsufficientPrivilege:   # a hosted server may keep this to itself
            server = env['PGHOST']
        reached[f'{side}:{db}'] = f'server {server}, database {database}'
        print(f'reached    {side}:{db}: {kind} {version}, {reached[f"{side}:{db}"]}', flush=True)
    return conn


def refuse_same(a, b):
    """Stop if two SIDE:DATABASE lead to one database. The servers are asked, because one server can have many addresses."""
    for spec in (a, b):
        connect(*spec.split(':')).close()
    if reached[a] == reached[b]:
        sys.exit(f'REFUSED: {a} and {b} are the same database: {reached[a]}')


def connect_as(side, db, login):
    """One job's own login, with its password from <side>_DB_LOGIN_PASSWORD_<LOGIN>."""
    cfg.update({f'{side}_DB_LOGIN': login, f'{side}_DB_LOGIN_PASSWORD': cfg[f'{side}_DB_LOGIN_PASSWORD_{login.upper()}']})
    return connect(side, db, 'LOGIN')


def rows(conn, sql, args=None):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall() if cur.description else cur.rowcount


def rclone(*command, **kw):
    """Run rclone with SOURCE: and TARGET: defined from the env file, and no config file."""
    env = {'PATH': os.environ['PATH'], 'HOME': '/tmp'}
    for side in ('SOURCE', 'TARGET'):
        for key, name in (('PROVIDER', 'PROVIDER'), ('ENDPOINT', 'URL'), ('REGION', 'REGION'), ('ACCESS_KEY_ID', 'KEY'),
                          ('SECRET_ACCESS_KEY', 'SECRET')):
            env[f'RCLONE_CONFIG_{side}_{key}'] = cfg[f'{side}_FILES_{name}']
        env |= {f'RCLONE_CONFIG_{side}_TYPE': 's3', f'RCLONE_CONFIG_{side}_NO_CHECK_BUCKET': 'true'}
    # Names are compared as they are: photos whose names only look alike (composed and decomposed Unicode) are two photos.
    return subprocess.run(['rclone', '--config=', '--no-unicode-normalization', *command], env=env, check=True, text=True, **kw)


@contextlib.contextmanager
def phase(name):
    """Print and record how long a step took. A step that fails is not recorded."""
    began = time.monotonic()
    yield
    line = f'{time.monotonic() - began:8.1f} s  {name}'
    print(line, flush=True)
    with open(f'{WORK}/times.txt', 'a', encoding='utf-8') as f:
        f.write(line + '\n')

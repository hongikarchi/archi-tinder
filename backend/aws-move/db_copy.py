"""Copy one database with pg_dump and pg_restore, vector indexes last. The side copied from is only read.

    python3 db_copy.py --env FILE --from SOURCE:archi_data --to TARGET:archi_data
    python3 db_copy.py --env FILE --to TARGET:archi_data --empty    way back before the switch: drop what was copied
    python3 db_copy.py --env FILE --to TARGET:user_data --open      mark as live: from now on this script refuses it

A rerun empties the destination and starts again. It refuses a destination that is live, that it did not fill itself, or that
holds a finished copy of another database; the state is kept as the comment on the destination database. To give up a finished
copy: --empty. To release a live one, so that it can be emptied or copied again: COMMENT ON DATABASE x IS 'aws-move: copied'.
"""
import argparse
import re
import shutil
import subprocess

import common

COPYING, COPIED, LIVE = 'aws-move: copying', 'aws-move: copied', 'aws-move: live'
VECTOR_MEMORY = '-c maintenance_work_mem=512MB -c max_parallel_maintenance_workers=2'

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--from', dest='origin', metavar='SIDE:DATABASE')
parser.add_argument('--to', required=True, metavar='SIDE:DATABASE')
parser.add_argument('--jobs', default='2', help='parallel jobs; the planned RDS size has 2 vCPU')
parser.add_argument('--empty', action='store_true')
parser.add_argument('--open', action='store_true')
args = common.start(parser)

side, db = args.to.split(':')
admin = common.connect(side, db, 'ADMIN')
[(owner, state)] = common.rows(admin, """SELECT pg_get_userbyid(datdba), shobj_description(oid, 'pg_database')
                                         FROM pg_database WHERE datname = current_database()""")
common.rows(admin, f'SET ROLE {owner}')
state = state or ''


def mark(text):
    common.rows(admin, f"COMMENT ON DATABASE {db} IS '{text}'")


def tables():
    return [t for (t,) in common.rows(admin, "SELECT format('%I.%I', schemaname, tablename) FROM pg_tables "
                                             "WHERE schemaname !~ '^pg_|^information_schema$'")]   # pg_temp_*: other sessions' tables


def things():
    """Other schemas as a whole; tables, functions and types in public. Not what came with an extension."""
    own = "AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.objid = x.oid AND d.deptype = 'e')"
    return [t for (t,) in common.rows(admin, f"""
        SELECT format('SCHEMA IF EXISTS %I', nspname) FROM pg_namespace x WHERE nspname !~ '^pg_|^(information_schema|public)$' {own}
        UNION ALL SELECT 'TABLE IF EXISTS ' || oid::regclass FROM pg_class x
            WHERE relkind IN ('r', 'p') AND relnamespace = 'public'::regnamespace {own}
        UNION ALL SELECT 'ROUTINE IF EXISTS ' || oid::regprocedure FROM pg_proc x WHERE pronamespace = 'public'::regnamespace {own}
        UNION ALL SELECT 'TYPE IF EXISTS ' || oid::regtype FROM pg_type x
            WHERE typtype IN ('e', 'd', 'r') AND typnamespace = 'public'::regnamespace {own}""")]


def empty():
    if state == LIVE:
        raise SystemExit(f'REFUSED: {args.to} is live')
    if things() and not state.startswith((COPYING, COPIED)):
        raise SystemExit(f'REFUSED: {args.to} has tables that this script did not put there')
    mark(COPYING)   # before the first drop: if this stops halfway, nothing says "finished"
    for thing in things():
        common.rows(admin, f'DROP {thing} CASCADE')
    left = common.rows(admin, """SELECT c.relname FROM pg_class c WHERE relnamespace = 'public'::regnamespace
        AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')""")
    if left:
        raise SystemExit(f'{args.to} is not empty after dropping its tables: {left}')


def check_vector_indexes(names):
    """Valid, and used by a nearest-neighbour query. On a tiny table the planner prefers reading it all; that is said."""
    operator = {'vector_cosine_ops': '<=>', 'vector_l2_ops': '<->', 'vector_ip_ops': '<#>'}
    for name in sorted(names):
        [(table, column, opclass, valid)] = common.rows(admin, """
            SELECT indrelid::regclass::text, a.attname, o.opcname, indisvalid AND indisready
            FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indexrelid
                 JOIN pg_opclass o ON o.oid = i.indclass[0] WHERE indexrelid = %s::regclass""", (name,))
        for seqscan, how in (('on', "planner's own choice"), ('off', 'only with enable_seqscan=off')):
            common.rows(admin, f'SET enable_seqscan = {seqscan}')
            plan = '\n'.join(line for (line,) in common.rows(admin, f"""EXPLAIN SELECT 1 FROM {table}
                ORDER BY {column} {operator[opclass]} (SELECT {column} FROM {table} LIMIT 1) LIMIT 10"""))
            if f'using {name} on' in plan:
                break
        else:
            raise SystemExit(f'vector index {name} is not used:\n{plan}')
        if not valid:
            raise SystemExit(f'vector index {name} is not valid')
        print(f'vector index {name}: valid, used by a nearest-neighbour query ({how})')
    common.rows(admin, 'RESET enable_seqscan')


def copy():
    from_side, from_db = args.origin.split(':')
    dump, label = f'{common.WORK}/{args.origin.replace(":", "-")}.dump', f'{args.origin} to {args.to}:'
    read = common.pg_env(from_side, from_db)
    common.refuse_same(args.origin, args.to)
    source = common.connect(from_side, from_db)
    if common.rows(source, """SELECT FROM pg_database WHERE datname = current_database() || '_back'
                             AND shobj_description(oid, 'pg_database') = %s""", (LIVE,)):
        raise SystemExit(f'REFUSED: {args.origin}_back is live. After a way back the newest rows are there: copy from that one')
    finished = f'{COPIED} from {args.origin}, {common.reached[args.origin]}'
    if state.startswith(f'{COPIED} from') and state != finished:
        raise SystemExit(f'REFUSED: {args.to} holds a finished copy of another database ("{state}"). To give it up: --empty')
    empty()
    shutil.rmtree(dump, ignore_errors=True)
    with common.phase(f'{label} dump'):
        subprocess.run(['pg_dump', '--format=directory', '--compress=zstd:1', f'--jobs={args.jobs}', f'--file={dump}'],
                       env=read, check=True)

    # Vector indexes apart; extension and public schema out, because they exist already and belong to someone else.
    vector = {n for (n,) in common.rows(source, """SELECT c.relname FROM pg_class c
              JOIN pg_am a ON a.oid = c.relam WHERE a.amname IN ('hnsw', 'ivfflat')""")}
    toc = subprocess.run(['pg_restore', '--list', dump], capture_output=True, text=True, check=True).stdout.splitlines()
    first, last = [], []
    for line in toc:
        if re.search(r'^\d+; \d+ \d+ (EXTENSION - |COMMENT - EXTENSION |SCHEMA - public |COMMENT - SCHEMA public )', line):
            continue
        index = re.search(r'^\d+; \d+ \d+ INDEX \S+ (\S+) ', line)
        (last if index and index[1] in vector else first).append(line)
    if len(last) != len(vector):
        raise SystemExit(f'{args.origin} has {len(vector)} vector indexes, its dump {len(last)}: pg_dump leaves out invalid ones '
                         '(pg_index.indisvalid). REINDEX or drop those there, then start again')

    def restore(name, entries, *options, memory=''):
        with open(f'{dump}.list', 'w') as f:
            f.write('\n'.join(entries))
        with common.phase(f'{label} {name}'):
            subprocess.run(['pg_restore', '--exit-on-error', '--no-owner', '--no-acl', f'--role={owner}', f'--dbname={db}',
                            f'--use-list={dump}.list', *options, dump], env=common.pg_env(side, db, 'ADMIN', memory), check=True)
    restore('tables', first, '--section=pre-data')
    restore('rows and sequences', first, '--section=data', f'--jobs={args.jobs}')
    restore('keys and ordinary indexes', first, '--section=post-data', f'--jobs={args.jobs}')
    if last:
        restore(f'{len(last)} vector indexes', last, memory=VECTOR_MEMORY)
    with common.phase(f'{label} vacuum and statistics'):
        for table in tables():
            common.rows(admin, f'VACUUM (ANALYZE) {table}')
    check_vector_indexes(vector)
    mark(finished)


if args.empty:
    with common.phase(f'empty {args.to}'):
        empty()
        common.rows(admin, f'COMMENT ON DATABASE {db} IS NULL')
elif args.open:
    if not state.startswith(COPIED):
        raise SystemExit(f'REFUSED: {args.to} holds no finished copy')
    mark(LIVE)
else:
    copy()

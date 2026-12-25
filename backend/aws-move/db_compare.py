"""Compare two databases: every row of every table and materialized view, sequences, indexes, constraints, extensions,
locale, and the structure and comments that pg_dump prints, in every schema.

    python3 db_compare.py --env FILE --from SOURCE:user_data --to TARGET:user_data [--neighbours]
    python3 db_compare.py --env FILE --from SOURCE:user_data --save /work/before.json
    python3 db_compare.py --env FILE --from SOURCE:user_data --to FILE:/work/before.json

Reads only. Exit code 1 on any difference except the pgvector version and who provides the locale (both printed), and on data that
this script cannot compare: large objects and foreign tables. Not looked at, because they differ by plan or are not in a dump:
owners, grants and default grants (db_roles.py checks those), and settings made with ALTER DATABASE or ALTER ROLE.
"""
import argparse
import difflib
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor

import common

NOT_SYSTEM = "NOT IN (SELECT oid FROM pg_namespace WHERE nspname ~ '^pg_|^information_schema$')"
SECTIONS = {
    'indexes': f"""SELECT indexrelid::regclass::text, pg_get_indexdef(indexrelid) || CASE WHEN indisvalid AND indisready
                  THEN '' ELSE ' INVALID' END FROM pg_index JOIN pg_class c ON c.oid = indrelid
                  WHERE c.relnamespace {NOT_SYSTEM}""",
    'constraints': f"""SELECT conrelid::regclass || '.' || conname, pg_get_constraintdef(oid) || CASE WHEN convalidated
                      THEN '' ELSE ' NOT VALID' END FROM pg_constraint WHERE connamespace {NOT_SYSTEM}""",
    'extensions': 'SELECT extname, extversion FROM pg_extension',
    'locale': """SELECT v.* FROM pg_database, LATERAL (VALUES
                 ('locale', concat_ws(' ', pg_encoding_to_char(encoding), coalesce(datlocale, datcollate), coalesce(datlocale, datctype))),
                 ('provider', datlocprovider::text)) v WHERE datname = current_database()""",
    'things that cannot be compared': f"""SELECT 'foreign table ' || oid::regclass, 'its rows are on another server' FROM pg_class
                 WHERE relkind = 'f' AND relnamespace {NOT_SYSTEM}
                 UNION ALL SELECT 'large objects', count(*)::text FROM pg_largeobject_metadata HAVING count(*) > 0""",
}
EXPECTED = {('extensions', 'vector'), ('locale', 'provider')}   # provider: C.UTF-8 of the C library or PostgreSQL's own

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--from', dest='left', required=True, metavar='SIDE:DATABASE')
parser.add_argument('--to', dest='right', metavar='SIDE:DATABASE or FILE:PATH')
parser.add_argument('--save', metavar='PATH')
parser.add_argument('--neighbours', action='store_true', help='also report how far vector search agrees (never fails)')
args = common.start(parser)
if not args.right and not args.save:
    parser.error('nothing to compare with: give --to or --save')


def fingerprint(spec):
    side, name = spec.split(':', 1)
    if side == 'FILE':
        with open(name, encoding='utf-8') as f:
            return json.load(f)

    def ask(sql):
        with common.connect(side, name, options='-c timezone=UTC -c extra_float_digits=3 -c work_mem=64MB') as conn:
            return common.rows(conn, sql)

    def content(table):   # the md5 of all rows' md5s in sorted order: row order does not matter, duplicates do
        [(count, digest)] = ask(f"""SELECT count(*), md5(coalesce(string_agg(h, '' ORDER BY h COLLATE "C"), ''))
                                    FROM (SELECT md5(whole_row::text) AS h FROM {table} whole_row) x""")
        return table, f'{count} rows, md5 {digest}'

    def position(sequence):
        [(value, called)] = ask(f'SELECT last_value, is_called FROM {sequence}')
        return sequence, f'{value} {"used" if called else "not used yet"}'

    big_first = [t for (t,) in ask(f"""SELECT oid::regclass::text FROM pg_class WHERE relkind IN ('r', 'm')
                 AND relnamespace {NOT_SYSTEM} ORDER BY pg_table_size(oid) DESC""")]
    with ThreadPoolExecutor(4) as pool:
        result = {'rows': dict(pool.map(content, big_first)), **{k: dict(ask(sql)) for k, sql in SECTIONS.items()}}
        result['sequences'] = dict(pool.map(position, [s for (s,) in ask(
            f"SELECT oid::regclass::text FROM pg_class WHERE relkind = 'S' AND relnamespace {NOT_SYSTEM}")]))
    schema = subprocess.run(['pg_dump', '--schema-only', '--no-owner', '--no-acl', '--restrict-key=x'],
                            env=common.pg_env(side, name), capture_output=True, text=True, check=True).stdout
    result['schema'] = [line for line in schema.splitlines() if line and not line.startswith('--')]
    return result


def compare(left, right):
    failed = 0
    for section, a in left.items():
        b = right[section]
        if section == 'schema':
            wrong = [d for d in difflib.unified_diff(a, b, 'from', 'to', n=0, lineterm='')]
            size = f'{len(a)} lines of pg_dump --schema-only'
        else:
            different = [k for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k) or 'cannot' in section]
            wrong = [f'{k}: {a.get(k, "missing")}  ->  {b.get(k, "missing")}' for k in different if (section, k) not in EXPECTED]
            for k in different:
                if (section, k) in EXPECTED:
                    print(f'expected   {section}: {k} {a.get(k)} -> {b.get(k)}')
            size = f'{len(a)} {section}'
            if section == 'rows':
                size = f'{len(a)} tables and materialized views, {sum(int(v.split()[0]) for v in a.values()):,} rows'
        print(f'{"DIFFERENT" if wrong else "same     "}  {size}')
        for line in wrong[:20]:
            print('           ', line[:300])
        failed += bool(wrong)
    return failed


def neighbours():
    """Share of the same ten nearest rows, over 100 rows as questions. HNSW is approximate, so 100 % is not expected."""
    def ask(spec, table, key, column, options=''):
        conn = common.connect(*spec.split(':'), options=options)
        questions = common.rows(conn, f'SELECT {column}::text FROM {table} ORDER BY md5({key}) LIMIT 100')
        return [{k for (k,) in common.rows(conn, f'SELECT {key} FROM {table} ORDER BY {column} <=> %s::vector LIMIT 10', q)}
                for q in questions]
    for what in (('canonical_v2_buildings', 'canonical_bld_id', 'embedding'),
                 ('canonical_v2_architects', 'canonical_arch_id', 'portfolio_embedding')):
        with ThreadPoolExecutor(3) as pool:
            old, new, exact = pool.map(lambda job: ask(*job), [
                (args.left, *what), (args.right, *what), (args.left, *what, '-c enable_indexscan=off')])

        def share(x, y):
            return f'{sum(len(p & q) for p, q in zip(x, y)) / 10:.1f} %'
        print(f'neighbours {what[0]}: old index finds {share(old, exact)} of the exact ten, '
              f'new index {share(new, exact)}; old and new agree on {share(old, new)}')


if args.right and not args.right.startswith('FILE:'):
    common.refuse_same(args.left, args.right)
with common.phase(f'compare {args.left} with {args.right or args.save}'), ThreadPoolExecutor(2) as both:
    prints = list(both.map(fingerprint, [args.left] + ([args.right] if args.right else [])))
if args.save:
    with open(args.save, 'w', encoding='utf-8') as out:
        json.dump(prints[0], out, ensure_ascii=False)
bad = compare(*prints) if args.right else 0
if args.neighbours:
    neighbours()
if args.right:
    print('not looked at: owners, grants and default grants (db_roles.py does), ALTER DATABASE ... SET, ALTER ROLE ... SET')
    print('RESULT: DIFFERENT' if bad else 'RESULT: the same')
raise SystemExit(bool(bad))

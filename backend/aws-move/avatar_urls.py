"""Profile photos are stored as full addresses: change the base address, only for our own photos.

    python3 avatar_urls.py --env FILE --on TARGET:user_data --old https://old.example --new https://new.example [--apply]

Without --apply it only counts. The way back is the same command with --old and --new swapped.
"""
import argparse

import common

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--on', required=True, metavar='SIDE:DATABASE')
parser.add_argument('--old', required=True)
parser.add_argument('--new', required=True)
parser.add_argument('--apply', action='store_true')
args = common.start(parser)
if any(not b.startswith('https://') or b.endswith('/') for b in (args.old, args.new)):
    raise SystemExit('REFUSED: give both addresses as https://..., without a slash at the end')
if f'{args.new}/'.startswith(f'{args.old}/') or f'{args.old}/'.startswith(f'{args.new}/'):
    raise SystemExit('REFUSED: one address contains the other, so a second run or the way back would hit the wrong rows')

conn = common.connect(*args.on.split(':'), 'ADMIN' if args.apply else 'READER')
MINE = 'starts_with(avatar_url, %s)'


def count(base):
    return common.rows(conn, f'SELECT count(*) FROM accounts_userprofile WHERE {MINE}', (f'{base}/',))[0][0]


# The old address anywhere else in the database would be missed by the rewrite, so look at every text and JSON column.
for table, column in common.rows(conn, """SELECT format('%I.%I', table_schema, table_name), quote_ident(column_name)
        FROM information_schema.columns JOIN information_schema.tables USING (table_schema, table_name)
        WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
          AND (data_type IN ('text', 'character varying', 'json', 'jsonb') OR udt_name IN ('_text', '_varchar'))"""):
    n = common.rows(conn, f'SELECT count(*) FROM {table} WHERE strpos({column}::text, %s) > 0', (args.old,))[0][0]
    if n:
        print(f'old address found in {table}.{column}: {n} rows')

todo = count(args.old)
[(longest, limit)] = common.rows(conn, f"""SELECT max(length(avatar_url)) - %s + %s,
    (SELECT character_maximum_length FROM information_schema.columns WHERE table_name = 'accounts_userprofile'
     AND column_name = 'avatar_url') FROM accounts_userprofile WHERE {MINE}""", (len(args.old), len(args.new), f'{args.old}/'))
print(f'{todo} addresses to change; {count(args.new)} have the new base already; longest result {longest} of {limit} characters')
if args.apply:
    with common.phase(f'change {todo} photo addresses on {args.on}'):
        common.rows(conn, 'BEGIN')
        changed = common.rows(conn, f'UPDATE accounts_userprofile SET avatar_url = %s || substr(avatar_url, %s) WHERE {MINE}',
                              (args.new, len(args.old) + 1, f'{args.old}/'))
        if changed != todo or count(args.old):
            raise SystemExit(f'stopped, nothing changed: expected {todo} rows, touched {changed}')   # closing rolls back
        common.rows(conn, 'COMMIT')
    print(f'changed {changed}')
else:
    print('dry run: nothing was written')

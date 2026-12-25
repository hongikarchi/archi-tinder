"""Look at the two databases on Neon as the login that copies them. Reads only.

    reader     can it read every table and sequence? Part C of neon-reader.sql, asked by the login itself
    pictures   where the profile photos are: how many addresses begin with what
"""
import argparse
import sys

import psycopg2

sys.path.insert(0, '/aws-move')
import common  # noqa: E402

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('what', choices=['reader', 'pictures'])
args = common.start(parser)
if args.what == 'reader':
    with open('/neon-reader.sql', encoding='utf-8') as f:
        question = f.read().partition('\n-- C.')[2].partition('\n')[2]
    login = common.cfg['SOURCE_DB_READER']
    if login != 'archi_move_reader':   # the owner: that it could write is known, whether it reads everything is not
        changes = "has_table_privilege('archi_move_reader', oid, 'INSERT, UPDATE, DELETE, TRUNCATE')"
        assert changes in question
        question = question.replace(changes, 'false').replace('archi_move_reader', login)
    try:
        lines = [line for db in ('user_data', 'archi_data') for (line,) in common.rows(common.connect('SOURCE', db), question)]
    except psycopg2.OperationalError as error:
        sys.exit(f'STOPPED: Neon does not let {login} in: {error}')
    print('\n'.join(lines))
    raise SystemExit(any(not line.startswith('ok') for line in lines))
print('old address of our own photos:', common.cfg['OLD_PICTURES'])
for address, count in common.rows(common.connect('SOURCE', 'user_data'), """SELECT CASE WHEN coalesce(avatar_url, '') = '' THEN 'none'
        ELSE coalesce(substring(avatar_url FROM '^https?://[^/]+'), substring(avatar_url FROM '^/[^/]*'), 'something else') END, count(*)
        FROM accounts_userprofile GROUP BY 1 ORDER BY 2 DESC"""):
    print(f'{count:7}  {address}')

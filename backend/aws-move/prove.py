"""Prove on the generated data that the scripts refuse, notice damage, survive a break and can be undone.

    python3 db_init.py --env rehearsal.env target                         first, on an empty target
    python3 prove.py --env rehearsal.env archi_data|user_data|photos      independent: run the three side by side

Each part leaves its share of the target empty again.
"""
import argparse
import json
import os
import signal
import subprocess
import time
import unicodedata

import common

OLD, NEW = 'https://pub-old.example.com', 'https://img.example.com'
parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('part', choices=['archi_data', 'user_data', 'photos'])
args = common.start(parser)
if args.allow_remote:
    raise SystemExit('REFUSED: this script damages the target on purpose')


session = []


def title(text):
    print(f'\n--- {text}', flush=True)


def run(script, *arguments, code=0, env=args.env, says=''):
    """Run one of the scripts and insist on its exit code."""
    done = subprocess.run(['python3', script, '--env', env, *arguments], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines = done.stdout.splitlines()
    print('\n'.join(lines if code == 0 else [x for x in lines if not x.startswith('same')]))
    if done.returncode != code or says not in done.stdout:
        raise SystemExit(f'NOT PROVEN: {script} {arguments} ended with {done.returncode}, expected {code} and "{says}"')
    print(f'as expected: exit {code}  {script} {" ".join(arguments)}', flush=True)


def stop_halfway(begun, script, *arguments):
    """kill -9 the script and everything it started, as soon as the target shows that work has begun."""
    process = subprocess.Popen(['python3', script, '--env', args.env, *arguments], start_new_session=True)
    while not begun():
        if process.poll() is not None:
            raise SystemExit(f'NOT PROVEN: {script} ended before it could be interrupted')
        time.sleep(0.02)
    os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    print(f'killed: {script} {" ".join(arguments)}', flush=True)


def sql(db, *statements):
    """One lasting session as the owner, so that rows can be kept aside in temporary tables."""
    if not session:
        session.append(common.connect('TARGET', db, 'ADMIN'))
        common.rows(session[0], 'SET ROLE ' + {'archi_data': 'make_db_loader', 'user_data': 'trial_admin'}[db])
    for statement in statements:
        result = common.rows(session[0], statement)
    return result


def files(remote):
    listing = json.loads(common.rclone('lsjson', '-R', '--files-only', remote, capture_output=True).stdout)
    return len(listing), sum(f['Size'] for f in listing)


def settings(**changed):
    """The settings file with some values changed."""
    with open(args.env, encoding='utf-8') as f, open(f'/tmp/{args.part}.env', 'w', encoding='utf-8') as out:
        for line in f:
            name = line.split('=', 1)[0]
            out.write(f'{name}={changed[name]}\n' if name in changed else line)
    return f'/tmp/{args.part}.env'


def pair(db):
    return '--from', f'SOURCE:{db}', '--to', f'TARGET:{db}'


DB = args.part
PHOTOS = '--from', 'SOURCE', '--to', 'TARGET'

if DB == 'photos':
    title('hosts that are not local are refused')
    for name, bad in (('SOURCE_DB_HOST', 'old.move-test.invalid'), ('TARGET_DB_HOST', 'new.move-test.invalid'),
                      ('SOURCE_FILES_URL', 'https://old.move-test.invalid'), ('TARGET_FILES_URL', 'https://new.move-test.invalid')):
        print(f'{name}={bad}')
        run('photos.py' if 'FILES' in name else 'db_compare.py', *(PHOTOS + ('plan',) if 'FILES' in name else pair('user_data')),
            env=settings(**{name: bad}), code=1, says='REFUSED')

    def source():
        return [common.rclone('lsjson', '-R', '--files-only', '--metadata', '--hash', f'SOURCE:{b}', capture_output=True).stdout
                for b in common.cfg['SOURCE_FILES_BUCKETS'].split(',')]
    before = source()

    title('photos: the dry run writes nothing')
    buckets = common.cfg['TARGET_FILES_BUCKETS'].split(',')
    print('target before:', [files(f'TARGET:{b}') for b in buckets])
    run('photos.py', *PHOTOS, 'plan')
    print('target after: ', [files(f'TARGET:{b}') for b in buckets])
    if any(files(f'TARGET:{b}') != (0, 0) for b in buckets):
        raise SystemExit('NOT PROVEN: the target holds photos')

    title('photos: a killed copy goes on where it stopped')
    stop_halfway(lambda: files('TARGET:move-works')[0] > 50, 'photos.py', *PHOTOS, '--bwlimit', '40M', 'copy')
    print('target after the kill:', [files(f'TARGET:{b}') for b in buckets])
    run('photos.py', *PHOTOS, 'verify', code=1, says='FAILED')
    run('photos.py', *PHOTOS, 'plan')
    run('photos.py', *PHOTOS, 'copy')
    run('photos.py', *PHOTOS, 'verify')
    run('photos.py', *PHOTOS, 'plan', says='would copy 0 files, 0 bytes')

    title('photos: verify notices one changed byte, one lost header, one missing file; copy overwrites only what is named')
    photo = next(f for f in json.loads(common.rclone('lsjson', '-R', '--files-only', 'TARGET:move-avatars', capture_output=True).stdout) if f['Size'])
    path, local = photo['Path'], '/tmp/photo.webp'
    common.rclone('copyto', f'SOURCE:avatars/{path}', local)
    year = '--header-upload', 'Cache-Control: public, max-age=31536000, immutable', '--header-upload', 'Content-Type: image/webp'
    with open(local, 'rb') as f:
        good = f.read()
    for what, body, headers in (('one changed byte', good[:-1] + bytes([good[-1] ^ 1]), year), ('no Cache-Control', good, year[2:])):
        with open(local, 'wb') as f:
            f.write(body)
        common.rclone('copyto', '--ignore-times', *headers, local, f'TARGET:move-avatars/{path}')
        print(what)
        run('photos.py', *PHOTOS, 'verify', code=1)
        if what == 'one changed byte':
            run('photos.py', *PHOTOS, 'plan', code=1, says=f'--replace "{path}"')
            run('photos.py', *PHOTOS, 'copy', code=1, says=f'--replace "{path}"')
            run('photos.py', *PHOTOS, '--replace', path, 'copy', says=f'replaced {path}')
            run('photos.py', *PHOTOS, 'verify')
    common.rclone('deletefile', f'TARGET:move-avatars/{path}')
    print('missing file')
    run('photos.py', *PHOTOS, 'verify', code=1, says='FAILED')
    run('photos.py', *PHOTOS, 'copy')
    run('photos.py', *PHOTOS, 'verify')

    title('photos, the way back: the new store wins, also only by name. Names that only look alike are two files')
    name, back = 'works/probe_사진.webp', ('--from', 'TARGET', '--to', 'SOURCE')
    for place, text in (('SOURCE:works', 'old'), ('TARGET:move-works', 'newer')):
        with open(local, 'w', encoding='utf-8') as f:
            f.write(text)
        common.rclone('copyto', local, f'{place}/{name}')
    run('photos.py', *back, 'plan', code=1, says=f'--replace "{name}"')
    run('photos.py', *back, 'copy', code=1, says=f'--replace "{name}"')
    run('photos.py', *back, '--replace', name, 'copy', says=f'replaced {name}')
    run('photos.py', *back, '--replace', name, 'copy', code=1, says='does not differ')
    run('photos.py', *PHOTOS, 'verify')
    with open(f'/work/replaced/SOURCE-works/{name}', encoding='utf-8') as f:
        print('kept aside:', kept := f.read(), '- on the old store now:', now := common.rclone('cat', f'SOURCE:works/{name}', capture_output=True).stdout)
    common.rclone('moveto', f'SOURCE:works/{name}', f'SOURCE:works/{unicodedata.normalize("NFD", name)}')
    run('photos.py', *PHOTOS, 'verify', code=1, says='FAILED')
    run('photos.py', *PHOTOS, 'copy')
    run('photos.py', *PHOTOS, 'verify')

    title('photos uploaded again after the copy, in both directions: the same bytes are no difference, other bytes of the same size are')

    def upload(place, name, body, *how):
        with open(local, 'wb') as f:
            f.write(body)
        common.rclone('copyto', '--ignore-times', *how, local, f'{place}/{name}')
    parts = '--s3-upload-cutoff=5Mi', '--s3-chunk-size=5Mi', '--s3-disable-checksum'   # the store then has no md5
    for there, place in ((PHOTOS, 'SOURCE:works'), (back, 'TARGET:move-works')):
        plain, large = (f'works/probe_{place[:6]}_{how}.webp' for how in ('plain', 'parts'))
        upload(place, plain, b'a' * 900)
        upload(place, large, b'a' * (6 << 20), *parts)
        if 'md5' in common.rclone('lsjson', '--hash', f'{place}/{large}', capture_output=True).stdout:
            raise SystemExit('NOT PROVEN: the file sent in parts has an md5')
        run('photos.py', *there, 'copy')
        upload(place, plain, b'a' * 900)
        print('the same bytes again')
        run('photos.py', *there, 'plan')
        run('photos.py', *there, 'copy')
        run('photos.py', *there, 'verify')
        upload(place, plain, b'b' * 900)
        upload(place, large, b'b' * (6 << 20), *parts)
        print('other bytes, the same size')
        for name in (plain, large):
            run('photos.py', *there, 'plan', code=1, says=f'--replace "{name}"')
            run('photos.py', *there, 'copy', code=1, says=f'--replace "{name}"')
        run('photos.py', *there, '--replace', plain, '--replace', large, 'copy')
        run('photos.py', *there, 'verify')

    for bucket in ('SOURCE:works', 'TARGET:move-works'):
        common.rclone('delete', '--include=/works/probe_*', bucket)
    if (kept, now) != ('old', 'newer'):
        raise SystemExit('NOT PROVEN: the wrong version won')

    title('rclone without --metadata')
    common.rclone('copyto', f'SOURCE:avatars/{path}', 'TARGET:move-avatars/probe')
    print(common.rclone('lsjson', '--metadata', 'TARGET:move-avatars/probe', capture_output=True).stdout)

    title('way back before the switch: empty the target buckets, the source has not changed')
    with common.phase('empty the target buckets'):
        for bucket in buckets:
            common.rclone('delete', f'TARGET:{bucket}')
    if source() != before or any(files(f'TARGET:{b}') != (0, 0) for b in buckets):
        raise SystemExit('NOT PROVEN: the source buckets changed, or the target is not empty')
    print('source: every name, size, checksum, date and header as before')
else:
    title('fingerprint of the source, before')
    run('db_compare.py', '--from', f'SOURCE:{DB}', '--save', f'/work/source-{DB}.json')

if DB == 'archi_data':
    title('a copy that is killed starts again cleanly')
    size = "SELECT count(*), coalesce(sum(pg_total_relation_size(oid)), 0) / 1e6 FROM pg_class WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace"
    stop_halfway(lambda: sql('archi_data', size)[0][1] > 15, 'db_copy.py', *pair('archi_data'))
    print('left behind: {} tables, {:.0f} MB'.format(*sql('archi_data', size)[0]))
    run('db_copy.py', *pair(DB))
    run('db_compare.py', *pair(DB))

    title('the compare notices one missing row, one vector element, one index')
    sql('archi_data', 'CREATE TEMP TABLE image AS SELECT * FROM building_images ORDER BY ctid LIMIT 1',
        'DELETE FROM building_images WHERE ctid = (SELECT ctid FROM building_images ORDER BY ctid LIMIT 1)')
    run('db_compare.py', *pair('archi_data'), code=1, says='building_images')
    sql('archi_data', 'INSERT INTO building_images SELECT * FROM image')

    one = "canonical_bld_id = 'bld_000100'"
    sql('archi_data', f'CREATE TEMP TABLE kept AS SELECT embedding FROM canonical_v2_buildings WHERE {one}',
        f"""UPDATE canonical_v2_buildings SET embedding = (SELECT array_agg(CASE WHEN n = 200 THEN x + 0.0001 ELSE x END ORDER BY n)::vector
            FROM unnest(embedding::real[]) WITH ORDINALITY u(x, n)) WHERE {one}""")
    run('db_compare.py', *pair('archi_data'), code=1, says='canonical_v2_buildings')
    sql('archi_data', f'UPDATE canonical_v2_buildings SET embedding = (SELECT embedding FROM kept) WHERE {one}')

    index = 'idx_canonical_v2_architects_embed_hnsw'
    [(definition,)] = sql('archi_data', f"SELECT pg_get_indexdef('{index}'::regclass)")
    sql('archi_data', f'DROP INDEX {index}')
    run('db_compare.py', *pair('archi_data'), code=1, says=index)
    sql('archi_data', definition)
    run('db_compare.py', *pair('archi_data'))

if DB == 'user_data':
    run('db_copy.py', *pair(DB))
    run('db_compare.py', *pair(DB))

    title('a wrong pair of names leaves the finished copy alone')
    itself = 'TARGET:user_data'
    run('db_copy.py', '--from', itself, '--to', itself, code=1, says='are the same database')
    run('db_copy.py', '--from', 'SOURCE:archi_data', '--to', itself, code=1, says='holds a finished copy of another database')
    print('the source under another name for the target server')
    two_names = settings(SOURCE_DB_HOST='target-db', SOURCE_DB_PORT='05432', SOURCE_DB_READER='trial_admin')
    run('db_copy.py', *pair('user_data'), env=two_names, code=1, says='are the same database')
    run('db_compare.py', *pair('user_data'), env=two_names, code=1, says='are the same database')
    run('db_compare.py', '--from', itself, code=2, says='nothing to compare with')
    run('db_compare.py', *pair('user_data'))

    title('stopped while the old copy is being emptied: no finished mark is left')
    waiting = "FROM pg_stat_activity WHERE datname = 'user_data' AND wait_event_type = 'Lock'"
    for arguments in (pair('user_data'), ('--to', itself, '--empty')):
        reader = common.connect('TARGET', 'user_data', 'ADMIN')
        common.rows(reader, 'BEGIN; LOCK TABLE recommendation_sessionevent IN ACCESS SHARE MODE')   # the drop has to wait for it
        stop_halfway(lambda: sql('user_data', f'SELECT pid {waiting}'), 'db_copy.py', *arguments)
        sql('user_data', f'SELECT pg_terminate_backend(pid, 5000) {waiting}')
        reader.close()
        print('left behind: {} of 39 tables, marked "{}"'.format(*sql('user_data', """SELECT count(*), (SELECT shobj_description(oid, 'pg_database')
            FROM pg_database WHERE datname = 'user_data') FROM pg_tables WHERE schemaname = 'public'""")[0]))
        run('db_copy.py', '--to', itself, '--open', code=1, says='holds no finished copy')
        run('db_copy.py', *pair('user_data'))
    run('db_compare.py', *pair('user_data'))

    title('the compare notices what is not an ordinary table in public, and says what it cannot compare')
    owner, superuser = (common.connect('TARGET', 'user_data', who) for who in ('ADMIN', 'SUPER'))
    for what, conn, make, undo, says in (
            ('a materialized view', owner, 'CREATE MATERIALIZED VIEW extra AS SELECT 1 AS i', 'DROP MATERIALIZED VIEW extra', 'extra: missing  ->  1 rows'),
            ('a table in another schema', owner, 'CREATE SCHEMA extra CREATE TABLE t (i int)', 'DROP SCHEMA extra CASCADE', 'extra.t: missing  ->  0 rows'),
            ('a comment', owner, "COMMENT ON TABLE accounts_userprofile IS 'x'", 'COMMENT ON TABLE accounts_userprofile IS NULL', '+COMMENT ON TABLE'),
            ('a large object', owner, "SELECT lo_from_bytea(4242, 'x')", 'SELECT lo_unlink(4242)', 'large objects: missing  ->  1'),
            ('a foreign table', superuser, 'CREATE FOREIGN DATA WRAPPER extra; CREATE SERVER extra FOREIGN DATA WRAPPER extra; '
             'CREATE FOREIGN TABLE extra (i int) SERVER extra', 'DROP FOREIGN DATA WRAPPER extra CASCADE', 'foreign table extra: missing')):
        print(what)
        common.rows(conn, make)
        run('db_compare.py', *pair('user_data'), code=1, says=says)
        common.rows(conn, undo)
    run('db_compare.py', *pair('user_data'))

    title('the compare notices one changed value and one sequence')
    event = '(SELECT min(id) FROM recommendation_sessionevent)'
    sql('user_data', f"UPDATE recommendation_sessionevent SET created_at = created_at + interval '1 microsecond' WHERE id = {event}")
    run('db_compare.py', *pair('user_data'), code=1, says='recommendation_sessionevent')
    sql('user_data', f"UPDATE recommendation_sessionevent SET created_at = created_at - interval '1 microsecond' WHERE id = {event}")

    [(sequence, value)] = sql('user_data', """SELECT 'accounts_userprofile_id_seq', last_value FROM accounts_userprofile_id_seq""")
    sql('user_data', f"SELECT setval('{sequence}', {value - 1})")
    run('db_compare.py', *pair('user_data'), code=1, says=sequence)
    sql('user_data', f"SELECT setval('{sequence}', {value})")
    run('db_compare.py', *pair('user_data'))

    title('a live database is never emptied or overwritten')
    run('db_copy.py', '--to', 'TARGET:user_data', '--open')
    run('db_copy.py', *pair('user_data'), code=1, says='REFUSED')
    run('db_copy.py', '--to', 'TARGET:user_data', '--empty', code=1, says='REFUSED')
    sql('user_data', "COMMENT ON DATABASE user_data IS 'aws-move: copied'")

    title('photo addresses: the dry run writes nothing, a second run finds nothing, the way back restores every row')
    there, back = (('--on', 'TARGET:user_data', '--old', a, '--new', b) for a, b in ((OLD, NEW), (NEW, OLD)))
    run('avatar_urls.py', '--on', 'TARGET:user_data', '--old', OLD, '--new', f'{OLD}/new', code=1, says='REFUSED')
    run('avatar_urls.py', *there)
    run('db_compare.py', *pair('user_data'))
    run('avatar_urls.py', *there, '--apply')
    run('db_compare.py', *pair('user_data'), code=1, says='accounts_userprofile')
    run('avatar_urls.py', *there, '--apply', says='changed 0')
    run('avatar_urls.py', *back, '--apply')
    run('db_compare.py', *pair('user_data'))

if DB != 'photos':
    title('way back before the switch: the target is emptied, the source has not changed')
    run('db_copy.py', '--to', f'TARGET:{DB}', '--empty')
    run('db_compare.py', '--from', f'SOURCE:{DB}', '--to', f'FILE:/work/source-{DB}.json')
print('\nALL PROVEN:', DB)

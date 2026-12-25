"""Copy the photo buckets with rclone. Never deletes, never changes a file that is already there.

    python3 photos.py --env FILE --from SOURCE --to TARGET plan      count and size of what a copy would do; writes nothing
    python3 photos.py --env FILE --from SOURCE --to TARGET copy      safe to repeat, and to continue after a break
    python3 photos.py --env FILE --from SOURCE --to TARGET verify    every byte, size, content type and header

A photo that differs under the same name stops `plan` and `copy` with its name; all others are copied. Nothing is overwritten
until it is named: `--replace NAME copy` takes the version of the side after --from. The other one is kept in /work/replaced.
A photo uploaded again with the same bytes is the same photo. If the store has no md5 of it (sent in parts), it is named too.
"""
import argparse
import json
import subprocess

import common

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--from', dest='origin', required=True, choices=['SOURCE', 'TARGET'])
parser.add_argument('--to', required=True, choices=['SOURCE', 'TARGET'])
parser.add_argument('--replace', metavar='NAME', action='append', default=[], help='with copy: overwrite this one file')
parser.add_argument('--bwlimit', default='off', help='for the interruption test')
parser.add_argument('what', choices=['plan', 'copy', 'verify'])
args = common.start(parser)

pairs = [(f'{args.origin}:{a}', f'{args.to}:{b}') for a, b in zip(
    common.cfg[f'{args.origin}_FILES_BUCKETS'].split(','), common.cfg[f'{args.to}_FILES_BUCKETS'].split(','), strict=True)]
# --metadata carries Cache-Control and the other headers; without it only the content type arrives.
# --no-update-modtime: a new time on the same md5 is no difference. --checksum would pass other bytes of the same size without an md5.
COPY = ['copy', '--metadata', '--immutable', '--no-update-modtime', '--transfers=8', '--checkers=16', f'--bwlimit={args.bwlimit}']


def listing(bucket):
    """Every file with what a browser would get. rclone's own notes and the store's dates are left out."""
    files = json.loads(common.rclone('lsjson', '--recursive', '--files-only', '--metadata', '--hash', bucket,
                                     stdout=subprocess.PIPE).stdout)
    skip = {'mtime', 'btime', 'md5chksum', 'tier'}
    return {f['Path']: (f['Size'], f.get('Hashes', {}).get('md5'),
                        tuple(sorted((k, v) for k, v in f.get('Metadata', {}).items() if k not in skip))) for f in files}


def dry_run(a, b):
    """What a copy would do: sizes of the files it would add, names of those that differ under the same name."""
    try:
        log = common.rclone(*COPY, '--dry-run', '--use-json-log', '--log-level=NOTICE', '--stats=0', a, b, stderr=subprocess.PIPE).stderr
    except subprocess.CalledProcessError as error:
        log = error.stderr
        if 'immutable file modified' not in log:
            raise SystemExit(f'{log}photos {a} to {b}: FAILED')
    todo = [json.loads(line) for line in log.splitlines()]
    return ([t['size'] for t in todo if t.get('skipped') == 'copy'],
            [t['object'] for t in todo if 'object' in t and 'immutable file modified' in t['msg']])


def undecided(names):
    for name in names:
        print(f'DIFFERENT under the same name: {name}\n    to take the version of {args.origin}: '
              f'photos.py --from {args.origin} --to {args.to} --replace "{name}" copy')
    return bool(names)


failed = 0
replaced = set()
for a, b in pairs:
    label = f'photos {a} to {b}:'
    if args.what == 'plan':
        with common.phase(f'{label} dry run'):
            sizes, different = dry_run(a, b)
        print(f'{label} would copy {len(sizes)} files, {sum(sizes):,} bytes')
        failed += undecided(different)
    elif args.what == 'copy':
        for name in set(args.replace) & set(dry_run(a, b)[1] if args.replace else []):
            common.rclone('copyto', f'{b}/{name}', f'{common.WORK}/replaced/{b.replace(":", "-")}/{name}')
            common.rclone('copyto', '--metadata', f'{a}/{name}', f'{b}/{name}')
            replaced.add(name)
            print(f'{label} replaced {name}; the other version is in {common.WORK}/replaced')
        with common.phase(f'{label} copy'):
            try:
                common.rclone(*COPY, '--stats=0', '--verbose', '--log-file=/work/photos.log', a, b)
            except subprocess.CalledProcessError:
                different = dry_run(a, b)[1]
                if not undecided(different):
                    raise SystemExit(f'{label} FAILED, see /work/photos.log')
                failed += 1
    else:
        with common.phase(f'{label} verify'):
            try:
                common.rclone('check', '--download', '--one-way', '--checkers=8', '--log-level=ERROR', a, b, stderr=subprocess.PIPE)
            except subprocess.CalledProcessError as error:
                lines = error.stderr.splitlines()
                raise SystemExit('\n'.join(lines[:5] + [f'{label} FAILED: missing or different files, {len(lines)} messages']))
            old, new = listing(a), listing(b)

        def same(i):
            return [k for k in old if old[k][i] != new[k][i]]

        # A file sent in parts has no plain md5 in the store; its bytes were compared by `check --download` above.
        wrong = {'size': same(0), 'headers': same(2), 'md5': [k for k in same(1) if old[k][1] and new[k][1]]}
        print(f'{label} {len(old)} files, {sum(v[0] for v in old.values()):,} bytes; bytes identical; ' + ', '.join(
            f'{len(v)} differ in {k}' for k, v in wrong.items()) + f'; {len(new.keys() - old.keys())} only on {args.to}')
        for k, v in wrong.items():
            for path in v[:5]:
                print(f'    {k}: {path}: {old[path]} -> {new[path]}')
        failed += any(wrong.values())
if set(args.replace) - replaced:
    raise SystemExit(f'not replaced, because it does not differ: {sorted(set(args.replace) - replaced)}')
raise SystemExit(bool(failed))

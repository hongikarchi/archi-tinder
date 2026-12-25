"""Real HTTP requests to the server of this branch, running on the side given. Creates one account, one board, one photo.

    python3 api_smoke.py --env FILE --side TARGET [--suffix _back] --files SOURCE:avatars --photo-base https://...
"""
import argparse
import base64
import json
import re
import secrets
import time
import urllib.error
import urllib.request

import common

BASE = 'http://api:8000/api/v1/'
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==')
parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument('--side', required=True)
parser.add_argument('--suffix', default='')
parser.add_argument('--files', required=True, metavar='SIDE:BUCKET', help='where the uploaded photo must arrive')
parser.add_argument('--photo-base', required=True)
args = common.start(parser)
failed = 0


def call(what, method, path, body=None, token=None, status=200, expect=lambda d: True, kind='application/json'):
    global failed
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    request = urllib.request.Request(BASE + path, method=method, data=data, headers={'Content-Type': kind})
    if token:
        request.add_header('Authorization', f'Bearer {token}')
    began = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            got, raw = response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        got, raw = error.code, error.read().decode()
    took = time.monotonic() - began
    try:
        answer = json.loads(raw) if raw else None
        good = got == status and bool(expect(answer)) and not hidden & set(re.findall(r'bld_\d+', raw))
    except (ValueError, KeyError, IndexError, TypeError):
        answer, good = None, False
    failed += not good
    print(f'{"ok  " if good else "FAIL"} {got} {took * 1000:5.0f} ms  {what}{"" if good else "  " + raw[:300]}')
    if answer is None and not good:
        raise SystemExit('stopped: the next requests need this answer')
    return answer


web = common.connect(args.side, f'user_data{args.suffix}')
buildings = common.connect_as(args.side, f'archi_data{args.suffix}', 'make_web')   # the admin is shut out of it on the target
hidden = {i for (i,) in common.rows(buildings, 'SELECT canonical_bld_id FROM canonical_v2_buildings WHERE NOT is_publishable')}
[(office, office_name)] = common.rows(web, 'SELECT office_id::text, name FROM profiles_office ORDER BY office_id LIMIT 1')
[(board, owner)] = common.rows(web, """SELECT project_id::text, user_id FROM recommendation_project
    WHERE visibility = 'public' AND NOT is_temp ORDER BY project_id LIMIT 1""")

deadline = time.monotonic() + 60
while True:   # a fresh server needs a few seconds before it answers
    try:
        urllib.request.urlopen(BASE + 'meta/roles/', timeout=5)
        break
    except (urllib.error.URLError, OSError):
        if time.monotonic() > deadline:
            raise SystemExit('the server did not answer within 60 s')
        time.sleep(0.2)

call('public: roles', 'GET', 'meta/roles/', expect=bool)
call('public: an office copied from the old side', 'GET', f'offices/{office}/', expect=lambda d: d['name'] == office_name)
call('public: a board copied from the old side', 'GET', f'projects/{board}/', expect=bool)
call('public: its owner', 'GET', f'users/{owner}/', expect=bool)
call('refused: discovery without signing in', 'GET', 'discovery/', status=401)
name, password = f't{secrets.token_hex(6)}', secrets.token_urlsafe(16)
user = call('write: a new account', 'POST', 'auth/register/', {'id': name, 'password': password, 'consent_accepted': True},
            status=201)
call('sign in', 'POST', 'auth/login/', {'handle': name, 'password': password}, expect=lambda d: d['access'])
token = user['access']
found = call('search: "brutalist concrete museum in Japan"', 'POST', 'taste/recognize/',
             {'text': 'brutalist concrete museum in Japan'}, token, expect=lambda d: len(d['cards']) == 3 and d['tags'])
call('search: Korean', 'POST', 'taste/recognize/', {'text': '나무로 된 미니멀한 집'}, token, expect=lambda d: d['cards'])
call('discovery', 'GET', 'discovery/', token=token, expect=lambda d: d['cards'])
[(title,)] = common.rows(buildings, "SELECT name FROM canonical_v2_buildings WHERE canonical_bld_id = 'bld_000003'")
call(f'a building as in this archi_data{args.suffix}: {title[-20:]}', 'POST', 'images/batch/', {'canonical_bld_ids': ['bld_000003']},
     token, expect=lambda d: d[0]['name'] == title)
call('a hidden building is left out', 'POST', 'images/batch/', {'canonical_bld_ids': ['bld_000001', min(hidden)]}, token,
     expect=lambda d: [c['canonical_bld_id'] for c in d] == ['bld_000001'])
session = call('write: start swiping', 'POST', 'analysis/sessions/', {
    'name': 'Move check', 'taste_tags': found['tags'],
    'start_ids': [c['card']['canonical_bld_id'] for c in found['cards']]}, token, status=201, expect=lambda d: d['next_image'])
card = session['next_image']
for n in range(4):
    card = call(f'write: swipe {n + 1}', 'POST', f'analysis/sessions/{session["session_id"]}/swipes/', {
        'canonical_bld_id': card['canonical_bld_id'], 'action': 'like' if n % 2 == 0 else 'dislike',
        'idempotency_key': f'k{n}'}, token, expect=lambda d: d['next_image'])['next_image']
call('vector search: the result', 'GET', f'analysis/sessions/{session["session_id"]}/result/', token=token,
     expect=lambda d: d['predicted_images'])
form = b'--x\r\nContent-Disposition: form-data; name="avatar"; filename="a.png"\r\nContent-Type: image/png\r\n\r\n' + PNG + b'\r\n--x--\r\n'
call('write: a profile photo', 'POST', 'users/me/avatar/', form, token, kind='multipart/form-data; boundary=x')
[(url,)] = common.rows(web, 'SELECT avatar_url FROM accounts_userprofile WHERE display_name = %s', (name,))
key = url.removeprefix(args.photo_base + '/')
size = common.rclone('lsf', '--format=s', f'{args.files}/{key}', capture_output=True).stdout.strip() if key != url else ''
failed += not size
print(f'{"ok  " if size else "FAIL"} the photo is in {args.files} ({size} bytes), its address has the right base')
print(f'{failed} failed')
raise SystemExit(bool(failed))

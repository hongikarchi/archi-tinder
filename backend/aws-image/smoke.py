"""The visitor's path as real HTTP requests through the CloudFront stand-in: one new account, one board, one photo, one work.

    python smoke.py http://edge:8080
"""
import io
import json
import re
import secrets
import sys
import time
import urllib.error
import urllib.request

import boto3
import psycopg
from PIL import Image

from config import settings

BASE = sys.argv[1] + '/api/v1/'
PICTURES = settings.AVATAR_PUBLIC_BASE_URL + '/'
failed = 0


def check(what, good, detail='', took=None):
    global failed
    failed += not good
    print(f'{"ok  " if good else "FAIL"} {"" if took is None else f"{took:5.2f} s"}  {what}{"" if good else f"  {detail}"}', flush=True)


def call(what, method, path, body=None, status=200, expect=lambda d: True, kind='application/json', signed_in=True):
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    request = urllib.request.Request(BASE + path, method=method, data=data, headers={'Content-Type': kind})
    if signed_in:
        request.add_header('Authorization', f'Bearer {token}')
    began = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=170) as response:
            got, raw = response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        got, raw = error.code, error.read().decode()
    took = time.monotonic() - began
    try:
        answer = json.loads(raw)
        good = got == status and bool(expect(answer)) and not hidden & set(re.findall(r'bld_\d+', raw))
    except (ValueError, KeyError, IndexError, TypeError) as error:
        answer, good = None, False
        raw = f'{error!r} {raw}'
    check(what, good, f'{got} {raw[:400]}', took)
    return answer


def stream(what, query):
    """Read the search stream as the site does, and note when each event arrives."""
    request = urllib.request.Request(BASE + 'parse-query/stream/', data=json.dumps({'query': query}).encode(), headers={
        'Content-Type': 'application/json', 'Accept': 'text/event-stream', 'Authorization': f'Bearer {token}'})
    began, seen, last = time.monotonic(), [], None
    with urllib.request.urlopen(request, timeout=170) as response:
        for line in response:
            if line.startswith(b'event:'):
                seen.append((line.split()[1].decode(), round(time.monotonic() - began, 2)))
            elif line.startswith(b'data:'):
                last = json.loads(line[5:])
    names = [name for name, _ in seen]
    times = sorted({t for _, t in seen})
    check(f'{what}: {seen}', names[-1] == 'final' and 'results' in names and len(last['results']) == 20 and len(times) > 1,
          str(last)[:300], time.monotonic() - began)


def sql(host, database, user, password, statement, args=()):
    with psycopg.connect(host=host, dbname=database, user=user, password=password) as conn:
        return conn.execute(statement, args).fetchall()


web = lambda *a: sql(settings.DATABASES['default']['HOST'], 'user_data', 'make_web_app', 'local', *a)   # noqa: E731
hidden = {i for (i,) in sql(settings.DATABASES['buildings']['HOST'], 'archi_data', 'make_web', 'local',
                            'SELECT canonical_bld_id FROM canonical_v2_buildings WHERE NOT is_publishable')}
s3 = boto3.client('s3', endpoint_url=settings.R2_ENDPOINT_URL, region_name=settings.R2_REGION,
                  aws_access_key_id=settings.R2_ACCESS_KEY_ID, aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY)
began = time.monotonic()
while True:   # a fresh server needs time before it answers
    try:
        urllib.request.urlopen(BASE + 'meta/roles/', timeout=30)
        break
    except (urllib.error.URLError, OSError):
        if time.monotonic() - began > 170:
            raise SystemExit('the server did not answer within 170 s')
        time.sleep(1)
print(f'first answer after {time.monotonic() - began:.0f} s')

token = ''
name, password = f't{secrets.token_hex(6)}', secrets.token_urlsafe(16)
call('refused without signing in', 'GET', 'discovery/', status=401, signed_in=False)
call('new account', 'POST', 'auth/register/', {'id': name, 'password': password, 'consent_accepted': True}, 201, signed_in=False)
signed = call('sign in', 'POST', 'auth/login/', {'handle': name, 'password': password}, expect=lambda d: d['access'], signed_in=False)
token = signed['access']
signed = call('renew the sign-in', 'POST', 'auth/token/refresh/', {'refresh': signed['refresh']}, expect=lambda d: d['access'],
              signed_in=False)
token = signed['access']
found = call('search', 'POST', 'parse-query/', {'query': '일본의 노출 콘크리트 미술관'},
             expect=lambda d: len(d['results']) == 20 and not d['is_fallback'] and d['structured_filters'].get('program') == 'Museum')
stream('search, streamed', 'brutalist concrete museum in Japan')
call('discovery', 'GET', 'discovery/', expect=bool)
call('a hidden building is left out', 'POST', 'images/batch/', {'canonical_bld_ids': ['bld_000001', min(hidden)]},
     expect=lambda d: [c['canonical_bld_id'] for c in d] == ['bld_000001'])
session = call('start swiping', 'POST', 'analysis/sessions/', {
    'name': '', 'filters': found['structured_filters'], 'filter_priority': found['filter_priority'],
    'seed_ids': [c['canonical_bld_id'] for c in found['results']], 'raw_query': '일본의 노출 콘크리트 미술관'}, 201, lambda d: d['next_image'])
path, card, n, slowest, done = f'analysis/sessions/{session["session_id"]}/', session['next_image'], 0, 0, False
began = time.monotonic()
while card and not done and n < 40:   # like what is brutalist, until the server says the taste is found
    like = card['canonical_bld_id'] == '__action_card__' or (card.get('metadata') or {}).get('axis_style') == 'Brutalist' or n % 3 == 0
    request = urllib.request.Request(BASE + path + 'swipes/', data=json.dumps({
        'canonical_bld_id': card['canonical_bld_id'], 'action': 'like' if like else 'dislike', 'idempotency_key': f'k{n}'}).encode(),
        headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {token}'})
    one = time.monotonic()
    try:
        answer = json.load(urllib.request.urlopen(request, timeout=170))
    except urllib.error.HTTPError as error:
        check(f'swipe {n + 1}', False, error.read()[:300])
        break
    slowest, n = max(slowest, time.monotonic() - one), n + 1
    done, card = answer['is_analysis_completed'], answer['next_image']
check(f'{n} swipes until the taste is found, slowest {slowest:.2f} s', done, f'not completed: {str(card)[:200]}', time.monotonic() - began)
call('the result', 'GET', path + 'result/', expect=lambda d: len(d['predicted_images']) == 20 and d['liked_images'])
board = f'projects/{session["project_id"]}/'
call('report text', 'POST', board + 'report/generate/', {}, expect=lambda d: d['final_report']['persona_type'] and d['axis_scores'])
call('report picture', 'POST', board + 'report/generate-image/', {}, expect=lambda d: len(d['image_data']) > 1000)
call('report picture, stored', 'GET', board + 'report-image/', expect=lambda d: d['mime_type'] == 'image/webp')

photo = io.BytesIO()
Image.linear_gradient('L').resize((800, 600)).convert('RGB').save(photo, 'JPEG')
photo = photo.getvalue()
form = b'--x\r\nContent-Disposition: form-data; name="avatar"; filename="a.jpg"\r\nContent-Type: image/jpeg\r\n\r\n' + photo + b'\r\n--x--\r\n'
call('profile photo', 'POST', 'users/me/avatar/', form, kind='multipart/form-data; boundary=x')
[(url,)] = web('SELECT avatar_url FROM accounts_userprofile WHERE display_name = %s', (name,))
size = s3.head_object(Bucket=settings.R2_AVATAR_BUCKET, Key=url.removeprefix(PICTURES))['ContentLength'] if url.startswith(PICTURES) else 0
check(f'its stored address starts with {PICTURES}, {size} bytes are in the store', size > 0, url)

[slot] = call('address for uploading a work', 'POST', 'works/presign/', {'files': [{'content_type': 'image/jpeg', 'file_size': len(photo)}]},
              expect=lambda d: f'%2F{settings.R2_REGION}%2Fs3%2Faws4_request' in d['presign_results'][0]['url'])['presign_results']
with urllib.request.urlopen(urllib.request.Request(slot['url'], method='PUT', data=photo, headers={'Content-Type': 'image/jpeg'})) as put:
    check('upload through that address', put.status == 200)
call('finish the work', 'POST', 'works/', {'title': 'Example', 'program': 'cultural', 'built_status': 'built', 'r2_keys': [slot['key']],
                                           'is_copyright_confirmed': True}, 201, lambda d: d['upload_id'])
time.sleep(4)
call('the work is published with its picture address', 'GET', 'works/', expect=lambda d: d['works'][0]['is_publishable'] and
     d['works'][0]['cover_url'] == settings.WORKS_PUBLIC_BASE_URL + '/' + slot['key'])
print(f'{failed} failed')
raise SystemExit(bool(failed))

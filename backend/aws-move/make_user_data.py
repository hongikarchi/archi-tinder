"""Fill the source's user_data and photo buckets with made-up rows and files. Runs in the API image, after `migrate`.

Row counts of the three big tables are those measured in docs/research/2026-12-aws-move/database.md. Every other table
gets some rows as well, so that the compare has something to compare. Same shape on every run, random bytes in the photos.
"""
import base64
import datetime as dt
import os
import random
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor

import boto3
import django

sys.path.insert(0, '/app')
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings'
django.setup()
from django.apps import apps  # noqa: E402
from django.db import DataError, IntegrityError, connection, models, transaction  # noqa: E402

rng = random.Random(7)
OLD_BASE = 'https://pub-old.example.com'   # where the old store served profile photos
PHOTOS = int(os.getenv('PHOTOS', '1500'))
ROWS = {'user': 300, 'userprofile': 300, 'project': 221, 'analysissession': 142, 'sessionevent': 9187, 'swipeevent': 1500,
        'notification': 800, 'office': 400, 'officeprojectlink': 600, 'message': 500}
AWKWARD = ['서울 마당집', 'it\'s "quoted" \\ back', 'tab\tand\nnewline', '🏛️ 漢字', '', ' leading and trailing ', "'; DROP TABLE x; --"]


def moment():
    zone = dt.timezone(dt.timedelta(hours=rng.choice([-9, 0, 9, 5.5])))
    return dt.datetime(2026, 1, 1, tzinfo=zone) + dt.timedelta(microseconds=rng.randrange(10**6 * 86400 * 350))


def blob(size):
    return base64.b64encode(rng.randbytes(size * 3 // 4)).decode()


def some_json():
    return rng.choice([{}, [], None, {'한글': rng.choice(AWKWARD), 'n': rng.random(), 'big': 2**70, 'none': None, 'list': [1, [2.50, 'x']]}])


def value(field, n, seen):
    if field.is_relation:
        pool = seen[field.related_model]
        if field.unique:
            return pool[n] if n < len(pool) else None
        return None if (field.null and rng.random() < .2) or not pool else rng.choice(pool)
    if field.null and rng.random() < .3:
        return None
    if field.choices:
        return rng.choice([c[0] for c in field.choices])
    if isinstance(field, models.UUIDField):
        return uuid.UUID(int=rng.getrandbits(128), version=4)
    if isinstance(field, models.JSONField):
        made = some_json()
        return made if made is not None or field.null else {}
    if isinstance(field, models.DateTimeField):
        return moment()
    if isinstance(field, models.DateField):
        return moment().date()
    if isinstance(field, models.BooleanField):
        return rng.random() < .5
    if isinstance(field, models.FloatField):
        return rng.uniform(-1, 1)
    if isinstance(field, models.IntegerField):
        return rng.randrange(0, 2000)
    if isinstance(field, models.GenericIPAddressField):
        return f'192.0.2.{n % 250}'
    if isinstance(field, models.URLField):
        return f'https://example.com/{n}/{rng.getrandbits(32):x}'
    if isinstance(field, models.EmailField):
        return f'user{n}@example.com'
    if isinstance(field, (models.CharField, models.TextField)):
        made = f'{n} {rng.getrandbits(48):x}' if field.unique else rng.choice(AWKWARD)
        return made[:field.max_length] if field.max_length else made + ' 긴 글' * rng.choice([0, 0, 0, 400])
    raise TypeError(f'no made-up value for {field}')


def special(name, row, n):
    """The columns whose size or meaning matters."""
    if name == 'project':
        row.report_image, row.report_image_mime = blob(44_000), 'image/webp'
    elif name == 'analysissession':
        row.like_vectors = [{'round': r, 'embedding': [rng.gauss(0, .05) for _ in range(384)]} for r in range(5)]
    elif name == 'sessionevent':
        row.payload = {'rank': n, 'id': f'bld_{n:06d}', 'note': rng.choice(AWKWARD), 'trace': f'{rng.getrandbits(900):x}'}
    elif name == 'userprofile':
        row.avatar_url = [f'{OLD_BASE}/avatars/{rng.getrandbits(128):032x}.webp', 'https://lh3.example.com/google/photo.jpg',
                          'http://k.example.net/kakao.jpg', None, '', f'{OLD_BASE}.evil.example/avatars/x.webp'][n % 6]
    elif name == 'work':
        folder = f'works/{row.owner_id}/{rng.getrandbits(80):x}'
        row.r2_keys = [f'{folder}_{k}.webp' for k in ('cover', 1, 2)]
        row.cover_r2_key = row.r2_keys[0] if n % 2 else ''


def fill():
    seen = {}
    todo = [m for m in apps.get_models() if m._meta.managed and not m._meta.proxy]
    while todo:   # parents before children
        model = next(m for m in todo if all(f.related_model in seen or f.related_model is m for f in m._meta.fields if f.is_relation))
        todo.remove(model)
        name = model._meta.model_name
        seen[model] = list(model.objects.order_by('pk').values_list('pk', flat=True))   # content types and the like
        if seen[model]:
            continue
        # Offices keep no row here: `sync_offices` would. One table and its sequence stay empty on purpose.
        for n in range(0 if name == 'logentry' else ROWS.get(name, 200)):
            row = model()
            for field in model._meta.fields:
                if not isinstance(field, models.AutoField):
                    setattr(row, field.attname, value(field, n, seen))
            special(name, row, n)
            try:
                with transaction.atomic():
                    row.save_base(raw=True, force_insert=True)   # raw: no signals, no automatic times
                seen[model].append(row.pk)
            except (IntegrityError, DataError):   # a made-up pair that a rule forbids; take the next
                continue
        print(f'{model._meta.db_table:45} {len(seen[model])}', flush=True)
    with connection.cursor() as cur:   # sequences ahead of the highest id, as after deletes and failed inserts
        cur.execute("SELECT setval('accounts_userprofile_id_seq', 5000), setval('recommendation_sessionevent_id_seq', 123456, false)")


def photos():
    s3 = boto3.client('s3', endpoint_url=os.environ['R2_ENDPOINT_URL'], region_name='auto',
                      aws_access_key_id=os.environ['R2_ACCESS_KEY_ID'], aws_secret_access_key=os.environ['R2_SECRET_ACCESS_KEY'])
    profile, work = apps.get_model('accounts.UserProfile'), apps.get_model('works.Work')
    avatars, works = os.environ['R2_AVATAR_BUCKET'], os.environ['R2_WORKS_BUCKET']
    for bucket in (avatars, works):
        s3.create_bucket(Bucket=bucket)
    year = 'public, max-age=31536000, immutable'
    files = [(avatars, u[len(OLD_BASE) + 1:], rng.randrange(20_000, 90_000), 'image/webp', year)
             for u in profile.objects.filter(avatar_url__startswith=OLD_BASE + '/').values_list('avatar_url', flat=True)]
    files += [(works, key, rng.randrange(200_000, 1_300_000), 'image/webp', None)
              for keys in work.objects.values_list('r2_keys', flat=True) for key in keys]
    files += [(works, 'works/한글 이름/사진 1 (최종).jpg', 300_000, 'image/jpeg', None), (works, 'works/a b/c+d&e=f%20g.png', 5_000, 'image/png', None),
              (works, 'works/empty.webp', 0, 'image/webp', None), (avatars, 'avatars/empty.webp', 0, 'image/webp', year),
              (works, 'works/no-type', 1_000, None, 'no-cache'), (works, 'works/large.tif', 230_000_000, 'image/tiff', None)]
    files += [(works, f'works/more/{n:05d}.webp', rng.randrange(200_000, 1_300_000), 'image/webp', None)
              for n in range(PHOTOS - len(files))]

    def put(file):
        bucket, key, size, kind, cache = file
        headers = {'ContentType': kind} if kind else {}
        if cache:
            headers['CacheControl'] = cache
        s3.put_object(Bucket=bucket, Key=key, Body=os.urandom(size), **headers)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(put, files))
    print(f'{len(files)} photos, {sum(f[2] for f in files)} bytes')


fill()
photos()

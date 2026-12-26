"""The parser of the text that people paste.   python settings_test.py"""
import contextlib
import io
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / 'server'))
import settings  # noqa: E402

GOOD = {
    'A=1': '1', 'A="1"': '1', "A='1'": '1', 'A=': '', 'A=""': '', '  A = x  ': 'x', 'export A=x': 'x', '\ufeffA=x': 'x', 'A=x\r': 'x',
    'A=a=b==': 'a=b==', 'A="a=b#c$d"': 'a=b#c$d', 'A=a#b$c': 'a#b$c', 'A=a # why': 'a', 'A=#x': '', 'A="a" # why': 'a',
    "A='a\"b'": 'a"b', 'A="a\'b"': "a'b", 'A="a\\"b"': 'a"b', 'A="a\\\\b"': 'a\\b', "A='a\\b'": 'a\\b', 'A=a\\b': 'a\\b', 'A="\\$x"': '$x',
    'A="{"k": 1}"': '{"k": 1}', 'A={"k": 1}': '{"k": 1}', 'A="postgresql://u:p%40@h/db?x=1&y=2"': 'postgresql://u:p%40@h/db?x=1&y=2',
    'A=한글 값': '한글 값', 'A=first\nA=second': 'second', '# note\n\nA=x\n\n': 'x', 'A=${{Redis.REDIS_URL}}': '${{Redis.REDIS_URL}}',
    '{"A": "x=\\"1\\""}': 'x="1"', '{"A": 5}': '5', 'B=1\rA=x\rC=2': 'x',
}
BAD = {'A="unfinished': 'A: its closing quote', 'no equals sign s3cret': 'line 1 is not', 'A=x\n9B=s3cret': 'line 2 is not',
       'A="two\nlines s3cret"': 'A: its closing quote', 'A="two\\nlines s3cret"': 'A: a value with several lines', '{"A": s3cret': 'starts like JSON'}

for text, wanted in GOOD.items():
    got = settings.parse(text)['A']
    assert got == wanted, f'{text!r}: {got!r}, not {wanted!r}'
for text, words in BAD.items():
    try:
        settings.parse(text)
        raise AssertionError(f'{text!r} was accepted')
    except SystemExit as stop:
        assert words in str(stop) and 's3cret' not in str(stop), stop

names = ['A', 'B', 'DJANGO_SECRET_KEY']
assert settings.lacking({'A': 'x${{B}}', 'DJANGO_SECRET_KEY': 'x' * 49}, names) == [
    'B: missing', 'A: still a Railway reference, paste its value instead',
    'DJANGO_SECRET_KEY: shorter than 50 characters, the API does not start with it']
assert settings.lacking({'A': '1', 'B': '2', 'DJANGO_SECRET_KEY': 'x' * 50}, names) == []
assert settings.direct('ep-a-1-pooler.ap-southeast-1.aws.neon.tech') == 'ep-a-1.ap-southeast-1.aws.neon.tech'
assert settings.direct('ep-a-1.ap-southeast-1.aws.neon.tech') == 'ep-a-1.ap-southeast-1.aws.neon.tech'

# A secret that is not there: AWS answers "access denied" to a role that names its secrets, moto "not found"
for error, missing in {'ResourceNotFoundException': True, 'AccessDeniedException': True, 'ExpiredTokenException': False}.items():
    settings.subprocess.run = lambda *_, error=error, **__: types.SimpleNamespace(returncode=254, stdout='', stderr=f'({error}) when calling')
    for missing_ok in (True, False):
        try:
            assert settings.secret('x', missing_ok) is None and missing and missing_ok
        except SystemExit as stop:
            assert not (missing and missing_ok) and ('there is no secret' in str(stop)) == missing, stop

# What the container would get when Railway's text is there, half there, or not there at all
places = {'DATABASE': 'db', 'SITE': 'https://s', 'PICTURES': 'https://p', 'AVATARS': 'a', 'WORKS': 'w'}
settings.os.environ.update(places)
settings.write = lambda path, env: written.update(env)
pasted = {'app-bucket-key': '{"id": "i", "secret": "s"}'}
settings.secret = lambda name, missing_ok=False: pasted.get(name) if name in pasted or missing_ok else 'password'
for text in (None, 'GEMINI_API_KEY=k\nHF_TOKEN=${{x.y}}\nOWN=${{z}}\nRAILWAY_X=1', ''.join(f'{n}={"v" * 50}\n' for n in settings.NEEDED)):
    written, said = {}, io.StringIO()
    pasted.pop('railway-env', None)
    if text is not None:
        pasted['railway-env'] = text
    with contextlib.redirect_stdout(said):
        settings.api('file')
    assert len(written['DJANGO_SECRET_KEY']) >= 50 and written['ALLOWED_HOSTS'] == 's' and written['R2_REGION'] == 'ap-northeast-2'
    assert not any('${{' in v or n.startswith('RAILWAY_') for n, v in written.items())
    assert written['DJANGO_SECRET_KEY'] not in said.getvalue()
    assert all((f'{n}: missing' in said.getvalue()) != (n in written) for n in settings.NEEDED if n not in ('DJANGO_SECRET_KEY', 'HF_TOKEN'))
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            settings.api('file', 'strict')
            assert text and 'OWN' not in text
        except SystemExit:
            assert text is None or 'OWN' in text

# The owner's login for migrations, and the two values that go into the site
written = {}
pasted.update({'railway-env': ''.join(f'{n}={"v" * 50}\n' for n in settings.NEEDED), 'db-admin': 'owner'})
with contextlib.redirect_stdout(io.StringIO()):
    settings.migrate('file')
assert (written['DB_USER'], written['DB_PASSWORD'], written['BUILDINGS_DB_USER']) == ('archi_admin', 'owner', 'make_web')
assert written['KAKAO_REDIRECT_URIS'] == 'https://s/auth/kakao/callback'
print(f'{len(GOOD) + len(BAD)} texts, and the settings with and without Railway: ok')

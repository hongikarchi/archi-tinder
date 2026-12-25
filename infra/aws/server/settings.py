"""Turn the secrets into settings files that only root can read. Prints names, never values.

    settings.py check               what is missing in what was pasted, or is still a Railway reference
    settings.py api FILE [strict]   settings of the API container: Railway's, with those of AWS on top. What Railway's text
                                    lacks is named and left out; "strict" stops instead
    settings.py migrate FILE        the same with the login that owns the tables
    settings.py databases FILE      settings of backend/aws-move for making the empty databases. They do not lead to Neon
    settings.py move FILE           settings of backend/aws-move for the copy: Neon and R2 as the source
    settings.py site                the two values that every visitor's browser gets anyway
    settings.py mask DIR            stdin to stdout, with every secret of DIR/*.env blotted out

The addresses of the stacks come in the environment: SITE, PICTURES, DATABASE, AVATARS, WORKS (archi.sh sends them).
Runs on the server: Python 3.9, standard library, the aws command with the server's own role.
"""
import glob
import json
import os
import re
import secrets
import subprocess
import sys

REGION = 'ap-northeast-2'
S3 = f'https://s3.{REGION}.amazonaws.com'
# What the code cannot do without in production, and what the move reads from Railway's settings.
NEEDED = ['DJANGO_SECRET_KEY', 'GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET', 'LLM_PROVIDER', 'GEMINI_API_KEY', 'OPENAI_API_KEY', 'HF_TOKEN']
NEEDED_TO_MOVE = ['DB_HOST', 'DB_NAME', 'BUILDINGS_DB_HOST', 'BUILDINGS_DB_NAME', 'R2_ENDPOINT_URL', 'R2_ACCESS_KEY_ID',
                  'R2_SECRET_ACCESS_KEY', 'R2_AVATAR_BUCKET', 'AVATAR_PUBLIC_BASE_URL']
# Read by the code too, but it runs without them: with a default, or with one feature off.
OPTIONAL = ['ADMIN_EMAILS', 'R2_WORKS_BUCKET', 'WORKS_PUBLIC_BASE_URL', 'OPENAI_TEXT_MODEL', 'OPENAI_REASONING_EFFORT',
            'LLM_IMAGE_PROVIDER', 'OPENAI_IMAGE_MODEL', 'OPENAI_IMAGE_QUALITY', 'GEMINI_TEXT_MODEL',
            'GEMINI_TEXT_MODEL_FALLBACK', 'GEMINI_IMAGE_MODEL', 'GEMINI_IMAGE_MODEL_FALLBACK', 'GEMINI_IMAGE_FORMAT',
            'TYPESAFE_API_KEY', 'JEV_MODEL', 'JEV_TIMEOUT_SECONDS', 'PREWARM_ENABLED', 'PERF_TIMING_ENABLED', 'MESSAGING_ENABLED',
            'FOLLOW_ENABLED',
            'GITHUB_REPO', 'GITHUB_TOKEN', 'OPENAI_ADMIN_KEY', 'CLOUDFLARE_API_TOKEN', 'CLOUDFLARE_ACCOUNT_ID', 'DEV_LOGIN_SECRET',
            'KAKAO_CLIENT_ID', 'KAKAO_CLIENT_SECRET', 'NAVER_CLIENT_ID', 'NAVER_CLIENT_SECRET', 'DB_POOL_ENABLED', 'DB_POOL_MIN_SIZE',
            'DB_POOL_TIMEOUT']


def secret(name, missing_ok=False):
    got = subprocess.run(['aws', 'secretsmanager', 'get-secret-value', '--region', REGION, '--secret-id', f'archi/{name}',
                          '--query', 'SecretString', '--output', 'json'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if got.returncode == 0:
        return json.loads(got.stdout)
    # The role names each secret, so for one that does not exist AWS says "access denied", not "not found"
    if 'ResourceNotFoundException' in got.stderr or 'AccessDeniedException' in got.stderr:
        if missing_ok:
            return None
        sys.exit(f'STOPPED: there is no secret archi/{name} in Seoul yet (or the server may not read it)')
    sys.exit(f'STOPPED: the secret archi/{name} cannot be read: {got.stderr.strip().splitlines()[-1]}')


def password(name, missing_ok=False):
    """A secret that is one bare password."""
    value = secret(name, missing_ok)
    if value is None:
        return None
    value = value.strip()
    if not value or len(value.split()) > 1 or value.startswith('{'):
        sys.exit(f'STOPPED: archi/{name} must hold the password and nothing else (tab "Plaintext")')
    return value


def parse(text):
    """Railway's Raw Editor text, or the same as JSON, as {name: value}. Problems are told by name or line number only."""
    if text.lstrip('\ufeff \t\r\n').startswith('{'):
        try:
            return {k: v if isinstance(v, str) else json.dumps(v) for k, v in json.loads(text.lstrip('\ufeff')).items()}
        except ValueError:
            sys.exit('STOPPED: archi/railway-env starts like JSON but is none. Paste the text of the ENV tab again')
    found, bad = {}, []
    for number, line in enumerate(text.lstrip('\ufeff').replace('\r', '\n' if '\n' not in text else '').split('\n'), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        entry = re.match(r'(?:export\s+)?([A-Za-z_]\w*)\s*=\s*(.*)$', line)
        if not entry:
            bad.append(f'line {number} is not NAME=value')
            continue
        name, value = entry.groups()
        if value[:1] in ('"', "'", '`'):
            quote = value[0]
            whole = re.match(rf'{quote}((?:[^{quote}\\]|\\.)*){quote}\s*(?:#.*)?$', value)
            if whole:
                value = whole[1]
            elif len(value) > 1 and value.endswith(quote):   # quotes inside that nobody marked, such as "{"a": 1}"
                value = value[1:-1]
            else:
                bad.append(f'{name}: its closing quote is missing, or its value has several lines')
                continue
            if quote == '"':
                value = re.sub(r'\\(["\\$n])', lambda m: '\n' if m[1] == 'n' else m[1], value)
        else:
            value = re.sub(r'(^|\s+)#.*$', '', value)
        if '\n' in value:
            bad.append(f'{name}: a value with several lines cannot be handed to the server')
            continue
        found[name] = value
    if bad:
        sys.exit('STOPPED: archi/railway-env cannot be read:\n    ' + '\n    '.join(bad))
    return found


def is_open(value):
    return '${{' in value


def neon_login(which=''):
    """Who reads Neon: archi_move_reader, or without its secret the owner. Sessions are read-only either way (common.pg_env)."""
    reader = password(f'neon-reader{which}', missing_ok=True)
    return ('archi_move_reader', reader) if reader else ('neondb_owner', password(f'neon-owner{which}'))


def lacking(env, names):
    return ([f'{n}: missing' for n in names if not env.get(n)]
            + [f'{n}: still a Railway reference, paste its value instead' for n in names if is_open(env.get(n, ''))]
            + [f'{n}: shorter than 50 characters, the API does not start with it' for n in names
               if n == 'DJANGO_SECRET_KEY' and 0 < len(env.get(n, '')) < 50 and not is_open(env[n])])


def railway(names, strict=True):
    text = secret('railway-env', missing_ok=not strict)
    if text is None:
        print('there is no secret archi/railway-env yet (or the server may not read it)')
    env = parse(text or '')
    if env.get('LLM_PROVIDER') == 'gemini':
        names = [n for n in names if n != 'OPENAI_API_KEY']
    wrong = lacking(env, names)
    if not strict:
        if wrong:
            print('the API starts without these, for a trial only. In archi/railway-env\n    ' + '\n    '.join(wrong))
        return {n: v for n, v in env.items() if not any(w.startswith(f'{n}: ') for w in wrong)}
    for name, expected in (('DB_NAME', 'user_data'), ('BUILDINGS_DB_NAME', 'archi_data')):
        if name in names and env.get(name) and env[name] != expected:
            wrong.append(f'{name}: is not {expected}, which every script here expects')
    if wrong:
        sys.exit('STOPPED: in archi/railway-env\n    ' + '\n    '.join(wrong))
    return env


def direct(host):
    """Neon's pooled address ends its first part in -pooler. pg_dump and session settings need the direct one."""
    first, _, rest = host.partition('.')
    return f"{first[:-len('-pooler')] if first.endswith('-pooler') else first}.{rest}"


def write(path, settings):
    for name, value in settings.items():
        if re.search(r'[\r\n\0]', value):
            sys.exit(f'STOPPED: {name}: a value with several lines cannot be handed over')
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as f:
        f.writelines(f'{n}={v}\n' for n, v in settings.items())
    print(f'{len(settings)} settings written to {path}')


def check():
    env = railway(NEEDED + NEEDED_TO_MOVE)
    print('archi/railway-env: everything that is needed is there')
    for name in OPTIONAL:
        if is_open(env.get(name, '')):
            sys.exit(f'STOPPED: in archi/railway-env\n    {name}: still a Railway reference, paste its value instead')
    unset = [n for n in OPTIONAL if n not in env]
    print(f"not there: {', '.join(unset) or 'nothing'}\n"
          '    That is right if they are not on the Variables page of Railway either. Sealed ones are on that page but not in the '
          'Raw Editor: add those.')
    for name, login in (('DB_USER', 'make_web_app'), ('BUILDINGS_DB_USER', 'make_web')):
        if env.get(name) != login:
            print(f'note: {name} is not {login}. Only the way back after the switch expects that name on Neon')
    two = direct(env['DB_HOST']) != direct(env['BUILDINGS_DB_HOST'])
    if two:
        print('The two databases are on two Neon servers: neon-reader.sql is needed on both, and two secrets.')
    for which in ('', '-buildings') if two else ('',):
        print(f'Neon is read as {neon_login(which)[0]}{which and ", archi_data"}: its password is there')


def api_settings(strict):
    env = {n: v for n, v in railway(NEEDED, strict == 'strict').items() if not n.startswith('RAILWAY_')}
    if 'DJANGO_SECRET_KEY' not in env:
        env['DJANGO_SECRET_KEY'] = secrets.token_urlsafe(50)
        print('DJANGO_SECRET_KEY: a random one until Railway\'s is there')
    key = json.loads(secret('app-bucket-key'))
    env.update({
        'DB_HOST': os.environ['DATABASE'], 'DB_PORT': '5432', 'DB_NAME': 'user_data', 'DB_USER': 'make_web_app',
        'DB_PASSWORD': password('make-web-app'), 'DB_SSLMODE': 'require',
        'BUILDINGS_DB_HOST': os.environ['DATABASE'], 'BUILDINGS_DB_PORT': '5432', 'BUILDINGS_DB_NAME': 'archi_data',
        'BUILDINGS_DB_USER': 'make_web', 'BUILDINGS_DB_PASSWORD': password('make-web'), 'BUILDINGS_DB_SSLMODE': 'require',
        'DB_POOL_MAX_SIZE': '6', 'REDIS_URL': 'redis://redis:6379/0', 'PORT': '8000', 'DJANGO_DEBUG': 'False',
        'ALLOWED_HOSTS': os.environ['SITE'].replace('https://', ''), 'CORS_ALLOWED_ORIGINS': os.environ['SITE'],
        'R2_ENDPOINT_URL': S3, 'R2_REGION': REGION, 'R2_ACCESS_KEY_ID': key['id'], 'R2_SECRET_ACCESS_KEY': key['secret'],
        'R2_AVATAR_BUCKET': os.environ['AVATARS'], 'AVATAR_PUBLIC_BASE_URL': os.environ['PICTURES'],
        'R2_WORKS_BUCKET': os.environ['WORKS'], 'WORKS_PUBLIC_BASE_URL': os.environ['PICTURES'],
        'KAKAO_REDIRECT_URIS': os.environ['SITE'] + '/auth/kakao/callback',
    })
    for name in [n for n, v in env.items() if is_open(v)]:
        if strict and name in OPTIONAL:
            sys.exit(f'STOPPED: in archi/railway-env\n    {name}: still a Railway reference, paste its value instead')
        print(f'left out, a Railway reference: {name}')
        del env[name]
    return env


def api(path, strict=''):
    write(path, api_settings(strict))


def migrate(path):
    write(path, {**api_settings('strict'), 'DB_USER': 'archi_admin', 'DB_PASSWORD': password('db-admin')})


def target():
    admin = password('db-admin')
    return {
        'TARGET_DB_HOST': os.environ['DATABASE'], 'TARGET_DB_PORT': '5432', 'TARGET_DB_SSLMODE': 'require',
        'TARGET_DB_READER': 'archi_admin', 'TARGET_DB_READER_PASSWORD': admin,
        'TARGET_DB_ADMIN': 'archi_admin', 'TARGET_DB_ADMIN_PASSWORD': admin,
        'TARGET_DB_LOGIN_PASSWORD_MAKE_WEB_APP': password('make-web-app'), 'TARGET_DB_LOGIN_PASSWORD_MAKE_WEB': password('make-web'),
        'TARGET_DB_LOGIN_PASSWORD_MAKE_DB_LOADER': password('make-db-loader'),
    }


def databases(path):
    nowhere = {'SOURCE_DB_HOST': 'neon.invalid', 'SOURCE_DB_PORT': '1', 'SOURCE_FILES_URL': 'http://r2.invalid', 'TARGET_FILES_URL': S3}
    write(path, {**nowhere, **target()})


def move(path):
    env = railway(NEEDED_TO_MOVE)
    key = json.loads(secret('app-bucket-key'))
    buckets = [(env[n], os.environ[to]) for n, to in (('R2_AVATAR_BUCKET', 'AVATARS'), ('R2_WORKS_BUCKET', 'WORKS')) if env.get(n)]
    login, login_password = neon_login()
    settings = {
        **target(),
        'SOURCE_DB_HOST': direct(env['DB_HOST']), 'SOURCE_DB_PORT': env.get('DB_PORT') or '5432', 'SOURCE_DB_SSLMODE': 'require',
        'SOURCE_DB_READER': login, 'SOURCE_DB_READER_PASSWORD': login_password,
        # The app's own R2 key. Only the way back writes with it.
        'SOURCE_FILES_URL': env['R2_ENDPOINT_URL'], 'SOURCE_FILES_PROVIDER': 'Cloudflare', 'SOURCE_FILES_REGION': 'auto',
        'SOURCE_FILES_KEY': env['R2_ACCESS_KEY_ID'], 'SOURCE_FILES_SECRET': env['R2_SECRET_ACCESS_KEY'],
        'SOURCE_FILES_BUCKETS': ','.join(a for a, _ in buckets),
        'TARGET_FILES_URL': S3, 'TARGET_FILES_PROVIDER': 'AWS', 'TARGET_FILES_REGION': REGION,
        'TARGET_FILES_KEY': key['id'], 'TARGET_FILES_SECRET': key['secret'],
        'TARGET_FILES_BUCKETS': ','.join(b for _, b in buckets),
        'OLD_PICTURES': env['AVATAR_PUBLIC_BASE_URL'].rstrip('/'),
    }
    buildings = direct(env['BUILDINGS_DB_HOST'])
    two = buildings != settings['SOURCE_DB_HOST']
    if two:
        settings['SOURCE_DB_HOST_ARCHI_DATA'] = buildings
        settings['SOURCE_DB_READER_ARCHI_DATA'], settings['SOURCE_DB_READER_PASSWORD_ARCHI_DATA'] = neon_login('-buildings')
    owner = password('neon-owner', missing_ok=True)   # needed for the way back after the switch
    if owner:
        settings.update({'SOURCE_DB_ADMIN': 'neondb_owner', 'SOURCE_DB_ADMIN_PASSWORD': owner,
                         'SOURCE_DB_LOGIN_PASSWORD_MAKE_WEB_APP': env.get('DB_PASSWORD', ''),
                         'SOURCE_DB_LOGIN_PASSWORD_MAKE_WEB': env.get('BUILDINGS_DB_PASSWORD', '')})
        if two:
            settings['SOURCE_DB_ADMIN_PASSWORD_ARCHI_DATA'] = password('neon-owner-buildings')
    write(path, settings)


def mask(folder):
    """A last net: no program here should print a secret, but an error message might quote one."""
    for line in sys.stdin:
        for path in glob.glob(f'{folder}/*.env'):
            with open(path, encoding='utf-8') as f:
                for name, _, value in (entry.rstrip('\n').partition('=') for entry in f):
                    if re.search('KEY|SECRET|PASSWORD|TOKEN', name) and len(value) > 5:
                        line = line.replace(value, f'<{name}>')
        sys.stdout.write(line)
        sys.stdout.flush()


if __name__ == '__main__':
    what, *rest = sys.argv[1:]
    if what == 'site':
        env = railway(['GOOGLE_CLIENT_ID', 'KAKAO_CLIENT_ID'], strict=False)
        print(f"VITE_GOOGLE_CLIENT_ID={env.get('GOOGLE_CLIENT_ID', '')}\nVITE_KAKAO_REST_KEY={env.get('KAKAO_CLIENT_ID', '')}")
    else:
        {'check': check, 'api': api, 'migrate': migrate, 'databases': databases, 'move': move, 'mask': mask}[what](*rest)

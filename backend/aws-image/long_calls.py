"""How long can one call take, and what is left of it when CloudFront hangs up first?

Every case runs three times at the same moment: straight to the server, through 30 s, through 120 s. About 3 minutes.
The late answers come from stub.py; the marker CASE-<name>-<run> gets there through the text the server sends anyway.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

import django
import psycopg

os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings'
django.setup()
from django.contrib.auth.models import User  # noqa: E402
from rest_framework_simplejwt.tokens import RefreshToken  # noqa: E402

from apps.accounts.models import UserProfile  # noqa: E402
from apps.recommendation.models import Project  # noqa: E402

ADDRESS = {'direct': 'http://api-long:8000', 'at30': 'http://edge:8030', 'at120': 'http://edge:8120'}
CASES = ([('report text', c) for c in ('normal', 'slow', 'retry', 'dead', 'worst')]
         + [('report picture', c) for c in ('pnormal', 'pslow', 'pretry', 'pdead', 'pworst')]
         + [('search', c) for c in ('normal', 'slow', 'retry', 'dead')]
         + [('search stream', c) for c in ('slow', 'dead', 'error')])
stamp = uuid.uuid4().hex[:6]
buildings = psycopg.connect(host='source-db', dbname='archi_data', user='neondb_owner', password='local', autocommit=True)
free = [i for (i,) in buildings.execute('SELECT canonical_bld_id FROM canonical_v2_buildings WHERE is_publishable ORDER BY 1 DESC LIMIT 100')]


def prepare(n, kind, case, run):
    marker = f'CASE-{case}-{run}{stamp}{kind[-1]}'
    user = User.objects.create(username=f'{stamp}{n}')
    profile, _ = UserProfile.objects.get_or_create(user=user, defaults={'display_name': f'{stamp}{n}'})
    project, body = None, {}
    if kind.startswith('report'):
        project = Project.objects.create(user=profile, name=marker, liked_ids=[{'id': free[n], 'intensity': 1.0}])
        path = f'projects/{project.project_id}/report/generate{"-image" if kind == "report picture" else ""}/'
        if kind == 'report picture':
            project.final_report = {'persona_type': marker, 'one_liner': marker, 'description': marker}
            project.save()
        else:
            buildings.execute('UPDATE canonical_v2_buildings SET visual_description = %s WHERE canonical_bld_id = %s', (marker, free[n]))
    else:
        path, body = 'parse-query/' + ('stream/' if kind == 'search stream' else ''), {'query': f'museum {marker}'}
    return project, urllib.request.Request(f'{ADDRESS[run]}/api/v1/{path}', data=json.dumps(body).encode(), headers={
        'Content-Type': 'application/json', 'Authorization': f'Bearer {RefreshToken.for_user(user).access_token}'})


def measure(request):
    began, events = time.monotonic(), []
    try:
        with urllib.request.urlopen(request, timeout=240) as response:
            for line in response:
                if line.startswith(b'event:'):
                    events.append(line.split()[1].decode())
            what = str(response.status)
    except urllib.error.HTTPError as error:
        what = str(error.code)
    except Exception as error:   # the connection was cut in the middle of an answer
        what = type(error).__name__
    return f'{what}{"" if not events else " " + events[-1]} {time.monotonic() - began:.1f} s'


jobs = [(kind, case, run) for kind, case in CASES for run in ADDRESS]
ready = [prepare(n, *job) for n, job in enumerate(jobs)]
print(f'{len(jobs)} calls at once', flush=True)
began = time.monotonic()
with ThreadPoolExecutor(len(jobs)) as pool:
    results = list(pool.map(measure, [request for _, request in ready]))
time.sleep(5)
print(f'done after {time.monotonic() - began:.0f} s\n')
print('| Call | Case | Straight to the server | Through 30 s | Through 120 s | Stored (straight, 30 s, 120 s) |\n|---|---|---|---|---|---|')
for k in range(0, len(jobs), 3):
    stored = []
    for project, _ in ready[k:k + 3]:
        if project:
            project.refresh_from_db()
            stored.append('yes' if (project.report_image if 'picture' in jobs[k][0] else project.final_report) else 'no')
    print(f'| {jobs[k][0]} | {jobs[k][1]} | ' + ' | '.join(results[k:k + 3]) + f' | {", ".join(stored) or "-"} |')
buildings.execute("UPDATE canonical_v2_buildings SET visual_description = 'A made-up building.' WHERE visual_description LIKE 'CASE-%%'")
sys.stdout.flush()

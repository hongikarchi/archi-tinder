# Joined rehearsal: Make Web and Make DB in one repository

**Date** 2026-12-25 · **Branch** `feature/claude-joined-rehearsal` (local only, never pushed) · **Base** `origin/develop` 8b30112

Verdict: the joined repository works. Every check passes. 12 Make DB tests are skipped here (c245ac3): they need data files
that exist only on the office PC. They fail the same way in the original repository.

Background and the choice of method: [README.md](README.md). This file records what was run and seen.

## 한국어 요약

| 확인한 것 | 결과 |
|---|---|
| Make DB를 `pipeline/` 폴더로 합치기 | 파일이 원본과 완전히 같고, 292개 작업 기록이 모두 보입니다 |
| 다른 두 작업 합치기 | 충돌 없음 |
| 화면 검사 | 331개 모두 통과 |
| 서버 검사 | 2,763개 통과, 실패 0개. 4번 연속 같은 결과이고, 서버 이미지 안에서도 같습니다 |
| Make DB 검사 | 1,328개 통과, 12개 실패. 12개는 사무실 PC에만 있는 파일이 필요합니다 |
| 이 PC에서 서버 실행 | 데이터베이스 서버 1대에 두 데이터베이스를 넣고 회원가입, 검색, 추천까지 확인했습니다 |
| 확인하지 못한 것 | 유료 AI 기능, 구글·카카오·네이버 로그인, 사진 올리기 |

## 1. What was merged

| Order | Commit | What | Conflicts |
|---|---|---|---|
| 1 | 06b05b0 | Make DB, `reference-crawling` `main` 8fd0f51, at `pipeline/` with history | none |
| 2 | 56f6feb, 0af1871 | Documents of the first rehearsal, cherry-picked (260489a, f17a38d) | none |
| 3 | dfd4eaa | [commit-map.txt](commit-map.txt), old to new ids | – |
| 4 | c3bcfcf | merge `feature/claude-ui-small-fixes` (853a5a6) | none |
| 5 | 39b264a | merge `feature/claude-aws-move-prep` (14553bc) | none |
| 6 | 8627963 | fix: two intermittent backend tests (§3) | – |
| 7 | b1ce212 | fix: two hash-pinned Make DB files (§4) | – |
| 8 | 2575d53 | container trial files (§6) | – |
| 9 | 6d3bc1b | fix: the trial's role script works for an RDS-like admin (§6) | – |
| 10 | 942eb98 | the trial checker compares with its seed (§6) | – |
| 11 | cb973b1 | fix: that script works for an admin of any name (§6) | – |
| 12 | 60a499b | the trial checker compares the match counts too (§6) | – |

Every other commit changes documents only.

### Repeat the import

git-filter-repo 2.47.0, outside the repository (`$W` is an empty folder):

```bash
git clone --bare https://github.com/hongikarchi/reference-crawling $W/src.git
git -C $W/src.git update-ref refs/heads/main 8fd0f51      # main will move once the office PC's commits are pushed
git clone --bare $W/src.git $W/rewrite.git
(cd $W/rewrite.git && git filter-repo --force --to-subdirectory-filter pipeline)
# in the archi-tinder worktree, on a feature branch:
git fetch --no-tags $W/rewrite.git main
git merge --no-ff --allow-unrelated-histories FETCH_HEAD
```

The old-to-new map is `$W/rewrite.git/filter-repo/commit-map`. Repeating this in a throwaway clone gave the same
rewritten `main`, 51fa9c5, and the same tree.

### Verify the import

| Check | Command | Seen |
|---|---|---|
| Same files | `git rev-parse 06b05b0:pipeline` equals `git -C $W/src.git rev-parse main^{tree}` | both 34bcedfd6aea292619107c8f15744cc1ae131b72 |
| Nothing else touched | `git diff --name-only 06b05b0^1 06b05b0 -- . ':!pipeline'` | empty |
| Full history | `git log --oneline 06b05b0 -- pipeline \| wc -l` | 292 |
| One file across history | `git log --follow --oneline 06b05b0 -- pipeline/run.py \| wc -l` | 15 |
| Files | `git ls-tree -r --name-only 06b05b0 pipeline \| wc -l` | 781 |
| Changed since | `git diff --name-only 06b05b0 HEAD -- pipeline` | 3 files, all from b1ce212 |

## 2. Frontend

Run at 39b264a; no file in `frontend/` changed after it. Node 22.19.

```bash
cd frontend && npm ci && npm run lint && npm run typecheck && npm test && npm run build
```

| lint | typecheck | tests | build |
|---|---|---|---|
| 0 errors, 4 warnings | ok | 331 of 331 passed | ok |

**Not in the 331:** `frontend/src/utils/swipeSettle.test.mjs`. `npm test` names its files one by one in `package.json`, and this one of the
30 test files is missing there. It is the same on `develop`. Not changed here.

## 3. Backend

Run on the content of b1ce212; no backend code changed after it, only the trial files. Python 3.12.12, Django 5.2.20,
pytest 9.2.0. Database: throwaway PostgreSQL 16 with pgvector, as in CI. **Not** `make test-local`, which uses Neon.
Settings come from the shell; under pytest `settings.py` does not read `backend/.env`.

```bash
docker run -d --name joined-test-pg -p 127.0.0.1:55433:5432 \
  -e POSTGRES_USER=ci_user -e POSTGRES_PASSWORD=ci_pass -e POSTGRES_DB=ci_db pgvector/pgvector:pg16
cd backend
export DJANGO_SETTINGS_MODULE=config.settings DJANGO_SECRET_KEY=ci-secret-key-not-for-production \
  DB_HOST=localhost DB_PORT=55433 DB_NAME=ci_db DB_USER=ci_user DB_PASSWORD=ci_pass DB_SSLMODE=disable \
  BUILDINGS_DB_HOST=localhost BUILDINGS_DB_PORT=55433 BUILDINGS_DB_NAME=ci_db \
  BUILDINGS_DB_USER=ci_user BUILDINGS_DB_PASSWORD=ci_pass BUILDINGS_DB_SSLMODE=disable \
  DJANGO_DEBUG=True DEV_LOGIN_SECRET=ci-test-secret GEMINI_API_KEY=ci-test-gemini-key
PY=.venv/Scripts/python.exe

# full suite, one process: about 6 minutes
$PY -m pytest -q -p no:cacheprovider

# the same suite in four parts at once, each with its own database: about 2.5 minutes
run(){ n=$1; shift; docker exec joined-test-pg createdb -U ci_user s$n 2>/dev/null
  DB_NAME=s$n BUILDINGS_DB_NAME=s$n $PY -m pytest -q -p no:cacheprovider "$@" | tail -1; }
run 1 apps/recommendation & run 2 tests & run 3 apps/accounts apps/admin_dashboard &
run 4 apps/contests apps/social apps/messaging apps/notifications apps/profiles apps/works apps/feedback & wait
```

`manage.py` does read `backend/.env` for names the shell has not set. To keep real keys out, pytest is imported first:

```bash
docker exec joined-test-pg createdb -U ci_user mig
mg(){ DB_NAME=mig BUILDINGS_DB_NAME=mig $PY -c \
  "import pytest,sys; from django.core.management import execute_from_command_line as m; m(['manage.py']+sys.argv[1:])" "$@"; }
mg makemigrations --check --dry-run && mg migrate --noinput
$PY ../tools/gen-hyperparams.py --check
uvx --from flake8 flake8 .
```

| Check | Seen |
|---|---|
| flake8 | 0 findings |
| `makemigrations --check` | "No changes detected" |
| `migrate` on an empty database | 104 migrations applied |
| `gen-hyperparams --check` | up to date |
| Full suite, one process | **2763 passed, 12 skipped, 0 failed**, 370 s |
| Full suite in four parts, three rounds in a row | each round **2763 passed, 12 skipped, 0 failed** (830 + 763 + 469 + 701 passed; 11 + 1 skipped) |

pytest reported `rootdir: …\backend`, `configfile: pytest.ini`, 2775 tests collected.

### The same suite inside the API image

The image leaves out the tests and `railway.toml`, which one test reads. They are copied in from git; the code and the Python packages
are the image's own. No `.env` file is involved. Run in the repository root, in Git Bash, with the image from §6:

```bash
export MSYS_NO_PATHCONV=1
docker network create joined-suite
docker run -d --name joined-suite-pg --network joined-suite \
  -e POSTGRES_USER=ci_user -e POSTGRES_PASSWORD=ci_pass -e POSTGRES_DB=ci_db pgvector/pgvector:pg16
docker run -d --name joined-suite --network joined-suite --entrypoint sleep \
  -e DJANGO_SETTINGS_MODULE=config.settings -e DJANGO_SECRET_KEY=ci-secret-key-not-for-production \
  -e DB_HOST=joined-suite-pg -e DB_USER=ci_user -e DB_PASSWORD=ci_pass -e DB_SSLMODE=disable \
  -e BUILDINGS_DB_HOST=joined-suite-pg -e BUILDINGS_DB_USER=ci_user -e BUILDINGS_DB_PASSWORD=ci_pass \
  -e BUILDINGS_DB_SSLMODE=disable -e DJANGO_DEBUG=True -e DEV_LOGIN_SECRET=ci-test-secret \
  -e GEMINI_API_KEY=ci-test-gemini-key archi-tinder-api:joined-local infinity
git archive HEAD:backend tests conftest.py pytest.ini railway.toml \
  $(git ls-tree -r -d --name-only HEAD:backend | grep -E '^apps/[^/]+/tests$') | docker cp - joined-suite:/app
until docker exec joined-suite-pg pg_isready -q -h 127.0.0.1 -U ci_user; do sleep 1; done
suite(){ n=$1; shift; docker exec joined-suite-pg createdb -U ci_user s$n
  docker exec -e DB_NAME=s$n -e BUILDINGS_DB_NAME=s$n joined-suite python -m pytest -q -p no:cacheprovider "$@" | tail -1; }
suite 1 apps/recommendation & suite 2 tests & suite 3 apps/accounts apps/admin_dashboard &
suite 4 apps/contests apps/social apps/messaging apps/notifications apps/profiles apps/works apps/feedback & wait
docker rm -f -v joined-suite joined-suite-pg; docker network rm joined-suite
```

**Seen:** **2763 passed, 12 skipped, 0 failed** (830 + 469 + 763 + 701 passed; 11 + 1 skipped), 95 s in all. Without `railway.toml`,
`test_prewarm.py::TestGunicornWiring::test_railway_start_command_references_conf` fails for the missing file.

### The two intermittent backend tests

`test_list_ordered_newest_first` (notifications) and `test_promote_without_draft_id_uses_most_recent` (discovery).

**Cause: the tests' data.** Each creates two rows moments apart and expects the newer one first. The Windows clock often
returns the same time twice, and PostgreSQL has no defined order for equal values, so its choice depends on the query plan.

Proof, with the clock frozen by a pytest plugin, saved as `$W/plug/freeze_clock.py`:

```python
import pytest
from datetime import datetime, timezone as tz
from unittest.mock import patch

@pytest.fixture(autouse=True)
def _frozen():
    with patch('django.utils.timezone.now', return_value=datetime.now(tz.utc)):
        yield
```

```bash
# in backend/, with the settings above and the database `mig`
N=apps/notifications/tests/test_notifications; D=apps/recommendation/tests/test_discovery
for f in $N $D; do git show 39b264a:backend/$f.py > ${f}_old.py; done
frozen(){ DB_NAME=mig BUILDINGS_DB_NAME=mig PYTHONPATH=$W/plug $PY -m pytest -q --tb=line -p no:cacheprovider -p freeze_clock \
  -k "test_list_ordered_newest_first or test_promote_without_draft_id_uses_most_recent" "$@"; }
frozen $N.py $D.py;         PGOPTIONS='-c enable_hashjoin=off' frozen $N.py $D.py
frozen ${N}_old.py ${D}_old.py; PGOPTIONS='-c enable_hashjoin=off' frozen ${N}_old.py ${D}_old.py
rm ${N}_old.py ${D}_old.py
```

| Clock frozen | Notifications test | Discovery test |
|---|---|---|
| Old tests (39b264a) | passes | **fails** |
| Old tests, `PGOPTIONS='-c enable_hashjoin=off'` | **fails** | **fails** |
| Fixed tests, both ways | passes | passes |

**Fix:** the older row's time is set one minute earlier. The assertions are unchanged.

**For the product, not changed:** `apps/notifications/views.py:72` and `apps/recommendation/views/discovery.py:412` sort by time
only. Two rows with the same time have no fixed order. Adding the id as a second sort key would settle it.

## 4. Make DB

Run on the content of b1ce212. Its own Python 3.12 environment, always started inside `pipeline/`:

```bash
uv venv --python 3.12 $W/pipe-venv
uv pip install --python $W/pipe-venv/Scripts/python.exe -r pipeline/requirements.txt pytest pytest-xdist numpy ijson
cd pipeline && $W/pipe-venv/Scripts/python.exe -m pytest tests -n 8 -p no:cacheprovider
```

| Run | Passed | Failed | Skipped |
|---|---|---|---|
| Right after the import | 1325 | 15 | 25 |
| After the line-ending fix | **1328** | **12** | 25 |
| After c245ac3 (2026-12-25): those 12 are skipped when their data files are absent, and only then; reported to pass 12 of 12 on the office PC, which has the files (Make DB 8ea5e6f8) | **1328** | **0** | 37 |

The first run's 15 are the known 14 plus `test_image_fingerprint_full_runner.py::test_default_four_worker_breaker_cancels_sleeping_retry`,
which allows 0.75 s and took 0.80 s while the PC was busy. It passed alone and in the later full run.
It can fail again on a slow or busy machine, and in the original repository too: the test is the same there. Not changed.

**Line endings.** `canonical/divisare_vision_benchmark.py` and `canonical/image_fingerprint.py` are pinned by the size and SHA-256
of their CRLF form, but git stored LF. They are now stored with CRLF, with a `-text` line each in `pipeline/.gitattributes`.
Content is otherwise the same.

**The 12 that failed until c245ac3** need files git ignores. All are in `pipeline/tests/`:

| Missing file (under `pipeline/`) | Tests |
|---|---|
| `data/enrichment/vnext_identity_n100_v1.db` | `test_vnext_identity_instrument_v21_probe.py`: `test_stage_a_b_exact_210_105_102_replay_and_immutable_rows`, `test_full_temp_workflow_blindness_state_gate_and_recovery`, `test_quota_at_or_below_twenty_is_sticky` |
| same | `test_vnext_identity_instrument_v21_probe_validator.py`: `test_real_n100_replay_is_102_of_105_with_three_frozen_mismatches` |
| same | `test_vnext_identity_wp24.py`: `test_regression_gold_derives_exact_33_frozen_cases_without_drafts` |
| `data/enrichment/vnext_identity_instrument_probe_v1.db` | `test_vnext_identity_instrument_v21_probe_repair_validator.py`: `test_real_repair_source_is_exact_failed_17_only`, `test_source_delta_tamper_is_rejected`, `test_source_delta_rejects_success_change_and_failed_identity_change` |
| `vnext_identity_instrument_probe_v2.db`, `vnext_identity_instrument_v2_probe_v1.db` and `vnext_identity_instrument_probe_v1.db`, all in `data/enrichment/` (the message says only "projection source DB is missing"; names read from the code) | `test_vnext_identity_instrument_v21_probe_repair.py`: `test_initialize_is_recoverable_after_criteria_freeze` |
| `data/reports/vnext_identity_instrument_probe_v1_report.json` | `test_vnext_identity_instrument_v2_probe_validator.py`: `test_wp26_authoritative_48_row_packet_binding_sha`, `test_wp26_visual_inventory_sha_and_total_bytes` |
| `data/enrichment/vnext_identity_candidates_v2.db` | `test_vnext_identity_wp22.py`: `test_v2_artifact_pin_is_immutable` |

The suite writes `pipeline/data/reports/search_quality_<date>/`, which git ignores.

## 5. Do the two halves collide?

| Place | Seen | Action needed |
|---|---|---|
| pytest, each suite in its own folder | No collision. `backend/` uses its `pytest.ini`; `pipeline/` has none and does not pick it up | none |
| pytest from the repository root | **Breaks:** 113 collection errors, with either environment. Mostly `No module named 'canonical'`: Make DB's packages are found only when started inside `pipeline/`. The rest are name clashes: `tools` resolves to the root folder, `tests` to `backend/tests` | always start inside the folder |
| conftest | `pipeline/archive/conftest.py` keeps archived tests out; `pipeline/tests/conftest.py` skips listed tests whose data is missing | the 12 above could be added there; a decision for Make DB's owner |
| `.gitignore` | `pipeline/.gitignore` applies inside its folder only. No tracked file is ignored. `pipeline/.env` and `pipeline/data/` are ignored | none |
| `.gitattributes` | only `pipeline/` has one; it does not reach the rest | none |
| `.dockerignore` | the API image is built from `backend/`, so `pipeline/` is never sent to it ([checked in the image](#what-the-images-contain)) | none |
| Git hook `hooks/pre-push` | looks only at `backend/apps/*/migrations/`; it finds nothing to check on this branch | none |
| `tools/gen-state.js` | lists every tracked file, so the project dashboard gains 781 entries without a description (read in the code, not run) | leave `pipeline/` out, or accept |
| Agent rules | `pipeline/AGENTS.md` and `CLAUDE.md` say "single `main`, no feature branches", against the root rules. An agent working in that folder reads both | rewrite them in the real merge |
| `.env` files | Both use `DB_*`. Make DB's loader reads only `pipeline/.env`, but a variable already in the shell wins | [who connects how](../2026-12-aws-move/all-on-aws.md#3-one-postgresql-for-the-web-app-and-make-db) |

### What CI on GitHub would do

`.github/workflows/ci.yml` has two jobs, backend and frontend, and no path filters.

- A change to `pipeline/` alone runs **both web jobs** and **no Make DB test**. A broken pipeline would show green.
- Neither job reads anything in `pipeline/`, so the import does not change their result.
- CODEOWNERS has no entry for `pipeline/`.
- A Make DB job would no longer be red for the 12 tests: c245ac3 skips them where the data is missing.

Nothing here was changed.

## 6. Container trial

One PostgreSQL 17 (pgvector 0.8.2) with two databases, Redis, Make DB's loaders and the API image from
`Dockerfile.aws`, all x86 on Docker 28.0.4. Files, next to the earlier trial's:

| File in `backend/` | What |
|---|---|
| `compose.joined-local.yml` | goes on top of `compose.aws-local.yml` |
| `trial-init.sql` | the two databases, an admin that is no superuser (as on RDS), and three limited logins |
| `trial-reown.sql` | repairs owner and read access after a restore by the wrong role |
| `trial-seed.py` | Make DB's own DDL and loaders, run on 2,400 made-up buildings and 12 made-up studios with 384-number embeddings |
| `trial-check.py` | the HTTP checks. It reads the rows the seed wrote and works out every expected answer from them, the "3 of 4 tags match" on a found card included. It fails if a non-publishable building appears in any answer |

No real people, no API keys, no `.env` file, no volumes. The web's tables come from Django migrations.

```bash
cd backend && export MSYS_NO_PATHCONV=1          # Git Bash on Windows
C="docker compose -f compose.aws-local.yml -f compose.joined-local.yml"
$C up --build --wait
$C exec -T api python manage.py sync_offices     # Make DB's architects become office pages
OFFICE=$($C exec -T db psql -U local -d user_data -Atc 'select office_id from profiles_office order by name limit 1' | tr -d '\r')
$C cp loader:/pipeline/trial.json - | tar -xO | PYTHONUTF8=1 .venv/Scripts/python.exe trial-check.py $OFFICE
$C run --rm loader python tools/neon_schema_snapshot.py --compare docs/schema/archi_data.schema.json   # exit 2 = differences
$C down -v
```

Ports are 18001 (API) and 55434 (database), on this PC only, so a dev server on 5174/8001 is not disturbed.

**Seen:** from empty, `up` finished in 13 to 18 s with images already built. `trial-check.py`: 42 checks, **0 failed**, in about 2 s.
The web allows 3 guest accounts a minute, so a fourth run within a minute stops with status 429.

**Can the checker fail?** The example data was damaged on purpose in the running trial, before `down -v`:

```bash
sql(){ $C exec -T db psql -U local -d archi_data -qAtc "$1"; }
flush(){ $C exec -T redis redis-cli flushall >/dev/null; }      # clears cached answers and the request limits
both(){ flush; git show fec7007:backend/trial-check.py | PYTHONUTF8=1 .venv/Scripts/python.exe - $OFFICE > first.tmp 2>&1
  flush; $C cp loader:/pipeline/trial.json - 2>/dev/null | tar -xO | PYTHONUTF8=1 .venv/Scripts/python.exe trial-check.py $OFFICE > now.tmp 2>&1
  for f in first now; do echo "$f: $(grep -c ^FAIL $f.tmp) FAIL lines; $(grep 'taste/cards' $f.tmp | cut -c1-8); $(tail -1 $f.tmp | cut -c1-60)"; done; rm first.tmp now.tmp; }
undo(){ sql "update canonical_v2_buildings b set $1 = k.$1 from keep k where k.canonical_bld_id = b.canonical_bld_id"; }
sql 'create table keep as select * from canonical_v2_buildings'
sql "update canonical_v2_buildings set name = 'Example House 0000'"; both; undo name
sql "update canonical_v2_buildings set material_visual = '{}'"; both; undo material_visual
sql 'update canonical_v2_buildings set is_publishable = true'; both; undo is_publishable
sql 'drop table keep'; both
```

| Damage, in the order above | First checker | Checker now |
|---|---|---|
| Every building renamed | **0 failed** | 18 failed |
| No building has a material, so `taste/cards/` is empty | **that line "ok"**; stops later, when no session can start | that line and 7 others fail, then it stops at the same place |
| Hidden buildings made publishable | 7 failed | 8 or 9 failed (some cards are random) |
| None, after the repair | 0 failed | 0 failed |

The first checker had two more faults. No Brutalist building stood in Japan in the seed, so its main search could match only 3 of 4
tags. And it trusted the server's own match count; the next one, up to 998c4dc, did not look at it at all. Now `hit`, `total` and
`matched_keys` must agree with the seed. Proof, with a server made to miscount:

```bash
M=apps/recommendation/taste_start/matching.py
lie(){ $C exec -T -u root api sh -c "cp -n $M /tmp/m; cp /tmp/m $M; sed -i \"$1\" $M"; $C kill -s HUP api; sleep 9; flush
  $C cp loader:/pipeline/trial.json - 2>/dev/null | tar -xO | PYTHONUTF8=1 .venv/Scripts/python.exe trial-check.py $OFFICE | tail -1; }
lie "s/'hit': len(matched)/'hit': len(matched) - 1/"; lie "s/'total': total/'total': total + 1/"
lie "s/'matched_keys': matched/'matched_keys': matched[1:]/"; lie ''
```

Each of the three lies: 4 of 42 failed (the three searches that find something, and `taste/cards/`), where the checker of 998c4dc
passed all 42. Without a lie: 0 failed.

### Works without sign-in

Addresses are under `/api/v1/`.

| Address | Status | Answer |
|---|---|---|
| `GET meta/roles/` | 200 | role list |
| `GET auth/check-handle/` | 200 | free before signing up, taken after |
| `POST auth/register/`, `auth/login/`, `auth/token/refresh/`, `auth/guest/` | 201, 200, 200, 200 | wrong password: 400 |
| `POST telemetry/image-load/` | 201 | accepted; an unknown outcome: 400 |
| `GET offices/<id>/` | 200 | "Example Studio 01", which came from Make DB's architects |
| `GET projects/<id>/` | 403, then 200 | private until the owner publishes it; then 5 liked buildings |
| `GET projects/<id>/recommendations/`, `recommended_architects/`, `reactors/` | 200 | the same 20 cards as the session's result; the 2 studios of the liked buildings; the one user who reacted |
| `GET users/<id>/`, `users/<id>/projects/` | 200 | profile; boards |
| `GET discovery/` | 401 | refused, as intended |
| any, with a wrong `Host` | 400 | refused, as intended |

### Search and ranking

These need a sign-in; a password account was used.

| Path | Seen |
|---|---|
| `taste/recognize/` "brutalist concrete museum in Japan" | tags Brutalist, concrete, Museum, Japan; cards bld_000030, bld_000510, bld_000990: the first 3 of the 5 seed rows with all four traits |
| "나무로 된 미니멀한 집" | tags wood, Minimalist; cards bld_000011, bld_000041, bld_000071, all with both traits |
| "deconstructivist concrete museum in Japan": all 5 full matches are hidden rows | 3 other cards, each with 3 of the 4 traits |
| "church in Peru": no such row | tags Religious Building, Peru; **no cards** |
| `taste/cards/`, `images/batch/`, `images/diverse-random/`, `discovery/` | not empty, and each card equals its seed row in the nine fields below; the hidden building asked for by id is left out |
| `architects/arch_000001/` | its name and number of visible buildings, and only its own buildings |
| session, 9 swipes, result | 5 likes, all Minimalist; the first 5 of 20 predictions are all Minimalist. This order comes from the embeddings in pgvector |

**"Equals its seed row" covers** name, cover picture, style, country, city, year, main typology, materials and first architect's id.
**Not compared:** program, atmosphere, colour, typology tags, architectural elements, description, architects' names, picture gallery and
source link.

**Which search was exercised:** the built-in tag dictionary (`source: dictionary`), which needs no paid service.
**Not exercised:** the paid tag recogniser (JEV), Gemini and OpenAI reports and pictures, Hugging Face, Google, Kakao and
Naver sign-in, photo uploads, and the admin-only `inspect/search`.

### Website against this server

```bash
cd frontend
env VITE_API_BASE_URL=http://localhost:18001/api/v1 VITE_GEMINI_API_KEY= VITE_GOOGLE_CLIENT_ID= VITE_KAKAO_JS_KEY= \
  VITE_KAKAO_REST_KEY= VITE_NAVER_CLIENT_ID= VITE_NAVER_CALLBACK_URL= VITE_DEV_LOGIN_SECRET= \
  npx vite build --outDir $W/web --emptyOutDir
npx vite preview --outDir $W/web --port 18002 --strictPort --host localhost
```

In a browser at `http://localhost:18002`: without sign-in the login page showed. An account registered from the page (201, across
origins). With that sign-in, discovery showed cards; the search "정원이 있는 일본의 목조 주택" showed 3 cards with "태그 4개 중 3개 일치"; an architect
page showed Example Studio 01 with 160 buildings. Pictures stay empty because their addresses are made up. The
browser part ran with the first seed; asked directly, the API gives this search the same 3 of 4 with the present one (the seed has no gardens). The sign-in was placed
in the browser's storage by hand; the sign-in buttons were not tested.

### What the images contain

```bash
docker run --rm --entrypoint sh archi-tinder-api:joined-local -c 'id -un; ls -A; find / -name ".env*" -not -path "/proc/*" 2>/dev/null'
docker run --rm --entrypoint sh archi-pipeline-loader:joined-local -c 'ls -A; find / -name ".env*" -not -path "/proc/*" 2>/dev/null'
```

The API image runs as user `app` and holds `apps`, `config`, `fixtures`, `staticfiles`, `manage.py`, `gunicorn.conf.py`,
`requirements.txt` and three small dot files: no `pipeline/`, no trial file. The loader image holds only `core`, `docs`, `tools`.
Neither has a `.env` file.

### Logins are really separate

```bash
q(){ $C exec -T db psql "postgresql://$1:local@localhost/$2" -Atc "$3"; }
q make_web archi_data 'select count(*) from canonical_v2_buildings'; q make_web archi_data 'delete from canonical_v2_buildings'
q make_web archi_data 'create table t(i int)'; q make_web user_data 'select 1'
q make_web_app user_data 'update profiles_office set name = name'; q make_web_app user_data 'create table t(i int)'
q make_web_app archi_data 'select 1'; q make_db_loader user_data 'select 1'
q make_db_loader archi_data 'update canonical_v2_buildings set name = name where false'
```

| Login | Can | Refused |
|---|---|---|
| `make_web` | read `archi_data` | delete, create a table, open `user_data` |
| `make_web_app` | read and write rows of `user_data` | create a table, open `archi_data` |
| `make_db_loader` | read and write `archi_data` | open `user_data` |

### Mixed-up `.env` files

Both halves call their settings `DB_*`, so what if one gets the other's? Do this last: two of the commands fill
`archi_data` with Django's tables.

```bash
admin(){ $C exec -T db psql -U trial_admin -d $1 -c "$2"; }
admin user_data 'REVOKE make_db_loader FROM CURRENT_USER'; $C run --rm --no-deps -e DB_NAME=archi_data migrate     # refused
admin user_data 'GRANT make_db_loader TO CURRENT_USER';    $C run --rm --no-deps -e DB_NAME=archi_data migrate     # runs
admin archi_data 'DROP OWNED BY CURRENT_USER'              # trial only: removes the tables that run just made
$C run --rm --no-deps -e DB_USER=make_web_app loader python -c 'from tools.canonical_v2_neon_loader import _connect; _connect()'
$C run --rm --no-deps -e DB_NAME=archi_data -e DB_USER=make_db_loader api python manage.py migrate --noinput
$C run --rm --no-deps -e DB_NAME=user_data -e DB_USER=make_web_app loader python -c \
  'from tools.canonical_v2_neon_loader import _connect; _connect().cursor().execute("create table canonical_v2_buildings (i int)")'
```

| Mix-up | Seen |
|---|---|
| Web login with Make DB's database name | refused at connection |
| **Django with all of Make DB's settings** | **not refused:** it logged in and all 104 migrations ran in `archi_data` |
| **The migration admin with Make DB's database name** | **not refused** while it is a member of `make_db_loader`, which the set-up needs: all 104 migrations ran in `archi_data` |
| The same, after `REVOKE make_db_loader FROM CURRENT_USER` | refused at connection, nothing written. All 104 migrations still run on an empty `user_data`, and the logins `make_db_loader` and `make_web` still work; `GRANT` brings the membership back |
| Make DB's loader with all of the web's settings | logged in; it can create no table and `canonical_v2_buildings` does not exist there, so a load fails. The login can still change the app's rows |

Separate logins limit the damage but do not prevent it. Different setting names would (`PIPELINE_DB_*`, README §7).
**For the admin, the recommended safeguard is that `REVOKE`**, once the restores are checked
([checklist §9](../2026-12-aws-move/cutover-checklist.md#9-the-switch)). It is one line and needs no fourth login. Not tried on RDS.

### A full Redis

```bash
redis(){ $C exec -T redis redis-cli "$@"; }
post(){ curl -s -o /dev/null -w '%{http_code} ' -H 'Content-Type: application/json' http://127.0.0.1:18001/api/v1/auth/$1/ -d "$2"; }
fill(){ redis eval "for i=1,6000 do redis.pcall('set','fill:'..i,string.rep('x',1000),'EX',600) end" 0
  post guest '{"display_name":"t","consent_accepted":true}'; post login '{"handle":"full_redis","password":"Trial-pass-91x"}'; echo; }
post register '{"id":"full_redis","password":"Trial-pass-91x","consent_accepted":true}'; redis config set maxmemory 4mb
fill; redis config set maxmemory-policy allkeys-lru; fill; redis config set maxmemory 0; redis flushall
```

Seen: guest and password sign-in answer 500 and 500 with Redis's default policy, 200 and 200 with `allkeys-lru`. What eviction costs:
[AWS plan](../2026-12-aws-move/all-on-aws.md#what-the-rest-of-the-server-needs).

### Restoring a dump with the right owner

The first version of `trial-init.sql` ran as a superuser. Run as an admin with only `CREATEDB` and `CREATEROLE`, which is what
RDS gives, it stopped at `must be able to SET ROLE "make_db_loader"`. The script now runs as such an admin, `trial_admin`, and so
do the Django migrations. On plain PostgreSQL only a superuser may install pgvector, so the trial puts it into `template1` first.

Up to 998c4dc the marked part still named the trial's own admins in `\connect`, so it stopped for any other. Now the
[checklist step](../2026-12-aws-move/cutover-checklist.md#1-preparation-no-user-impact), followed to the letter:

```bash
docker run -d --name joined-n1-pg -e POSTGRES_PASSWORD=x pgvector/pgvector:0.8.2-pg17      # stands in for RDS
until docker exec joined-n1-pg pg_isready -h 127.0.0.1 -U postgres; do sleep 1; done
docker exec joined-n1-pg sh -c 'echo "trusted = true" >> /usr/share/postgresql/17/extension/vector.control   # as on RDS
  sed -i "s/trust$/scram-sha-256/" $PGDATA/pg_hba.conf; psql -U postgres -c "select pg_reload_conf()"'
docker exec -e PGPASSWORD=x joined-n1-pg psql -U postgres -c "create role rds_boss login createdb createrole password 'boss'"
boss(){ docker exec -i -e PGPASSWORD=boss joined-n1-pg psql -h 127.0.0.1 -U rds_boss -d $1 -v ON_ERROR_STOP=1 "${@:2}"; }
boss postgres -c 'create database user_data'
sed -n '/^-- From here on/,$p' trial-init.sql | sed "s/PASSWORD 'local'/PASSWORD 'real'/" | boss user_data; echo "exit $?"
docker rm -f -v joined-n1-pg
```

Seen: exit 0, `rds_boss` owns the extension, and the three logins can do only what they should. The version of 998c4dc stops at
`password authentication failed for user "local"`.

A dump of the running trial was then restored into a second, empty server set up by the same script:

```bash
# in backend/, with the trial running and $C and MSYS_NO_PATHCONV set as above
fresh(){ docker rm -f -v joined-restore-pg >/dev/null 2>&1
  docker run -d --name joined-restore-pg -e POSTGRES_USER=local -e POSTGRES_PASSWORD=local -e POSTGRES_DB=user_data \
    -v "$(pwd -W)/trial-init.sql:/docker-entrypoint-initdb.d/init.sql:ro" pgvector/pgvector:0.8.2-pg17
  until docker exec joined-restore-pg pg_isready -h 127.0.0.1 -U local -d archi_data >/dev/null 2>&1; do sleep 0.5; done; }
restore(){ $C exec -T db pg_dump -U local -Fc $1 |
  docker exec -i joined-restore-pg pg_restore -U trial_admin -d "$@" --no-owner --no-acl --no-comments; }
as(){ docker exec -i joined-restore-pg psql -X -U $1 -d $2 -At "${@:3}"; }
look(){ as make_web archi_data -c 'select count(*) from canonical_v2_buildings'
  as make_db_loader archi_data -c 'alter table canonical_v2_buildings alter column name set statistics 200'; }

fresh; restore archi_data --role=make_db_loader; look                                                # way 1
restore user_data; as make_web_app user_data -c 'update profiles_office set name = name'
fresh; restore archi_data; look                                                                      # way 2: both refused
as trial_admin archi_data -c 'alter table canonical_v2_buildings owner to make_db_loader'; look      # reading still refused
as trial_admin archi_data < trial-reown.sql; look
docker rm -f -v joined-restore-pg
```

| Step | `make_web` reads | `make_db_loader` can alter |
|---|---|---|
| Way 1: restored with `--role=make_db_loader` | 2,400 rows | yes |
| Way 2: restored as the admin | permission denied | no |
| Way 2, owner changed by hand | **permission denied** | yes |
| Way 2, after `trial-reown.sql` | 2,400 rows | yes |

`user_data`, restored as the admin: 39 tables, and `make_web_app` can change rows. This ran on plain PostgreSQL 17, not on RDS.

### Schema differences

Make DB's own files against its production snapshot (`pipeline/docs/schema/archi_data.schema.json`), by the last trial command:

| Item | Built from the files | Production snapshot |
|---|---|---|
| `canonical_v2_buildings.covers_by_type` | has a default | none |
| `canonical_v2_buildings.material_visual` | has a default | none |
| `canonical_v2_buildings_n_sources_check` (`n_sources >= 1`) | exists | missing |
| pgvector | 0.8.2 | 0.8.0 |

The rest of its output is row counts and data versions, as expected with example data.

`docs/database-schema.md` is **behind both**. It lists 31 columns of `canonical_v2_buildings` and lacks 14: `cover_image_cdn_url`,
`cover_blurhash`, `typology_primary`, `typology_primary_source`, `typology_tags`, `architectural_elements`, `source_categories`,
`year_kind`, `era`, `scale`, `structural_system`, `roof_type`, `facade_pattern`, `created_at`. It has no `building_images` or tag
tables, and points to a section "2b" that does not exist. Not changed: the README plans to replace it with a pointer to
`pipeline/docs/schema/`.

## 7. Decisions taken

| Decision | Reason |
|---|---|
| Rewrite paths, then merge (method B) | `git log -- pipeline` shows all 292 commits; plain subtree shows 1 |
| Cherry-pick the two document commits | their branch also holds the other import, which would come in twice |
| Line-ending fix as its own commit after the import | the import itself stays byte-exact and checkable |
| Change the two tests' data, not the product's sort order | the fault only appears when two rows share one timestamp; a product change needs its own review |
| Three rounds in four parallel parts | same tests, 2.5 instead of 6 minutes; one unsplit run was green as well |
| Report the 12 tests, add no skip (replaced by c245ac3) | the brief forbade it at first |
| Two databases on one server, one login per job | follows the AWS plan; limits what a mixed-up `.env` can do, without ruling it out |
| Expected answers come from the seed's file, piped into the checker | a formula copied into the checker could drift away from the seed |
| No raw data in `pipeline/data/` | `git clean` can delete it there: [tried](README.md#raw-data-stays-outside-the-checkout) |
| 2,400 example buildings | discovery samples 2% of the table's pages (`TABLESAMPLE SYSTEM (2)`); with 120 rows it returned nothing |
| Copy only named folders into the loader image | a `pipeline/.env` on this PC can never end up in an image |
| Leave CI, CODEOWNERS, agent rules and `docs/database-schema.md` alone | outside a rehearsal; listed above |

## 8. For the real merge

- **Five pull requests, Make DB last and alone.** Its revert then removes neither the way back nor the commit map:

| Order | Pull request | Holds | Goes in as |
|---|---|---|---|
| 1 | UI fixes | `feature/claude-ui-small-fixes` (853a5a6) | squash |
| 2 | AWS files | `feature/claude-aws-move-prep` (14553bc) | squash |
| 3 | Backend test fix | 8627963 | squash |
| 4 | Documents and trial files | `docs/research/2026-12-aws-move/`, `docs/research/2026-12-repo-merge/`, `backend/trial-*`, `backend/compose.joined-local.yml`, `backend/Dockerfile.aws.dockerignore`, as on this branch. The trial itself runs only once 5 is in | squash |
| 5 | **Make DB** | 06b05b0 (import) and b1ce212 (line endings), **nothing else** | **merge commit**. A squash erases its history: [settings](README.md#3-github-settings-that-would-destroy-the-history) |

- If `develop` moves first, merge `develop` into that branch. Do not rebase: that flattens the import.
- The office PC's 9 commits are not in here: [routes](README.md#5-office-pc-the-9-local-commits).
- Way back, tried in a throwaway clone (Git Bash, started in the repository):

```bash
R=$(git rev-parse --show-toplevel); H=$(git rev-parse HEAD); T=$(mktemp -d)
git clone -q --no-checkout "$R" $T/c && cd $T/c && git config core.longpaths true && git config core.autocrlf false
git config user.name t && git config user.email t@example.invalid
git checkout -q -b makedb 06b05b0 && git cherry-pick b1ce212 >/dev/null
squash(){ git merge -q --squash $1 && git commit -q -m "$1"; }
git checkout -q -b dev 06b05b0^1; squash 853a5a6; squash 14553bc; git cherry-pick 8627963 >/dev/null                      # 1, 2, 3
git checkout $H -- docs/research/2026-12-{aws-move,repo-merge} backend/trial-{check.py,init.sql,reown.sql,seed.py} \
  backend/{compose.joined-local.yml,Dockerfile.aws.dockerignore} && git commit -q -m documents                           # 4
before=$(git rev-parse HEAD^{tree}); git merge -q --no-ff -m makedb makedb; git ls-files pipeline | wc -l                 # 5: 781
git diff --quiet HEAD $H && echo "the five together are this whole branch"
git revert -m 1 --no-edit HEAD >/dev/null; [ $(git rev-parse HEAD^{tree}) = $before ] && echo "row 1: only Make DB is gone"
ls docs/research/2026-12-repo-merge/{README.md,commit-map.txt}
git checkout -q -b whole 06b05b0^1 && git merge -q --no-ff -m all $H && git revert -m 1 --no-edit HEAD >/dev/null
git diff --quiet 06b05b0^1 HEAD && echo "row 2: everything is gone"
git checkout -q -b import $H; git revert -m 1 --no-edit 06b05b0 2>&1 | grep -c ^CONFLICT; git revert --abort                        # row 3
cd "$R" && rm -rf $T
```

| What was merged | What was reverted | Seen |
|---|---|---|
| Pull requests 1 to 5 as above; together they equal this branch | the fifth, `git revert -m 1 <merge>` | exactly the files from before it; the other four stay, with the way back and the commit map |
| This whole branch as one merge | that merge, the same way | the base exactly; everything else is gone too |
| This whole branch as one merge | only 06b05b0 | stops with 3 conflicts, in the files b1ce212 changed. `git rm -r pipeline` in a new commit works instead |

- Raw data stays out of `pipeline/data/`: [why and how](README.md#raw-data-stays-outside-the-checkout).

## 9. Left on this PC

| What | State |
|---|---|
| Containers of project `archi-joined-local` (db, redis, migrate, loader, api); containers `joined-test-pg`, `joined-restore-pg`, `joined-n1-pg`, `joined-suite`, `joined-suite-pg` and network `joined-suite` | removed with their data; the commands above recreate them |
| Images `archi-tinder-api:joined-local`, `archi-pipeline-loader:joined-local` | kept, so a repeat starts fast |
| Docker Desktop | was started for this; left running. An older container of another project, `skg-neo4j`, started with it and was left alone |

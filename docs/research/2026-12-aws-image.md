# Server image for the AWS move: build and test

**Date** 2026-12-25 · **Branch** `feature/claude-aws-image` (local only), off `main` c3ec3c8

Verdict: `main` runs as an ARM image, with example data, behind a stand-in for CloudFront. The only change to the
app is one setting, `R2_REGION`. CloudFront's response timeout must be raised from 30 s to 120 s.

Everything ran on one PC with made-up data and made-up OpenAI/Gemini answers. ARM ran under emulation, so its
times say nothing about the real server.

## 1. Build

Never build from a worktree: it holds a real `.env`. Build from a clean export, on a PC with Docker Desktop:

```bash
mkdir <new empty folder> && git archive <commit> | tar -x -C <new empty folder>
cd <new empty folder>/backend
docker buildx build --platform linux/arm64 --load -f Dockerfile.aws -t archi-tinder-api:main-arm64 .
docker buildx build --platform linux/amd64 --load -f Dockerfile.aws -t archi-tinder-api:main-amd64 .
```

| | arm64 | amd64 |
|---|---|---|
| Build time, nothing cached | 10 min 11 s (emulated); 0 s when nothing changed | 32 s |
| Size, packed (what goes to ECR) / unpacked | 198 MB / 698 MB | 198 MB / 653 MB |

- The base image is pinned by digest and the 71 packages by `backend/requirements.aws.lock`, the same list on both
  platforms, so a later build gives the same versions. All 71 are wheels; a package that needs compiling makes the
  build fail at once.
- To renew the lock: run the command in its first lines with new dates, once per platform, compare the two lists,
  build, run section 2 again.
- Checked inside both images: user `app`, no `.env`, no tests, no private key, no git data, `pip freeze` equals the lock.

**Versions.** `requirements.txt` has no pins, so Railway gets whatever is new on the day of a deploy. The lock holds
what PyPI offered on 2026-10-11 at 02:00 UTC, so that the move changes the server but not the libraries. That is the
day of the last production deploy; **the build itself was not looked up on Railway**, so a version there may differ.
Among them: gunicorn 26.2.0, google-genai 2.29.0, openai 3.28.0. Three packages are newer: Django
to 5.2.20, pillow to 13.0.0, certifi to 2026.11.20. The app's calls work with all of them against the stub; **this
image has not called the real Gemini and OpenAI services**.

A first pair of images had the versions of 2026-12-25 throughout (google-genai 3.12.0, openai 3.76.1, gunicorn 27.0.1
and others). It passed the same tests and stays on the PC as `:main-arm64-dec` and `:main-amd64-dec`; its lock is in
commit da5cbed.

## 2. Test

`backend/aws-image/`: `compose.yml` (project `archi-image`, no internet), `nginx.conf` + `site.conf` (CloudFront),
`stub.py` (OpenAI and Gemini, late or failing on request), `smoke.py`, `long_calls.py`, `keepalive.py`.
The database image and the example data come from the rehearsal, `backend/aws-move/`.
`REHEARSAL` is a folder with an export of this repository; in its copy of
`make_user_data.py` the size of the one big file is cut from 230 MB to 300 KB. `SITE` is the site, built with
`VITE_API_BASE_URL=/api/v1` and a dummy `VITE_GOOGLE_CLIENT_ID`.

```bash
export MSYS_NO_PATHCONV=1 REHEARSAL=<folder> SITE=<dist folder> TAG=develop   # images :develop-arm64 and :develop-amd64
C="docker compose -f backend/aws-image/compose.yml"
$C up -d --wait source-db source-files redis
for s in seed-roles seed-buildings seed-people; do $C --profile seed run --rm --no-deps -T $s; done
$C up -d
$C exec -T tools python /aws-image/smoke.py http://edge:8080     # ARM, through the CloudFront stand-in
$C exec -T tools python /aws-image/keepalive.py api-arm64:8000
$C exec -T tools python /aws-image/long_calls.py                 # 3 minutes
$C --profile seed down -v
```

The results below are those of `main` c3ec3c8. develop with 79fe5f4, 2026-12-26: 19 of 19 on ARM and on amd64, both
straight; db9591c also through the stand-in (its search has no streamed form any more). The migrations before it: [2026-12-first-aws-release.md](2026-12-first-aws-release.md).

| Check | Result |
|---|---|
| Smoke test, ARM, through the stand-in | 20 of 20, 64 s |
| Smoke test, amd64, straight | 20 of 20, 9 s |
| Memory of the container at rest / after the smoke test | ARM 1,014 / 1,103 MiB, which includes the emulator's own; amd64 517 / 610 MiB is the better guide for the real server |
| Storage tests with the locked packages | 51 passed |
| Profile photo as JPEG, PNG and WebP, ARM and amd64 | all accepted, each stored as WebP of 512 x 512 |
| Idle connection, ARM and amd64 | open after 8 s and answers; gunicorn's own default closes after 2.0 s, CloudFront reuses for 5 s |
| `/board/<id>/report` in a browser (first image) | signed in: opens, and again after reload; signed out: goes to `/login` |
| Relative API base in a browser (first image) | ordinary calls, streamed search and the telemetry beacon all go to the site's own address; no other use of the base in the code builds an absolute address |

The smoke test covers sign-up, sign-in, token renewal, search, streamed search, a hidden building left out, 12
to 16 swipes to the result, report text and picture, a profile photo, and a work uploaded through the presigned address
(its signature names `ap-northeast-2`). Photo addresses start with the pictures base.

## 3. Long calls

Seconds until the answer, with the stub answering late; 51 calls at once, on the amd64 image with one worker and 60
threads (the browser checks used one like it), measured before those three were changed. "Stored" means that the
result is in the database afterwards, although CloudFront had already answered 504.

| Call | OpenAI/Gemini | Server takes | CloudFront at 30 s | CloudFront at 120 s | Stored after a 504 |
|---|---|---|---|---|---|
| Report text | normal, 3 s | 3 | 200 | 200 | |
| | slow, 14 s | 14 | 200 | 200 | |
| | first try hangs, second slow | 30 | **504** | 200 | yes |
| | both tries hang | 31, error 502 | **504** | 502 | nothing to store |
| | first model: hangs, then a slow 404; fallback model: hangs, then slow | 62 | **504** | 200 | yes |
| Report picture | normal, 12 s | 13 | 200 | 200 | |
| | slow, 44 s | 45 | **504** | 200 | yes |
| | first try hangs, second slow | 91 | **504** | 200 | yes |
| | both tries hang | 91, error 500 | **504** | 500 | nothing to store |
| | first model: hangs, then slowly an empty answer; fallback model: hangs, then slow | **181** | **504** | **504** | yes |
| Search | normal / slow | 4 / 14 | 200 | 200 | |
| | first try hangs, second slow | 30 | **504** | 200 | no, search is never stored |
| Streamed search (what the site uses) | longest that succeeds | 44 | 200 | 200 | |

**Setting needed: CloudFront response timeout 120 s** on `/api/*`. At the default of 30 s, any picture that takes
longer than 30 s becomes a 504.

**Can a call exceed 120 s?** Of the calls to a model, one: the report picture, at most about 180 s, when the first
model is slow and answers with nothing, so that the fallback model is asked too. CloudFront waiting longer than 120 s
would not help the visitor: the site itself gives up on a picture request after 70 s. gunicorn's `--timeout 120` did
not end the 181 s call.

The other calls to outside, from the limits in the code, not measured (the test network has no internet):

| Request | Longest |
|---|---|
| Google sign-in | 2 calls of 10 s |
| Admin's page on the services | 8 s in all |
| Waiting for a free database connection / Redis | 10 s / 3 s |
| Embedding service, reranking, prompt caching, a second search step | not called inside a request: switched off in `settings.py` |
| Check of an uploaded work | in the background, no visitor waits |
| Profile photo, finishing a work | normally under a second. If the photo store does not answer at all, about 180 s: boto3's own 60 s, 3 attempts |

The last row means a wrong `R2_ENDPOINT_URL` or a blocked network, not a slow day.

What the visitor sees, from the site's own code (`reportImageJobs.js`) run against both settings, with the first image:

| Picture | At 30 s | At 120 s |
|---|---|---|
| 44 s | picture after 45 s (504, then a silent second request finds it) | picture after 44 s |
| 91 s | **error after 90 s**, although the picture is stored a moment later | picture after 91 s (70 s limit, then a silent second request) |
| 181 s | error after 90 s | error after 130 s |

After such an error the picture is there on the next visit.

Report text and search look the same to the visitor at 30 s and at 120 s. For report text the site waits only 15 s, then
shows an error with a retry button; once the first call has stored its report, a retry returns it at once. The
streamed search passes the 30 s limit because the server sends a sign of life every 10 s; when the model needs more
than 15 s in total, the site shows "Search stream failed". Both are the same on Railway today.

One long call holds one of the server's 12 threads and one database connection the whole time, as on Railway.

## 4. What the server needs

The image listens on `PORT` (8000), logs to stdout, and does not migrate. Kept from Railway: `DJANGO_SECRET_KEY`
(at least 50 characters), the Google sign-in and LLM settings. Changed or new on AWS:

| Name | Value |
|---|---|
| `DJANGO_DEBUG` | `False` |
| `ALLOWED_HOSTS` | the host name CloudFront sends to the server, plus the one the health check uses |
| `REDIS_URL` | required; the server does not start without it |
| `DB_HOST`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_SSLMODE` | `user_data`, `make_web_app`, `require` |
| `BUILDINGS_DB_HOST`, `..._NAME`, `..._USER`, `..._PASSWORD`, `..._SSLMODE` | `archi_data`, `make_web`, `require` |
| `DB_POOL_MAX_SIZE` | `6` |
| `R2_REGION` | `ap-northeast-2` (default `auto`, for Cloudflare R2) |
| `R2_ENDPOINT_URL` | `https://s3.ap-northeast-2.amazonaws.com` |
| `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` | required; the code does not use a server role |
| `R2_AVATAR_BUCKET`, `R2_WORKS_BUCKET` | bucket names |
| `AVATAR_PUBLIC_BASE_URL`, `WORKS_PUBLIC_BASE_URL` | `https://<pictures address>` |

There is no health address; `GET /api/v1/meta/roles/` answers 200 without signing in and without a database.

CloudFront must not pass the visitor's `Host` header, must pass `Authorization`, and must not cache `/api/*`.
The works bucket needs a CORS rule that allows `PUT` from the site's address.

## 5. Not tested

- A real ARM processor: speed, start-up time (113 s emulated) and memory without emulation.
- Memory with all buildings, for `main`'s image beyond start-up. develop's: [2026-12-first-aws-release.md](2026-12-first-aws-release.md) §4.
- Real S3, CloudFront, RDS, TLS to the database, and access through a server role.
- Real OpenAI and Gemini from this image.
- Google sign-in (needs the site's real address registered at Google).
- Building search by meaning (HuggingFace) and mail; there was no internet.

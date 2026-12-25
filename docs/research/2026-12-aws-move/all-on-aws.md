# Everything on Amazon: plan (2026-12-24)

Goal: Make DB merged into this repo, and site, API, databases, images and data jobs
all in AWS Seoul. Nothing here has been carried out. No AWS account exists.

This file holds no prices (public repo); they are in `costs.local.md` on the
user's PC. API and database detail is in [cutover-checklist.md](cutover-checklist.md).
The repo merge and the one-server database layout were tried locally: [joined-rehearsal.md](../2026-12-repo-merge/joined-rehearsal.md).
Moving the databases and photos, and every way back, was rehearsed on one PC with made-up data: [move-rehearsal.md](move-rehearsal.md).
Its scripts, [backend/aws-move](../../../backend/aws-move/README.md), are the ones to use for the real move.

## 한국어 요약

| 옮길 것 | 지금 | 아마존에서 | 어려움 |
|---|---|---|---|
| 화면(사이트) | Vercel | S3(파일 보관) + CloudFront(전송망) | 보통. 사이트 주소가 바뀌면 로그인 설정도 바꿔야 함 |
| 서버 | Railway | 서버 1대(EC2) | 보통 |
| 데이터베이스 | Neon | RDS PostgreSQL 1대에 두 개 | 가장 조심할 단계. 잠깐 멈춤 필요 |
| 올린 사진 | Cloudflare R2 | S3 | 쉬움. 건물 사진은 원래 사이트 주소를 쓰는 것으로 보여 옮기지 않음(운영 데이터 확인 필요) |
| 수집·분석 작업 | 사무실 PC | 당분간 사무실 PC, 결과와 원본만 S3로 | 쉬움 |

순서의 핵심: **Railway 설정을 먼저 고치고, 그다음 우리 소유의 주소(도메인)를 붙입니다.** 주소가 생기면 이후 단계는 대부분 주소가 가리키는 곳만 바꾸면 되고, 되돌리기도 같은 방법입니다.

**새 건물 검색을 켤 때는 서버 메모리를 2GB에서 8GB로 키워야 합니다**([9절](#9-building-search-server-size)). 실제 서버에서 속도를 재 본 뒤 확정합니다.

## Target

```mermaid
flowchart LR
  U[Browser] --> CF[CloudFront] --> S3W[S3: site]
  U --> API[API: EC2 + Redis]
  U --> CFI[CloudFront] --> S3I[S3: uploads]
  API --> RDS[(RDS PostgreSQL 17<br/>user_data + archi_data)]
  API --> S3I
  PC[OFFICE-PC / one-off jobs] --> S3R[S3: raw data]
  PC --> RDS
```

Three hostnames under one owned domain: site, `api.`, `img.`. LLM and Hugging Face
calls stay external. The API server starts as a t4g.small (2 vCPUs, 2 GiB); the coming
building search needs a larger one ([section 9](#9-building-search-server-size)).

## 1. Site: Vercel to S3 + CloudFront

| Topic | Plan |
|---|---|
| Build | GitHub Actions runs `npm ci && npm run build`, signing in to AWS with a short-lived role (OIDC), not a stored key. The build today is 95 files, 1.2 MB |
| Bucket | Private, REST endpoint, read only by CloudFront ([origin access control](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-restricting-access-to-s3.html); it does not work with website endpoints) |
| Page addresses | `vercel.json` sends every unknown path to `index.html`. Replace with the function below |
| Cache | `/assets/*` (hashed names): `public, max-age=31536000, immutable`. `index.html`: `no-cache` |
| Upload order | Assets first, then `index.html`, then invalidate `/index.html`. Do not delete old assets in the same deploy: open tabs still ask for them |
| Build-time settings | `VITE_API_BASE_URL`, `VITE_GOOGLE_CLIENT_ID`, `VITE_KAKAO_REST_KEY`. Never set `VITE_DEV_LOGIN_SECRET` |
| Version shown in admin | `vite.config.js` reads `VERCEL_GIT_COMMIT_SHA`; it must also accept the GitHub commit, or the admin drift check shows `local` |
| Certificate | ACM, requested in [`us-east-1`](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/cnames-and-https-requirements.html) for CloudFront. A load balancer's certificate must be in Seoul |
| Rollback of a bad release | Re-run the workflow on the previous commit |

```js
// CloudFront Function, viewer request, site distribution only
function handler(event) {
  var request = event.request;
  var uri = request.uri;
  if (uri.indexOf('/assets/') !== 0 && uri !== '/favicon.svg') {
    request.uri = '/index.html';
  }
  return request;
}
```

The logic was run locally on seven paths; it has not run on CloudFront. Two
common alternatives are wrong here: AWS's
[sample](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/example_cloudfront_functions_url_rewrite_single_page_apps_section.html)
appends `index.html` per folder instead of falling back to one page, and custom
error pages apply to a whole distribution, so they would hide API errors if the API
ever shared it. A new file at the site root must be added to the function.

**Sign-in when the site address changes** (once, in step 2 below):

| Where | Change |
|---|---|
| Google console | Add the new site to authorised JavaScript origins; keep the old one |
| Kakao console and `KAKAO_REDIRECT_URIS` | Add `<new site>/auth/kakao/callback`; keep the old one |
| `CORS_ALLOWED_ORIGINS`, upload bucket CORS | Add the new site |
| Users | Sign in again once: the login is stored per site address |
| `archi-tinder.vercel.app` | Must redirect to the new site, so **keep the Vercel project** for this |

**Lost:** automatic preview site per pull request. Substitute: run the branch
locally, or one shared staging site.

## 2. Images: R2 to S3

| Bucket | Objects | Size | How known |
|---|---|---|---|
| Uploaded works, development | 17 | 12.0 MB | Counted 2026-12-24 with the existing read access |
| Uploaded works, production | unknown | unknown | See below |
| Profile photos, production | unknown | unknown | See below |

**Missing for production:** the bucket names plus a read-only R2 key covering them,
or simply the object count and size shown on each bucket's page in the Cloudflare
dashboard. Also needed: whether `R2_AVATAR_BUCKET` is set on Railway. If it is not,
profile photos are on the Railway server's own disk and need separate handling.
Make DB's `.env` (`pipeline/.env` after the merge) also names an R2 bucket. That key was not used, so the bucket's
contents are unknown.

**Building photos should not need moving; production is unverified.** They are links
to the source sites: `docs/database-schema.md` records R2 hosting as retired, the API
serves `cover_image_url_default` and `display_cover_url`, no app code reads
`IMAGE_BASE_URL`, and no image column of the 39,478 buildings in the development copy
holds an R2 address. That copy is from May and lacks `building_images`, so count R2
addresses in production, in those columns and in `building_images`, before step 10.

| Topic | Plan |
|---|---|
| Copy | `photos.py`: `plan` (counts, writes nothing), `copy`, `verify`. It runs `rclone copy --metadata --immutable`, which never deletes or overwrites ([one exception, by name](#a-photo-replaced-under-the-same-name)). **Without `--metadata` the cache headers are lost, and `rclone check` does not notice**; `verify` compares every byte and header |
| Order | 1. Copy while people use the site. 2. Switch the server's settings. 3. Copy again at once, because photos uploaded since the first copy are missing until then, and once more after 10 minutes: links for uploading works that were given out before the switch still lead to R2 for that long. 4. Verify. 5. Change the stored addresses. Until 5 a replaced profile photo is not cleaned up |
| Bucket names | S3 names are normally unique across all of AWS, so a plain name such as `avatars` is probably taken. `R2_AVATAR_BUCKET` and `R2_WORKS_BUCKET` then change too, not only the keys and the endpoint |
| Unfinished uploads | Add a bucket rule that removes them: a killed copy may leave some behind (not checked) |
| Traffic charge | None on either side: [R2 charges no egress](https://developers.cloudflare.com/r2/pricing/), S3 no upload traffic |
| Serving | CloudFront in front of a private bucket, on `img.` |
| Works in the database | No rewrite. Only keys are stored (`r2_keys`, `cover_r2_key`); the address comes from `WORKS_PUBLIC_BASE_URL` |
| Profile photos in the database | **Rewrite needed.** `avatar_url` stores the full address. Replace only the old base prefix; leave Google and Kakao addresses alone. Without it, old photos break when R2 closes and their clean-up is silently skipped. `avatar_urls.py` does this: it only counts unless `--apply` is given, and `--old` and `--new` swapped undo it |
| Code (later, reviewed change) | Three clients fix `region_name='auto'` (`accounts/storage.py` twice, `works/storage.py` once). S3 needs `ap-northeast-2`, so make the region a setting. `R2_ENDPOINT_URL` must stay non-empty or uploads are switched off |
| Bucket CORS | Allow `PUT` with `Content-Type` from the site: works upload directly from the browser |

Way back, rehearsed together with the databases ([checklist §10](cutover-checklist.md#10-rollback)): `photos.py --from TARGET --to SOURCE copy`
while people use the site; after the server has stopped, `avatar_urls.py` with old and new swapped `--on SOURCE:user_data_back`, and the same copy once more (and again 10 minutes later, for the same upload links); then
start the server with R2's settings and `verify`. Photos that people deleted after the switch are still on R2; `verify` counts them,
and removing them is a manual step. If only the photos go back, the addresses are reversed `--on TARGET:user_data`; that was tried on its own, not with a server.

### A photo replaced under the same name

Rare. A profile photo gets a new random name with every upload. A picture of a work gets a random name too, but its upload link can be used
again for 10 minutes and then replaces the picture. Beyond that only a person working in the bucket by hand can do it.

**The side after `--from` wins, in both directions**: the first copy goes to S3 because the server still wrote to R2, and the way back goes to R2
because the server wrote to S3. New names are random, so neither server uses a name again that the other one has given out.
The same bytes uploaded again are no difference. Otherwise the scripts do not decide it silently. `plan` and `copy` name the photo, copy all others, and end with an error. Then, for each name:

```bash
python3 photos.py $E --from SOURCE --to TARGET --replace "works/12/ab12cd34_cover.webp" copy   # way back: --from TARGET --to SOURCE
```

The version that loses is kept in `/work/replaced`. Tried in both directions.

## 3. One PostgreSQL for the web app and Make DB

**Two databases on one RDS instance, not two schemas.** Same names as now
(`user_data`, `archi_data`), so the two `DATABASES` aliases, the router, 41 raw-SQL
call sites and Make DB's loaders change only their connection settings (the loaders ran
unmodified in the local trial). Schemas would allow joins between app and building tables, but nothing needs that today.

| Topic | Plan |
|---|---|
| Engine | RDS PostgreSQL 17.12, same as Neon today. Aurora costs more at this size. It can now [pause at zero](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-serverless-v2-auto-pause.html), but not while a connection is open, and our connection pools always hold some |
| pgvector | Neon has 0.8.0. RDS 17.12 ships [0.8.6](https://docs.aws.amazon.com/AmazonRDS/latest/PostgreSQLReleaseNotes/postgresql-extensions.html). Locally both gave [nearly the same answers](move-rehearsal.md#4-the-comparison) on made-up vectors. Compare again with real ones in step 5 |
| Roles | `make_web`: SELECT only on `archi_data`. `make_web_app`: read/write on `user_data`, no DDL. New `make_db_loader`: owns the tables of `archi_data`, because Make DB's tools also create and change them; no access to `user_data`. Admin: runs migrations and owns `user_data`. RDS's admin is [not a superuser](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Appendix.PostgreSQL.CommonDBATasks.Roles.rds_superuser.html), so it must first be made a member of `make_db_loader`, or it can neither create `archi_data` for it nor set its grants. **That membership is taken away again once `archi_data` is copied** (below). Exact statements, run as such an admin: [`trial-init.sql`](../../../backend/trial-init.sql) |
| Shared risk | A heavy Make DB load now slows the live site, which it could not do on separate Neon computes. Load at quiet hours, in batches, with a connection limit on the loader role |
| Move | `db_copy.py`: `pg_dump` / `pg_restore` [with the right owner](../2026-12-repo-merge/joined-rehearsal.md#restoring-a-dump-with-the-right-owner), vector indexes last. `db_compare.py` then compares every row, index and sequence, and `db_roles.py` signs in as each login. `archi_data` is copied ahead of time, which works only while loads are stopped; only `user_data` (36 MB in development) is copied in the window. Order and commands: [checklist §9](cutover-checklist.md#9-the-switch) |
| Collation | Both databases are created with Neon's, not with RDS's default ([checklist §1](cutover-checklist.md#1-preparation-no-user-impact)) |
| Downtime | Plan a 1-hour notice. Machine time on one PC: [move-rehearsal.md](move-rehearsal.md#what-is-downtime). Network, DNS and people's checks come on top; the real figure comes from the rehearsal on AWS |
| Not chosen | Logical replication: on Neon it [cannot be switched off again and restarts every compute](https://neon.com/docs/guides/logical-replication-neon). Too much for this size |

**Who connects how, after the merge:**

| | Web server, buildings | Web server, app data | Make DB |
|---|---|---|---|
| Code | `backend/` | `backend/` | `pipeline/tools/*_loader.py` and others |
| Setting names | `BUILDINGS_DB_*` | `DB_*` | `DB_*`, but `DATABASE_URL` or `DB_URL` wins if set |
| Settings live in | server's secret store; `backend/.env` on a PC | same | `pipeline/.env` on OFFICE-PC |
| Host | the RDS address | the same RDS address | local end of the SSM tunnel |
| Database | `archi_data` | `user_data` | `archi_data` |
| Login | `make_web` | `make_web_app` | `make_db_loader` |

`DB_*` therefore means two different things in one repo, and `pipeline/.env` is the
**production writer**. Keep two files and never export either into a shell: Make DB's
loader keeps a variable the shell already has and ignores its own file. The roles above
stop only part of this ([tried](../2026-12-repo-merge/joined-rehearsal.md#mixed-up-env-files)):

- Half a mix-up, one side's login with the other's database, is refused.
- **A whole swapped file is not.** Django with Make DB's settings created all its tables in
  `archi_data`. Different names are the real cure: rename Make DB's to `PIPELINE_DB_*`
  ([merge document, risks](../2026-12-repo-merge/README.md#7-risks)), at the latest in step 7.
- **Nor is the admin that runs the migrations**, while it is a member of `make_db_loader`: with only the
  database name wrong, all 104 migrations ran in `archi_data`. So take the membership away once `archi_data`
  is copied and compared. The same mistake is then refused at connection. The admin needs it back for three things only: marking
  `archi_data` as live during the switch, copying it again, and copying it back ([checklist §9 and §10](cutover-checklist.md#9-the-switch)).
  The web server and `make_db_loader` work without it.

**Lost:** Neon branches, which are the developers' databases (ksangjo's and the
local ones) and an instant safety copy. Replacement: keep one small Neon project for
development at first; later a restored RDS snapshot or local PostgreSQL. RDS also
runs all the time instead of sleeping when idle.

## 4. Data jobs and raw data

| Job | Where | Why |
|---|---|---|
| Crawling, `pipeline/crawl/` (days at a time, 3 s between requests) | **OFFICE-PC** | Nearly all waiting, so a cloud server adds cost and no speed. Sites may also block cloud addresses more readily. Fallback: one small EC2 |
| Embeddings (MiniLM, 384 numbers, CPU) | OFFICE-PC for small updates; a one-off EC2 or AWS Batch job for a full rebuild | Rare. Batch itself has [no extra charge](https://aws.amazon.com/batch/pricing/) |
| Loading into the database, `pipeline/tools/canonical_v2_neon_loader.py` and `canonical_v2_architects_neon_loader.py` | OFFICE-PC through an SSM tunnel, or a one-off container | RDS is private. The container way ran in the local trial |
| Daily contest reminder | See checklist §6 | |

Spot servers suit embedding batches that can restart, not long crawls without saved
progress. No fixed schedule was found in Make DB, so a scheduled
Fargate task is not planned; it is the natural choice if one appears. The PyTorch
packages for embeddings must stay out of the API image.

**Raw data on OFFICE-PC, 84.5 GB.** That is the user's figure; Make DB's own document says
53 GB for `data/`. The two are [not reconciled](../2026-12-repo-merge/README.md#raw-data-stays-outside-the-checkout),
so measure before copying. The Make DB copy on this PC is 25.8 GB in 67,036 files,
**92% of them under 128 KB**.

- **The data does not move into `pipeline/data/`.** Git ignores it there on some branches
  only, and `git clean` could delete it. It stays where it is until this S3 copy exists and
  is checked: [the rule and the later way](../2026-12-repo-merge/README.md#raw-data-stays-outside-the-checkout).
- Pack small files into `tar.zst` archives of about 1 GB per source and date, with a
  list of contents and checksums. Cheaper S3 classes bill small files as if they were
  128 KB, or charge much more per upload.
- Storage class: **Standard** while the data is in use. At this size it is a minor
  cost and has no minimum period. Move finished crawls to Glacier Instant Retrieval
  (90-day minimum). Deep Archive (180-day minimum, hours to read back) only for a last copy.
- Upload: `infra/aws/raw_upload.py`, which packs, compares and sends, and can be re-run after a
  break. The bucket is the stack `archi-raw` (`infra/aws/raw.yaml`): private, versioned, and it also
  holds the program under `tools/`. Keep the OFFICE-PC copy until everything is sent and checked.

| OFFICE-PC upload speed | 84.5 GB takes at least |
|---|---|
| 20 Mbps | 9.4 h |
| 100 Mbps | 1.9 h |
| 500 Mbps | 23 min |

Real transfers are slower. Needed: OFFICE-PC's file count and measured upload speed.

## 5. Better and worse

| Better | Worse |
|---|---|
| Server, database and users all in Korea instead of Singapore: shorter waits | We patch, watch and restart the server ourselves |
| One account, one bill, one permission system | One account problem stops everything |
| Make DB and the app share one repo and one database server | A bad load or a full disk affects the live site |
| Raw data gets a second copy; today a copy outside OFFICE-PC is not confirmed | Vercel previews and one-click rollback are gone |
| | Neon branches are gone, and the database is billed even when idle |
| | Traffic straight from the server or S3 is billed after a free allowance; R2 had none. Always serve images through CloudFront |
| | Four simple dashboards become one complex one; set a budget alert on day one |

Relative cost: the database and server are nearly the whole bill. Site, images, raw
data and occasional jobs together add well under a tenth. The managed-container
version costs roughly half as much again in total as the single-server one.

**Price check, 2026-12-24.** Every AWS price behind these statements was read again from
AWS's public price list for Seoul (`ap-northeast-2`) or an AWS page; `costs.local.md`
records the source and date per line. The conclusions did not change. One figure did:
the first 5 GB of logs a month is [free](https://aws.amazon.com/cloudwatch/pricing/).
The only price without an AWS source is Cloudflare R2's, read from
[Cloudflare](https://developers.cloudflare.com/r2/pricing/). Data sizes and usage are
our assumptions.

## 6. Order of steps

Each step is finished and watched before the next begins. Never two in one window.

| # | Step | User must do | Way back |
|---|---|---|---|
| 0 | **Railway settings, before the first deploy of 2027.** See below | Railway sign-in, approval | Restore the previous settings; redeploy the last good version |
| 1 | Repo merge of Make DB into `pipeline/`, no hosting change. See below | Approval; two GitHub settings opened for the merge, then closed | `git revert -m 1` of **Make DB's own** merge commit (point 2 below). The old repo and the raw data are untouched |
| 2 | Buy a domain. Add site and `api.` names **to Vercel and Railway**. Update Google, Kakao, CORS. Redirect the old site | Domain payment, DNS, both consoles, Railway and Vercel settings | Remove the redirect; old addresses still work |
| 3 | AWS account, MFA, budget alert, Seoul network, roles | Account, card, MFA | Close the account; nothing depends on it |
| 4 | Raw data to S3, checksums compared. Before that, no raw data is moved | Run on OFFICE-PC | Original stays on OFFICE-PC |
| 5 | Rehearse database and API on AWS with a copy, with the scripts and order of the [local rehearsal](move-rehearsal.md); ARM image build; time it. Measure the building search on the size in [section 9](#9-building-search-server-size) | Production read access for the dump | Delete the rehearsal copy |
| 6 | **Switch database and API together** ([checklist §9](cutover-checklist.md)) | Secrets, window approval, DNS | [Checklist §10](cutover-checklist.md#10-rollback): nothing to do on Neon until new data is written on RDS; after that it is copied back, with a second standstill |
| 7 | Make DB loaders write to RDS | New loader login in `pipeline/.env` on OFFICE-PC | Stop loading; the web server is not affected. Going back to Neon altogether is step 6's way back, which brings the loaded data along |
| 8 | Uploaded images to S3 | R2 read key | Section 2 |
| 9 | Site to S3 + CloudFront, same address | DNS | Point DNS back to Vercel |
| 10 | Once the new site is accepted (`infra/aws/RUN.md` §3): close Neon production, Railway, R2 | Approval for each | None. Take final copies first, and count R2 addresses in production (section 2) |

Database and API move together because a server in one country with a database in the
other adds delay to every query. Step 4 is independent and can run any time after 3.

**Step 1 detail.** Rehearsed locally on 2026-12-25 with the full history
([result and commands](../2026-12-repo-merge/joined-rehearsal.md)). It changes no runtime: nothing outside
`pipeline/` imports from it, and the API image does not contain it. The order above stands.

1. Settle the open decisions of the [merge document](../2026-12-repo-merge/README.md#9-open-decisions),
   among them the copied article excerpts. Its scan found no secrets, but this repo is public.
2. **Merge Make DB alone**, as the last of [five pull requests](../2026-12-repo-merge/joined-rehearsal.md#8-for-the-real-merge).
   The rehearsal branch holds all five, these documents too, so reverting a merge of that branch would
   remove everything ([way back](../2026-12-repo-merge/README.md#8-way-back)).
3. **A squash would erase Make DB's history**, and GitHub allows only squash here today. A real
   merge commit is needed twice, into `develop` and into `main`:
   [which settings to open and close again](../2026-12-repo-merge/README.md#3-github-settings-that-would-destroy-the-history).
4. The second of the two is the next `develop` to `main` deploy. If that one is squashed, the
   reset of `develop` after the deploy removes the history there as well. Once `main` holds
   the merge commit, later squash deploys and resets are harmless.
5. Before pushing, check whether Railway and Vercel redeploy on commits that touch only
   `pipeline/`; this was not checked.

**Step 0 detail.** Railway [stops reading `railway.toml` on 2027-01-01](https://docs.railway.com/infrastructure-as-code).
It holds exactly two settings: `buildCommand` and `startCommand`. Without them the
next build may skip `collectstatic` or start the server with the wrong command.

1. In Railway, open the live deployment's details page. It marks which settings
   came from the file. Note them and the current build and start settings.
2. Enter the two commands from [`backend/railway.toml`](../../../backend/railway.toml)
   in the service settings. Railway [combines both and the file wins](https://docs.railway.com/config-as-code/reference)
   until the cutoff, so behaviour should not change. Railway's pages do not say
   whether saving starts a deploy, so do it at a quiet hour.
3. On the first deploy after the cutoff, check the same page: both commands present
   and no longer marked as coming from the file. Then delete the file.

This relies on Railway using the service settings once the file is ignored, which
follows from its documented priority order but is not stated outright. Its documented
route is `railway config migrate` to the new format. The manual one is suggested
because we are leaving Railway; switch to the documented route if step 3 fails.

## 7. Who to tell, and when

| When | yywon1 (pushes to `develop` daily) | ksangjo (Make DB) |
|---|---|---|
| Before step 1, 3 days | Merge day; push or merge open branches first; new folder layout | Same, plus: where new work goes (`pipeline/`, with its own `.env`). Raw data, and the jobs that need it, stay in the old folder for now; the old repo becomes read-only after a full run has worked from `pipeline/` |
| Before step 2, 1 day | New addresses; local ports unchanged; sign in again | New addresses |
| Before step 6, 1 week | Window; no merges to `main` and no migrations from the final copy until accepted | **No loads from the `archi_data` copy until step 7 is done** |
| After step 6 | New production steps; local database unchanged | New loader login, given privately; never write to old Neon production |
| Before step 9 | No more preview links; how to view a branch | |
| Before step 10, 1 week | Neon production closes | Export anything needed from Neon |

## 8. Open decisions

| Decision | Recommendation |
|---|---|
| Move everything, or only API and database? | API and database first; that is where the speed gain is. Decide on the site after two quiet weeks: Vercel works and moving it only tidies the bill |
| API on one EC2 or managed containers? | One EC2. Move to containers when a short outage on deploy is no longer acceptable |
| Server size for the building search | t4g.large with the 16-bit variant, from the day the search goes live; confirm in step 5 ([section 9](#9-building-search-server-size)) |
| Database size | Start with 2 GB of memory; try 1 GB in the rehearsal |
| RDS or Aurora? | RDS |
| Where to crawl? | OFFICE-PC |
| Development database | Keep one small Neon project for now |

## 9. Building search: server size

Added 2026-12-25. A new building search is coming. It loads a model, so it runs as **one
process of its own**, apart from the web workers: every extra process that loads the model
needs the memory again. We assume a second container with its own image.

**Answer.** The plan assumed one **t4g.small** (2 vCPUs, 2 GiB, ARM). The web server, Redis
and Linux fit there with about 0.4 GiB left; the search does not, in any variant. A t4g.medium (4 GiB) holds the best
variant on paper with nothing to spare. The next size with room is **t4g.large (8 GiB)**.

### What the search needs

Measured on the office PC (Intel Core Ultra 7 265K, CPU only, one process). **Reported to us,
not checked here.**

| Variant | Peak memory | 2 threads, median / slowest 5 % | 4 threads | Same top 10 as full |
|---|---|---|---|---|
| Full, as first built | 5.51 GB | 315 / 417 ms | 203 / 280 ms | - |
| Text side only, 32-bit | 3.07 GB | not reported | not reported | 100 % |
| **Text side only, 16-bit** | 2.26 GB | 365 / 403 ms | 222 / 271 ms | 99.0 % |
| Without cover pictures | 1.99 GB | 25 / 42 ms | 20 / 51 ms | not reported; relevance on hard questions falls from 14.0 % to 11.25 % |

Relevant results in the top 10, old search to new: 17.2 % to 44.0 % on 60 normal questions,
5.25 % to 14.00 % on 80 hard ones.

### What the rest of the server needs

| Part | Planned for | Basis |
|---|---|---|
| Web server, 3 workers | 0.74 GiB | Highest seen under load, file cache included: 753 MiB. Processes alone: 705 MiB at the end, 500 MiB idle |
| One command during a deploy | 0.20 GiB | `migrate` peaked at 208 MiB |
| Redis | 0.13 GiB | 18 MiB at most in the trial, but **it has no memory limit today**. Set 128 MB with `allkeys-lru` (below) |
| Linux and Docker | 0.4 GiB | **Assumption** |
| Total | **1.46 GiB** | |

How it was measured: the [local trial](../2026-12-repo-merge/joined-rehearsal.md) on
2026-12-25, x86, with 39,480 made-up buildings instead of its usual small set, and 8 users on
12 threads for one minute, twice. The second run cleared the request limits every 3 seconds
and had 6,168 good answers. Weak spots: opening new swipe sessions was mostly refused (34 opened, 1,221
refused), so swiping was loaded lightly; no real language-model calls were made; **memory had
not clearly levelled off**: 500 MiB idle, 648 after the first run, 705 after the second. Speed was not judged: other work ran on the PC.

**These are one-time figures.** The load script and the larger seed were not kept, so the measurement cannot
be repeated from this repository. Measure again on EC2 in step 5, with more swiping, before fixing the size.

The idle figures differ because the readings do. [README.md](README.md) has 585 MiB from `docker stats`, against the
development databases. The same reading in the trial gave 506 MiB with 2,400 made-up buildings; with 39,480 the
container held 522 MiB, of which 500 were the processes. The rest of the gap is probably the
real data; it was not examined. Sizing uses the peak under load, not these.

**Redis needs the policy as well as the limit.** By default a full Redis refuses every write, and guest and
password sign-in then answer 500; with `allkeys-lru`, which drops the keys unused longest, both work
([tried](../2026-12-repo-merge/joined-rehearsal.md#a-full-redis)). The limit will matter: a building's embedding takes 3.7 KB and
stays 7 days, so all 37,500 publishable buildings would need 137 MB. What dropping a key early costs:

| In Redis | Cost |
|---|---|
| Copies of rows and answers: cards, embeddings, the signed-in user, feeds, profiles, boards | Read or computed again, so one slower request |
| Rate-limit counters, for up to a day | The count starts again. Guards on password guessing and paid calls (200 tag recognitions a day, 10 reports an hour) get softer |
| Locks on a board's report and picture, 2 to 3 minutes | Two requests at once could both pay for the same report |
| Version numbers of boards and profiles, which never expire | An older copy can show again, for 1 minute at most, a board's recommendations for 10 |

No one is signed out: tokens are signed, and revoked tokens and Django's sessions are in `user_data`.

### Does it fit?

GiB left once every part is at its peak. "Room to spare" here means at least 1 GiB, because
the figures come from other machines. Even the web server alone misses that on t4g.small, so
step 5 should check it too. Assumed usable: 1.9, 3.8 and 7.7 GiB. GB is read as
GiB, which errs on the safe side.

| Variant | t4g.small, 2 GiB | t4g.medium, 4 GiB | t4g.large, 8 GiB |
|---|---|---|---|
| No search, as planned until now | 0.4 | 2.3 | 6.2 |
| Full | does not fit | does not fit | 0.7, too little |
| Text side only, 32-bit | does not fit | does not fit | **3.2** |
| Text side only, 16-bit | does not fit | 0.1, nothing to spare | **4.0** |
| Without cover pictures | does not fit | 0.35, tight | **4.2** |

All three sizes have 2 vCPUs, so a larger one buys memory, not speed.

- **Why not t4g.medium with 16-bit:** any error in the figures above stops a process, and the
  32-bit variant is no way out there if 16-bit disappoints on ARM.
- **Why t4g.large:** the 32-bit variant fits as well, and a new search container can
  start before the old one stops (1.7 GiB left with two 16-bit copies).
- **Without cover pictures:** t4g.small is still too small. t4g.medium holds it, but only
  tightly, so by the same rule it is t4g.large again. This variant's real gain is speed:
  it needs about a tenth of the time.

### Speed is the open risk, not CPU credits

- With 2 threads, one search uses the whole server while it runs, and web requests wait.
  Run the search container at a lower CPU priority. We assume one search at a time; a second one queues.
- Our target is a page within 1 second. With 16-bit, the search alone takes longer than
  that once an EC2 vCPU is 2.7 times slower than the office PC (the slowest 5 %: 2.5 times).
  Without cover pictures the limit is more than 20 times slower.
- **Not measured: the speed on ARM, and how 16-bit behaves on Graviton.** We were not told which
  16-bit format is used. AWS lists [fp16 but not bf16 for Graviton2](https://github.com/aws/aws-graviton-getting-started),
  the processor of every t4g; bf16 starts with Graviton3.
- Credits: t4g.small and medium earn [24 an hour, t4g.large 36](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/burstable-credits-baseline-concepts.html);
  one credit is one vCPU for one minute. At office-PC speed the median search costs about 0.73
  vCPU-seconds, so t4g.large earns enough for about 2,900 searches an hour, or about 980 if
  its vCPUs are three times slower, before the web server's own use. T4g starts in
  [unlimited mode](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/burstable-performance-instances-unlimited-mode-concepts.html):
  long overuse is billed instead of slowed.

### Recommendation

| Variant | Server | When | If the rehearsal says no |
|---|---|---|---|
| **Text side only, 16-bit** | **One t4g.large** | From the day the search goes live. Until then t4g.small; the type can be [changed later](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-instance-resize.html) with a short stop | Too slow: try the same size on Graviton3 (m7g.large) or x86, then the variant without cover pictures. 16-bit wrong or slow on ARM: 32-bit on the same server |

It is **provisional until step 5** measures memory, speed and the same top 10 on a real
t4g.large. It raises the whole monthly bill by about three quarters, and the server then costs
more than the database.

Not chosen: a second server for the search alone (t4g.small for the web, t4g.medium for the
search). It costs a little less and keeps searches from slowing the site, but it is a second
machine to patch and watch, and the 32-bit variant would be tight on it. It is the
next step if searches do slow the site.

Also unknown: the size of the search image (30 GB of disk is assumed instead of 20) and whether
the search adds data to the database.

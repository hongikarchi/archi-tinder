# Cutover checklist: Railway + Neon to AWS Seoul

Names only, never values. This covers the **API and database** switch, step 6 of
[all-on-aws.md](all-on-aws.md). During it Vercel and Cloudflare R2 stay as they are;
they move in later steps, described there.

The database part was [rehearsed on one PC](move-rehearsal.md). `db_*.py` below are the scripts used there, from
[backend/aws-move](../../../backend/aws-move/README.md); `$E` stands for `--env <settings file> --allow-remote`.

## 0. Before anything: Railway config file

A separate small step, due before the first deploy of 2027 whatever happens with AWS:
[all-on-aws.md, step 0](all-on-aws.md#6-order-of-steps).

## 1. Preparation (no user impact)

- [ ] **API domain** (step 2 of the plan, together with the site's). The API is on Railway's own `*.up.railway.app` name, which cannot follow us. Put a domain we own in front of the API **while still on Railway**, then rebuild Vercel with it. The later switch is then a DNS change that needs no frontend rebuild.
- [ ] Set that DNS record's TTL to 60 s at least a day ahead.
- [ ] RDS: PostgreSQL 17 with pgvector 0.8.x ([versions](https://docs.aws.amazon.com/AmazonRDS/latest/PostgreSQLReleaseNotes/postgresql-extensions.html)), private, reachable only from the server.
- [ ] Read the collation of both databases on Neon: `select datname, datcollate from pg_database`. Text ordering depends on it.
- [ ] As the RDS admin create `user_data` with that collation: `CREATE DATABASE user_data TEMPLATE template0 ENCODING 'UTF8' LOCALE '<as on Neon>';`. Connected to it, run the marked part of [`trial-init.sql`](../../../backend/trial-init.sql) with real passwords and `psql -v ON_ERROR_STOP=1`, and **the same `TEMPLATE ... LOCALE` words added to its line that creates `archi_data`**: three logins next to the admin ([who does what](all-on-aws.md#3-one-postgresql-for-the-web-app-and-make-db)), `archi_data`, pgvector, grants **and default privileges**. It names no admin. This step was [followed locally](../2026-12-repo-merge/joined-rehearsal.md#restoring-a-dump-with-the-right-owner) with an admin of another name that is not a superuser, like RDS's.
- [ ] A login on Neon that can **only read, and reads every** table and sequence of both databases, for the dump and the comparison. Use Neon's direct address: a pooled one may refuse the scripts ([not tried](move-rehearsal.md#8-what-this-could-not-tell)).
- [ ] The machine that runs the scripts, which is the new AWS server itself, and the settings file outside the repository: [where and how](move-rehearsal.md#what-changes-for-the-real-move). Every script prints which server it `reached`. Read that line: `SOURCE` must be Neon and `TARGET` Amazon RDS.
- [ ] Do not fill the databases yet: §9 does it with `db_copy.py`. It restores as each database's owner without Neon's owners and grants, and builds the vector indexes last. Run again, it empties its own unfinished work and starts over; it refuses a live database.
- [ ] Only for a restore by hand: `pg_restore --no-owner --no-acl --no-comments --role=make_db_loader` for `archi_data`, the same without `--role` for `user_data`. If `--role` was forgotten, run [`trial-reown.sql`](../../../backend/trial-reown.sql): changing the owner alone leaves `make_web` unable to read. Both ways were [tried](../2026-12-repo-merge/joined-rehearsal.md#restoring-a-dump-with-the-right-owner).
- [ ] Know when the admin may enter `archi_data`. `trial-init.sql` opens it, §9 closes it after the copy, and after that it is open only for the moments that §9 and §10 name:

  | Run by the admin, connected to `user_data` | |
  |---|---|
  | `REVOKE make_db_loader FROM CURRENT_USER;` | closes it |
  | `GRANT make_db_loader TO CURRENT_USER;` | opens it again |

  The reason: the admin also runs the migrations, and pointed there by mistake [all of them ran](../2026-12-repo-merge/joined-rehearsal.md#mixed-up-env-files). Closed, they are refused at sign-in.
- [ ] Redis on the server: `maxmemory 128mb` **and** `maxmemory-policy allkeys-lru` ([why](all-on-aws.md#what-the-rest-of-the-server-needs)).
- [ ] Take the `archi_data` structure from the production dump, not from `pipeline/`'s files: they differ in [three small points](../2026-12-repo-merge/joined-rehearsal.md#schema-differences).
- [ ] Secrets go in the server's own secret store, not in the image or repo.
- [ ] Full rehearsal on AWS with a copy (step 5 of the plan): §9, steps 2 and 4, with the same scripts in the same order, but without `--open`. Then `db_copy.py $E --to TARGET:<database> --empty` for both, with `archi_data` opened first. Its times set the maintenance window: the local ones say nothing about the network or RDS.

## 2. Environment settings

| Change | Names |
|---|---|
| New value | `DB_HOST` `DB_PORT` `DB_USER` `DB_PASSWORD`, `BUILDINGS_DB_HOST` `BUILDINGS_DB_PORT` `BUILDINGS_DB_USER` `BUILDINGS_DB_PASSWORD`, `REDIS_URL`, `ALLOWED_HOSTS`, `DB_POOL_MAX_SIZE` |
| Keep identical | `DJANGO_SECRET_KEY`: a new value signs every user out |
| Keep | `DB_NAME` `BUILDINGS_DB_NAME` (they change only on the old server, on the way back: §10), `DB_SSLMODE` `BUILDINGS_DB_SSLMODE` (`require`; RDS 15+ [enforces SSL by default](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/PostgreSQL.Concepts.General.SSL.html)) |
| Copy as they are on Railway | `DJANGO_DEBUG` `CORS_ALLOWED_ORIGINS` `KAKAO_REDIRECT_URIS` `GOOGLE_CLIENT_ID` `GOOGLE_CLIENT_SECRET` `KAKAO_CLIENT_ID` `KAKAO_CLIENT_SECRET` `NAVER_CLIENT_ID` `NAVER_CLIENT_SECRET` `R2_ENDPOINT_URL` `R2_ACCESS_KEY_ID` `R2_SECRET_ACCESS_KEY` `R2_AVATAR_BUCKET` `R2_WORKS_BUCKET` `AVATAR_PUBLIC_BASE_URL` `WORKS_PUBLIC_BASE_URL` `GEMINI_*` `OPENAI_*` `LLM_PROVIDER` `LLM_IMAGE_PROVIDER` `HF_TOKEN` `TYPESAFE_API_KEY` `JEV_*` `ADMIN_EMAILS` `CLOUDFLARE_API_TOKEN` `CLOUDFLARE_ACCOUNT_ID` `GITHUB_REPO` `GITHUB_TOKEN` `MESSAGING_ENABLED` `FOLLOW_ENABLED` `PREWARM_ENABLED` `PERF_TIMING_ENABLED` `DB_POOL_ENABLED` `DB_POOL_MIN_SIZE` `DB_POOL_TIMEOUT` |
| Disappear | `RAILWAY_GIT_COMMIT_SHA` `RAILWAY_DEPLOYMENT_ID` `RAILWAY_ENVIRONMENT_NAME`: the admin dashboard's version panel goes blank until `admin_dashboard/views.py` reads something else |
| Vercel | `VITE_API_BASE_URL`: baked in at build time, so a change needs a redeploy |

Only names seen in code are listed. Compare with the live Railway list before the switch.

**Make DB has its own file, `pipeline/.env` on OFFICE-PC**, changed in step 7 of the plan, not here:
`DB_HOST` `DB_PORT` `DB_USER` `DB_PASSWORD` get new values; `DB_NAME` stays `archi_data` and `DB_SSLMODE`
stays `require`. Remove `DATABASE_URL` and `DB_URL` if present: they win over the others and would still point
at Neon. The names equal the web's but [mean something else](all-on-aws.md#3-one-postgresql-for-the-web-app-and-make-db);
never copy one file over the other. Renaming them to `PIPELINE_DB_*` first removes the danger. `pipeline/.env.make-web`, where it exists, holds the read-only login under
`BUILDINGS_DB_*` and needs the new address too.

## 3. Database connections

Now: 3 workers x pool of 12 x 2 databases = up to **72**, and twice that while an
old and a new copy overlap during a deploy.

RDS allows [`LEAST(memory / 9531392, 5000)`](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Limits.html):
at most about 112 on 1 GB and 225 on 2 GB, and somewhat fewer in practice because
the formula uses memory left after system use.

**Proposal: `DB_POOL_MAX_SIZE=6`.** That is 3 x 6 x 2 = **36**, or 72 with a deploy
overlap, leaving room for the daily job, a migration and an admin session. Six
covers the 4 request threads plus 2 background threads per worker. Set it as an
environment variable; the default is in `backend/config/settings.py`
(`DB_POOL_OPTIONS`). If all slots are busy, a request waits 10 s and then fails,
so watch the logs for `PoolTimeout`. It can be tried on Railway first.

Do not put RDS Proxy or PgBouncer in front of the buildings connection without
testing: it needs the `hnsw.iterative_scan` startup option.

## 4. Sign-in, CORS, CSRF

The site address changed earlier, in step 2 of the plan, and does not change here, so:

| Item | Change |
|---|---|
| Google | None. The code exchange uses `postmessage`; the registered origin is the site |
| Kakao | None. The callback is `<site>/auth/kakao/callback`; it must stay in both Kakao's console and `KAKAO_REDIRECT_URIS` |
| CORS | None. `CORS_ALLOWED_ORIGINS` lists the site, not the API |
| CSRF | None. The API uses bearer tokens; no `CSRF_TRUSTED_ORIGINS` is set |

Do not combine this with the site's address change, which alters all but CSRF
([what changes](all-on-aws.md#1-site-vercel-to-s3--cloudfront)).
Check Google, Kakao and any IP allow-list on external keys: the server's outgoing address changes.

## 5. Server behaviour

- [ ] HTTPS is required: the site is HTTPS and browsers block plain HTTP calls. Railway did this for us; on AWS it is a load balancer certificate or a proxy on the server (Caddy or nginx).
- [ ] Load balancer health check: it calls by IP, and an unknown `Host` gets 400 (confirmed locally). Accept that answer in the check or add a dedicated health path.
- [ ] Load balancer idle timeout: raise from 60 s to at least 120 s, matching gunicorn's timeout.
- [ ] Request limits per visitor use `X-Forwarded-For`, and `NUM_PROXIES` is not set. Check that the proxy overwrites, not appends to, what the client sends.
- [ ] Redis starts empty. Only cache and rate-limit counters are lost; sign-in tokens are in the database. A server that ran before does not have an empty one: §10.
- [ ] New deploy path: Railway built `main` automatically. Decide who builds and starts the new image, and keep the previous image for rollback.
- [ ] Logs and an uptime alert: Railway's log view goes away.

## 6. Scheduled jobs

`send_contest_deadline_reminders`, daily at 00:00 UTC (09:00 Seoul). Issue #489 is
still open, so it may not be scheduled anywhere today. On AWS: cron on the server or
EventBridge Scheduler with a one-off container. Never let Railway and AWS both run it.

## 7. Tools and guards that know Neon by name

These must change **before** anyone uses them against RDS:

| Where | Why |
|---|---|
| `backend/apps/admin_dashboard/permissions.py` (`PROD_DB_HOST_MARKER`) | Recognises production by Neon host name. On RDS, a debug-mode server would not be recognised as production and would open admin access |
| `accounts/management/commands/resync_identity.py` (`_PROD_HOST_MARKER`) | Same marker, protects production from the command |
| `Makefile` (`migrate-prod`, `migrate-local`, `test-local`), `docs/runbooks/deploy.md` | Owner role name and host guard |
| `admin_dashboard/providers.py` | Status panel lists Railway and Neon |
| `docs/runbooks/deploy.md`, `tools/perf/` | Railway address and commands. The runbook's `admin/dashboard/overview/` probe is already stale: no such URL exists |
| `pipeline/.env` and Make DB's developers | Loaders must write to RDS after the switch, never to Neon |
| `pipeline/tools/vnext_preview_seed.py` (`PROD_ENDPOINT`) | Refuses to run against production, which it knows by its Neon name. It would not recognise RDS |
| `pipeline/.env.example`, `pipeline/AGENTS.md`, `pipeline/docs/` | Describe Neon and its owner role as the target |

Developers use Neon branches as local databases. RDS has no equivalent, so keep a
small Neon project for development or use local PostgreSQL.

## 8. Migrations by hand

Nothing migrates automatically, and the image does not either. RDS is private, so
`make migrate-prod` from a PC needs a tunnel (SSM port forwarding) or must run on the
server with the owner login. Freeze migrations from the final copy until the switch is accepted.

## 9. The switch

1. Announce a window. Stop merges to `main` and Make DB loads (everything in `pipeline/tools/` that writes to the database). **Loads stay stopped until step 7 of the plan**: one that reaches Neon after step 2 would be missing on RDS.
2. Ahead of time, while people use the site: copy `archi_data`, compare every row, then **close it to the admin**.
3. Stop the Railway server so nothing writes to Neon. **The site is down from here.**
4. Copy `user_data` (36 MB in development). Compare every row, index and sequence. Sign in as each login. Mark both databases as live, for which `archi_data` is opened to the admin and closed again.
5. Start the AWS server with an empty Redis. Test by its direct address: sign-in, search, swipe, report, photo upload. The accounts, boards and photos made while testing are real ones: delete them.
6. Move the DNS record. Watch errors and connections. **The site is up again** once visitors' computers have the new address.
7. Turn on the daily job on AWS only.
8. The dump holds personal data. Keep it only on the machine that makes the copy, and delete it once the switch is accepted.

```bash
# step 2
python3 db_copy.py $E --from SOURCE:archi_data --to TARGET:archi_data
python3 db_compare.py $E --from SOURCE:archi_data --to TARGET:archi_data --neighbours
#   as the admin, connected to user_data:  REVOKE make_db_loader FROM CURRENT_USER;
# step 4
python3 db_copy.py $E --from SOURCE:user_data --to TARGET:user_data
python3 db_compare.py $E --from SOURCE:user_data --to TARGET:user_data
python3 db_roles.py $E --side TARGET
#   as the admin, connected to user_data:  GRANT make_db_loader TO CURRENT_USER;
python3 db_copy.py $E --to TARGET:archi_data --open
#   as the admin, connected to user_data:  REVOKE make_db_loader FROM CURRENT_USER;
python3 db_copy.py $E --to TARGET:user_data --open
```

Every script ends with a non-zero exit code when something is wrong. Then stop and go back (§10); nothing on Neon was changed.
How long each step took on one PC, and which part is downtime: [move-rehearsal.md, section 3](move-rehearsal.md#3-the-full-timed-run).

## 10. Rollback

**Before new users write to RDS** (up to step 6): point DNS back and start Railway. Nothing is lost. To try again another day,
as long as nothing was ever copied back (otherwise: [switching again](#switching-again-after-a-way-back)):

1. `GRANT make_db_loader TO CURRENT_USER;`
2. If step 4 had marked them live: `COMMENT ON DATABASE archi_data IS 'aws-move: copied';`, and the same for `user_data`. Without exactly this mark the scripts refuse to touch them.
3. Start again at §9, step 1. Empty the AWS server's Redis before that server starts again.

**After that**, what was written on AWS has to be copied back. It costs a second time of standing still, about as long as the first.
Agree beforehand on a cut-off (for example 2 hours) after which problems are fixed forward. The copy goes into two **new** databases on
Neon, so the old ones stay as they were. Rehearsed in this order:

1. While people use the site: stop Make DB loads, `GRANT make_db_loader TO CURRENT_USER;`, create the new databases, copy `archi_data`, compare, `REVOKE make_db_loader FROM CURRENT_USER;`.
2. Stop the AWS server. **The site is down from here.** Copy `user_data`, compare, sign in as each login, mark both as live.
3. **Empty the Redis of the old server** (`redis-cli flushall`).
4. Start Railway with `DB_NAME=user_data_back` **and** `BUILDINGS_DB_NAME=archi_data_back`. With only the first, the old server shows the old buildings. Test, then point DNS back.

```bash
# step 1, between GRANT and REVOKE
python3 db_init.py $E back
python3 db_copy.py $E --from TARGET:archi_data --to SOURCE:archi_data_back
python3 db_compare.py $E --from TARGET:archi_data --to SOURCE:archi_data_back
# step 2
python3 db_copy.py $E --from TARGET:user_data --to SOURCE:user_data_back
python3 db_compare.py $E --from TARGET:user_data --to SOURCE:user_data_back
python3 db_roles.py $E --side SOURCE --suffix _back
python3 db_copy.py $E --to SOURCE:archi_data_back --open
python3 db_copy.py $E --to SOURCE:user_data_back --open
```

- **Why empty a Redis that has `allkeys-lru`?** They do different jobs. The policy decides what a *full* Redis drops, so that it never refuses a write. It does not drop what is *out of date*: with the policy on and nothing dropped, the old server went on showing a building as it was before the switch until its Redis was emptied ([tried](move-rehearsal.md#6-ways-back)). Emptying costs only what the [table of Redis contents](all-on-aws.md#what-the-rest-of-the-server-needs) lists, and no one is signed out. Empty all of it while no server uses it, not single keys.
- If the uploaded photos have moved too (step 8 of the plan), they and their addresses go back in the same standstill: [all-on-aws.md, section 2](all-on-aws.md#2-images-r2-to-s3).
- After this way back the live buildings on Neon are in `archi_data_back`. Make DB must load there (`DB_NAME` in `pipeline/.env`), not into the old `archi_data`, or the site will not show it. Rehearsed with changes made in SQL, not with Make DB's own loaders.
- What cannot be brought back: [move-rehearsal.md, section 6](move-rehearsal.md#6-ways-back).
- If Make DB has not loaded into RDS yet, `archi_data` on Neon is still current and copying it back could be left out. This shorter way was not rehearsed, and `db_roles.py` would report the empty `archi_data_back`.
- Keep Railway stopped but intact, and Neon's databases untouched, until the new site is accepted: the way back needs both. After that they are closed (`infra/aws/RUN.md` §3). Take an RDS snapshot before opening.

### Switching again after a way back

The newest data is now on Neon in `user_data_back` and `archi_data_back`. The two databases without `_back` ended at the first switch.
**Copying those would lose everything written since, and the comparison would still say "the same"**, because it compares with
what it is given. `db_copy.py` refuses them while the `_back` ones are marked as live. Rehearsed in this order:

1. While people use the site: stop Make DB loads. `GRANT make_db_loader TO CURRENT_USER;`. Release the databases on RDS: `COMMENT ON DATABASE archi_data IS 'aws-move: copied';`, and the same for `user_data`. From here on their old content may be deleted; it was copied back and compared in the way back. Copy `archi_data_back`, compare, `REVOKE make_db_loader FROM CURRENT_USER;`.
2. Stop Railway. **The site is down from here.** Copy `user_data_back`, compare, sign in as each login, mark both as live.
3. Empty the Redis of the AWS server: it ran before. Then §9 from step 5 on. Make DB loads into RDS again.

```bash
# step 1, between GRANT and REVOKE
python3 db_copy.py $E --from SOURCE:archi_data_back --to TARGET:archi_data
python3 db_compare.py $E --from SOURCE:archi_data_back --to TARGET:archi_data --neighbours
# step 2
python3 db_copy.py $E --from SOURCE:user_data_back --to TARGET:user_data
python3 db_compare.py $E --from SOURCE:user_data_back --to TARGET:user_data
#   then as in §9 from db_roles.py on
```

- If the photos had moved: copy them `--from SOURCE --to TARGET` in step 1 and again in step 2, and change the addresses `--on TARGET:user_data` in step 2, as in the first move.
- Another way back after that needs the names `user_data_back` and `archi_data_back` again, and the scripts refuse to overwrite them. Rename the two first (`ALTER DATABASE ... RENAME TO ...`). Not rehearsed.

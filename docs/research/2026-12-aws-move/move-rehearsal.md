# Rehearsal of the move: both databases and the photos, on one PC

**Date** 2026-12-25 · **Branch** `feature/claude-aws-move-rehearsal` (local only, never pushed) · **Base** `feature/claude-joined-rehearsal` dca23be, its final version

Verdict: the move and every way back work with generated data at production's row counts. Nothing real was
contacted: the containers sit on a network without internet, and the scripts refuse hosts that are not local.

Scripts and how to start them: [backend/aws-move/README.md](../../../backend/aws-move/README.md).
Plan: [all-on-aws.md](all-on-aws.md), [cutover-checklist.md](cutover-checklist.md).

## 한국어 요약

| 연습한 것 | 결과 |
|---|---|
| 데이터베이스 2개 옮기기 | 모든 행과 색인이 원본과 같음을 확인했습니다 |
| 사진 옮기기 | 1,502장 모두 같습니다. 먼저 세어만 보는 연습 실행은 아무것도 쓰지 않았습니다 |
| 되돌리기 | 서버를 바꾸기 전과 후 모두 됩니다. 바꾼 뒤 새로 쓴 글과 사진도 함께 돌아옵니다 |
| 되돌린 뒤 다시 옮기기 | 됩니다. 세 기간에 쓴 내용이 모두 남았습니다. 옛 데이터베이스를 잘못 고르면 스크립트가 거부합니다 |
| 서비스가 멈추는 시간 | 이 PC에서 기계가 쓴 시간은 옮길 때 9.1초, 되돌릴 때 9.8초, 다시 옮길 때 11.0초. 실제로는 네트워크, 주소 전환, 사람의 확인 시간이 더해지며, AWS에서 다시 재야 압니다 |
| 확인하지 못한 것 | 실제 네트워크 속도, AWS와 Neon·R2의 고유한 동작 |

## 1. Setup

| | Source, stands for | Target, stands for |
|---|---|---|
| Database | PostgreSQL 17.12, pgvector 0.8.0 (Neon) | PostgreSQL 17.12, pgvector 0.8.6 (RDS), limited to 2 CPU and 2 GB |
| Locale | `C.UTF-8` (**assumed**, see §8) | server default `en_US.utf8`, RDS's default as far as known; the two databases get the source's |
| Admin | `neondb_owner`, not a superuser | `trial_admin`, not a superuser, `CREATEDB CREATEROLE`; roles from `backend/trial-init.sql` |
| Photos | SeaweedFS 4.59, buckets `avatars`, `works` (R2) | SeaweedFS 4.59, buckets `move-avatars`, `move-works` (S3) |

Tools, the same as in the real move: `pg_dump`/`pg_restore` 17.12, rclone 1.76.1, Python 3.11 with psycopg2 2.9.10.
The new server's Redis has 128 MB and `allkeys-lru`, as planned. PC: Windows 11, Docker 28.0.4, 32 threads. SeaweedFS was chosen because it is free (Apache-2.0) and maintained.

### Data, all made up

| | Rehearsed | Recorded for the real one ([database.md](database.md)) |
|---|---|---|
| `archi_data` | 1,351 MB, 6 tables, 799,697 rows | 1,151 MB + about 320 MB for `building_images` |
| buildings | 39,478 rows, 384-number vectors, all different | 39,478 |
| architects / `building_images` | 14,216 / 699,038 | same |
| `user_data` | 33 MB, 39 tables, about 17,200 rows, 34 sequences | 36 MB (development) |
| Photos | 1,500 files (1,502 when copied, after the server's checks), 1.31 GB, largest 230 MB | development 17 files, 12 MB; **production unknown** |

- Full scale for both databases. The number of photos is a guess, because production's is not known.
- Structure from Django's migrations and Make DB's own table definitions. Make DB's
  `neon_schema_snapshot.py` finds the made-up `archi_data` **identical** to the committed production snapshot.
- Vector indexes here take 105 MB, against the 259 MB recorded for Neon. They were built once, after the load.
- Awkward on purpose: Korean, quotes, line breaks, NULL, empty strings, nested JSON, arrays, time zones, long text,
  an empty table, sequences ahead of the rows; photo names with Korean, spaces and `+&=%`, two empty files, one of
  230 MB, one without a content type, some with cache headers.

## 2. Commands

From `backend/aws-move`, in bash. `run.sh` holds the exact order; these are the commands inside it.

```bash
docker compose --env-file rehearsal.env --profile api build
./make-data.sh                        # about a minute; ./make-data.sh 0.02 150 for a quick look
./reset-target.sh && ./prove.sh       # §5 and §6, about 4 minutes
./run.sh                              # §3 and §6, about 5 and a half minutes
```

```bash
E="--env rehearsal.env"               # inside the tools container
python3 db_init.py $E target
python3 db_copy.py $E --from SOURCE:archi_data --to TARGET:archi_data        # ahead of time
python3 db_compare.py $E --from SOURCE:archi_data --to TARGET:archi_data --neighbours
#   as the admin, connected to user_data: REVOKE make_db_loader FROM CURRENT_USER
# --- write freeze begins: stop the old server ---
python3 db_copy.py $E --from SOURCE:user_data --to TARGET:user_data
python3 db_compare.py $E --from SOURCE:user_data --to TARGET:user_data
python3 db_roles.py $E --side TARGET
#   as the admin, connected to user_data: GRANT make_db_loader TO CURRENT_USER
python3 db_copy.py $E --to TARGET:archi_data --open
#   as the admin, connected to user_data: REVOKE make_db_loader FROM CURRENT_USER
python3 db_copy.py $E --to TARGET:user_data --open
# start the new server, check it (api_smoke.py) --- write freeze ends ---
python3 photos.py $E --from SOURCE --to TARGET plan      # then copy, then verify
# switch the server's photo settings, then once more: plan, copy, verify
python3 avatar_urls.py $E --on TARGET:user_data --old https://OLD --new https://NEW            # then again with --apply
```

## 3. The full timed run

From an empty target, everything in cutover order, exit code 0, every check ok. Seconds. **Run 5 is the one that counts**: made on
68d2e72, with new data, the order of the [checklist](cutover-checklist.md#9-the-switch), and a second switch after the way back; 215
checks ok, none failed. Runs 1 to 4 came before the [last corrections](#10-how-the-scripts-changed) and show how much the times vary.
Repeated from empty on 3c230a7, the final scripts: 215 checks ok, none failed; downtime 9.3, 10.2 on the way back, 11.1 at the second
switch and 5.5 for the photos; whole run 327.3.

| Phase | Run 1 | Run 2 | Run 3 | Run 4 | **Run 5** | Freeze? |
|---|---|---|---|---|---|---|
| Target: logins, databases, grants | 0.1 | 0.1 | 0.1 | 0.2 | **0.2** | no |
| `archi_data`: dump | 8.2 | 7.7 | 8.3 | 7.9 | **7.9** | no |
| `archi_data`: tables, rows | 24.3 | 23.8 | 24.3 | 23.3 | **24.4** | no |
| `archi_data`: keys and ordinary indexes | 1.6 | 1.7 | 1.6 | 1.6 | **1.8** | no |
| `archi_data`: 2 vector indexes | 6.4 | 6.6 | 6.5 | 6.5 | **6.2** | no |
| `archi_data`: vacuum and statistics | 2.1 | 2.4 | 2.2 | 2.2 | **2.3** | no |
| `archi_data`: comparison, every row | 23.1 | 23.3 | 24.2 | 23.2 | **23.9** | no |
| **`user_data`: copy, all steps** | 0.7 | 1.3 | 1.3 | 1.3 | **1.3** | **yes** |
| **`user_data`: comparison, every row** | 0.5 | 0.5 | 0.5 | 0.5 | **0.5** | **yes** |
| Photos: dry run | 0.1 | 0.1 | 0.1 | 0.1 | **0.1** | no |
| Photos: copy, 1.31 GB | 3.1 | 3.2 | 3.2 | 3.2 | **3.0** | no |
| Photos: verify, every byte and header | 2.4 | 2.8 | 2.4 | 2.4 | **2.4** | no |
| Photos: second copy after the switch, 1 new file | 0.3 | 0.2 | 0.3 | 0.3 | **0.3** | no |
| Photo addresses: 53 to 55 changed | under 0.1 | under 0.1 | under 0.1 | under 0.1 | **under 0.1** | no |
| Way back: `archi_data` copy, all steps | 40.2 | 40.0 | 40.4 | 40.1 | **39.6** | no |
| Way back: `archi_data` comparison | 24.4 | 24.0 | 23.5 | 23.5 | **23.9** | no |
| **Way back: `user_data` copy, all steps** | 1.4 | 1.3 | 1.3 | 1.3 | **1.3** | **yes** |
| **Way back: `user_data` comparison** | 0.4 | 0.5 | 0.5 | 0.5 | **0.5** | **yes** |
| Second switch: `archi_data` copy, all steps | | | | | **42.9** | no |
| Second switch: `archi_data` comparison | | | | | **23.2** | no |
| **Second switch: `user_data` copy, all steps** | | | | | **1.4** | **yes** |
| **Second switch: `user_data` comparison** | | | | | **0.5** | **yes** |
| Until the way back is finished, checks included | 225.8 | 224.5 | 227.0 | 225.0 | **225.7** | |
| Whole run with the second switch | | | | | **323.8** | |

### What is downtime

From stopping the old server until the new one has passed every check:

| | Run 1 | Run 2 | Run 3 | Run 4 | Run 5 |
|---|---|---|---|---|---|
| **Switch of the databases and the server** | 7.9 | 8.5 | 8.7 | 9.3 | **9.1** |
| **Way back after the switch** | 9.0 | 9.9 | 10.0 | 10.2 | **9.8** |
| **Second switch, after the way back** | | | | | **11.0** |
| Photo switch: one server restarting with new settings, and its checks | 6.8 | 5.3 | 5.8 | 5.7 | **5.9** |

Run 5 of the database switch in parts: stop the old server 1.2, copy and compare `user_data` 2.4, sign in as each login and mark
both databases as live, with `archi_data` opened to the admin and closed again, 1.7, start the new server and check it 3.8.
The second switch took 1.9 longer: the photo addresses and the last photos fall inside its freeze, and the check of the server took 0.5 more.
On AWS the photo switch need not stop anything if the new container starts before the old one ends; that was not tried here.

**This is machine time only.** The real freeze also holds the DNS change, up to 60 seconds until everyone's computer
knows the new address, and the checks by people in [checklist §9](cutover-checklist.md#9-the-switch). None of these was measured.

Everything else happens while people use the site. `archi_data` takes far longer than `user_data` but needs no
freeze, because only Make DB writes to it and its loads are paused from that copy on.

## 4. The comparison

`db_compare.py` reads every row of every table and materialized view on both sides, in every schema that is not PostgreSQL's own.
It takes the MD5 of each row as text, sorts these and takes the MD5 of the whole, so row order does not matter and duplicates count.

| Covered | How |
|---|---|
| Rows, sequences, indexes (definition and validity), constraints, extensions, locale | Compared one by one |
| Everything else that `pg_dump --schema-only` prints: columns, views, functions, types, triggers, comments | Line by line |
| Large objects, foreign tables | Not compared. **If either side has any, the result is DIFFERENT** |
| Owners, grants, default grants | Not here, and it says so: they differ by plan. `db_roles.py` signs in and checks them |
| `ALTER DATABASE ... SET`, `ALTER ROLE ... SET` | Not at all, and it says so (§8) |

| | `archi_data` | `user_data` |
|---|---|---|
| Tables, rows | 6, 799,697 the same | 39, all rows the same |
| Indexes / constraints / sequences | 43 / 42 / 0 the same | 159 / 126 / 34 the same |
| Lines of structure | 235 the same | 1,021 the same |
| Only difference | pgvector 0.8.0 -> 0.8.6, expected and printed | none |

- **Vector indexes**: both valid, and chosen by the planner itself for a nearest-neighbour query.
- **Search answers** may differ slightly, because this kind of index is approximate. Over 100 questions in
  six runs the old index found 92.7 to 94.7 % of the exact ten nearest buildings, the new one 92.8 to 94.5 %, and the two agreed
  on 96.8 to 98.7 %. For architects: 96.4 to 98.6 %, 97.5 to 98.8 %, and 97.4 to 99.8 %. Independent repeats also saw 92.7 and 98.6 %, and agreements of 96.7 and 96.9 %. The vectors are made up, so production's figures will differ.
- **Logins** (`db_roles.py`, real sign-ins): `make_web` only reads `archi_data`; `make_web_app` reads and writes
  `user_data` and may use its 34 sequences but creates nothing; `make_db_loader` does everything in `archi_data`.
  Each is refused by the other database. Every table, index and sequence belongs to its database's owner. Tables and sequences
  that are created later get the same rights.
- **The server** of this branch, on the target (`api_smoke.py`): public pages without signing in, a new account,
  sign-in, English and Korean search, discovery, swipes, vector ranking, a photo upload. No hidden building appeared.

## 5. Damage and refusals: does the checking work?

All of it by `prove.sh` at full scale, last on 3c230a7: three parts, "ALL PROVEN" each, with 9 (`archi_data`), 36 (`user_data`) and 47 (photos) script calls ending as expected.

`prove.sh` makes each of these happen and insists on the exit code. All were as expected.

| Done on purpose | Seen |
|---|---|
| Made-up host names (`*.move-test.invalid`) for each of the four places | `REFUSED ... Nothing was contacted.`, exit 1 |
| One time changed by a microsecond | `recommendation_sessionevent` differs, exit 1 |
| One sequence set back by one | that sequence differs, exit 1 |
| One of 699,038 rows deleted | 699038 -> 699037 rows, exit 1 |
| One of 384 numbers of one vector changed by 0.0001 | `canonical_v2_buildings` differs, exit 1 |
| One vector index dropped | that index is missing, exit 1 |
| Each of these undone | the same again, exit 0 |
| Database copy killed (`kill -9`) in the middle of the load | 6 tables and 16 MB left behind; the same command started again cleanly |
| `db_copy.py` killed while it empties a finished copy, once before copying again and once with `--empty` | some of the 39 tables left, marked as copying; `--open` refuses it; the same copy started again cleanly |
| Copy onto a live database, or emptying it | `REFUSED`, exit 1. The same after `COMMENT ON DATABASE x IS NULL`; allowed after `COMMENT ON DATABASE x IS 'aws-move: copied'`, and both databases could then be emptied and copied again |
| A finished copy copied onto itself; the same with the source reached under another name for the target server | `REFUSED ... are the same database`, exit 1, nothing changed. `db_compare.py` refuses it too |
| Another database copied over a finished copy | `REFUSED ... holds a finished copy of another database`, exit 1, nothing changed |
| A materialized view, a table in another schema, a comment, a large object, a foreign table, each on one side only | named, exit 1 |
| After a way back: the old `archi_data` or `user_data` copied again (`run.sh`) | `REFUSED ... _back is live`, exit 1 |
| Photo dry run | target holds 0 files before and after |
| All photo steps together | source buckets as before: names, sizes, checksums, dates, headers |
| Photo copy killed halfway | `verify` fails; `plan` lists only the rest; `copy` adds the rest; `verify` passes |
| Photo copy run again | 0 files, 0 bytes |
| One byte of a photo changed, one cache header lost, one photo missing | `verify` fails each time |
| A photo that differs under the same name, in either direction | `plan` and `copy` name it and end with exit 1; `--replace` takes the version of the side copied from and keeps the other; `verify` passes |
| A photo uploaded again after the copy, in either direction: the same bytes | nothing to copy, exit 0; `verify` passes |
| The same with other bytes of the same size, also in a file sent in parts, which has no md5 | `plan` and `copy` name it, exit 1; `--replace` works; `verify` passes |
| Two photo names that look alike but are different Unicode | two files; a missing one is noticed |
| Address dry run | database unchanged |
| Address change run twice | second time 0 rows; look-alike hosts, Google and Kakao addresses untouched |

### Single tests, to repeat

`prove.sh` does not contain these. In `backend/aws-move`, after `run.sh`, which leaves the old `archi_data` and `archi_data_back` side by side:

```bash
export MSYS_NO_PATHCONV=1; C="docker compose --env-file rehearsal.env"
tool(){ $C exec -T tools python3 "$1" --env rehearsal.env "${@:2}" </dev/null 2>&1 | grep 'REFUSED\|failed\|FAIL\|building as\|RESULT\| s  empty\|its dump' | cut -c1-110; }
as(){ $C exec -T -e PGPASSWORD=$2 tools psql -qXAt -v ON_ERROR_STOP=1 -h target-db -U "$1" -d "$3" "${@:4}"; }
old_server(){ API_DB=source API_DB_SUFFIX=$1 $C --profile api up -d api 2>/dev/null
  tool api_smoke.py --side SOURCE --suffix "$1" --files SOURCE:avatars --photo-base https://pub-old.example.com; }
empty_redis(){ $C exec -T redis redis-cli flushall </dev/null; }

# 1. A Redis with allkeys-lru still has to be emptied (§6)
empty_redis; old_server ''; old_server _back        # the second one: FAIL, the building's old name; 1 failed
empty_redis; old_server _back                       # 0 failed

# 2. Releasing a live database
sql(){ as trial_admin local user_data -c "$1" </dev/null; }
sql 'GRANT make_db_loader TO CURRENT_USER'
tool db_copy.py --to TARGET:archi_data --empty      # REFUSED: live
sql 'COMMENT ON DATABASE archi_data IS NULL'
tool db_copy.py --to TARGET:archi_data --empty      # REFUSED: tables that this script did not put there
sql "COMMENT ON DATABASE archi_data IS 'aws-move: copied'"
tool db_copy.py --to TARGET:archi_data --empty      # empties it

# 3. db_roles.py notices when rights on later tables are missing
sql 'ALTER DEFAULT PRIVILEGES REVOKE DELETE ON TABLES FROM make_web_app'
tool db_copy.py --from SOURCE:archi_data_back --to TARGET:archi_data
tool db_roles.py --side TARGET                      # FAIL make_web_app: 3 of 4 rights on tables that are created later
sql 'ALTER DEFAULT PRIVILEGES GRANT DELETE ON TABLES TO make_web_app'
tool db_roles.py --side TARGET                      # 0 failed

# 4. A source with a type, a function and a schema of its own: the copy can be repeated
src(){ $C exec -T -e PGPASSWORD=local tools psql -qXAt -v ON_ERROR_STOP=1 -h source-db -U "$1" "$2" -c "$3" </dev/null; }
U='--from SOURCE:user_data_back --to TARGET:user_data'
src neondb_owner user_data_back "CREATE TYPE mood AS ENUM ('good'); CREATE FUNCTION f(mood) RETURNS int LANGUAGE sql AS 'SELECT 1';
  CREATE SCHEMA other; CREATE TABLE other.t AS SELECT 'good'::mood AS m; CREATE MATERIALIZED VIEW other.m AS SELECT * FROM other.t;
  GRANT USAGE ON SCHEMA other TO dump_reader; GRANT SELECT ON ALL TABLES IN SCHEMA other TO dump_reader"
sql "COMMENT ON DATABASE user_data IS 'aws-move: copied'"
tool db_copy.py $U; tool db_copy.py $U; tool db_compare.py $U          # RESULT: the same

# 5. A vector index that is invalid at the source
valid(){ src postgres archi_data_back "UPDATE pg_index SET indisvalid = $1 WHERE indexrelid = 'idx_canonical_v2_architects_embed_hnsw'::regclass"; }
valid false; tool db_copy.py --from SOURCE:archi_data_back --to TARGET:archi_data    # 2 vector indexes, its dump 1; nothing is restored
valid true

# 6. Checklist §1 to the letter, on an empty target, as an admin with another name that is not a superuser
./reset-target.sh
$C exec -T -u root target-db sh -c 'echo "trusted = true" >> /usr/share/postgresql/17/extension/vector.control' </dev/null   # as on RDS
as local local postgres -c "CREATE ROLE rds_boss LOGIN CREATEDB CREATEROLE PASSWORD 'boss'" </dev/null
L="TEMPLATE template0 ENCODING 'UTF8' LOCALE 'C.UTF-8'"
as rds_boss boss postgres -c "CREATE DATABASE user_data $L" </dev/null
sed -n '/^-- From here on/,$p' ../trial-init.sql | sed "s/PASSWORD 'local'/PASSWORD 'real'/; s/OWNER make_db_loader;/OWNER make_db_loader $L;/" |
  as rds_boss boss user_data; echo "exit $?"
as rds_boss boss archi_data -c 'select extversion from pg_extension' -c 'select datname, datcollate from pg_database' </dev/null
```

Seen: as the remarks say; the sixth ends with exit 0, pgvector 0.8.6, and `C.UTF-8` for both databases.

## 6. Ways back

Each was run and checked with the same comparison.

| When | How | Result |
|---|---|---|
| Before the switch | `db_copy.py --to TARGET:x --empty` ([open `archi_data` to the admin first](#the-admins-access-to-archi_data)), start the old server | Under a second. The source is the same as its fingerprint from before |
| After the switch, new rows and photos on the target | New databases `user_data_back`, `archi_data_back` next to the old ones, filled by the same copy script the other way round; `photos.py --from TARGET --to SOURCE copy`; addresses changed back; the old server started with `DB_NAME=user_data_back` and `BUILDINGS_DB_NAME=archi_data_back` | Nothing lost, including changed and deleted rows. The old databases were not touched |
| Photo addresses | `avatar_urls.py` with `--old` and `--new` swapped | Every row as before |
| Switching again after a way back ([checklist §10](cutover-checklist.md#switching-again-after-a-way-back)) | Both databases on the target released, then filled from `user_data_back` and `archi_data_back` | Nothing lost: see below |

`run.sh` goes the whole way: rows changed, added and deleted by the server and by Make DB's login on the target, new
photos on both stores, then back, compared, and the old server answering with the returned data.
An earlier version of this rehearsal forgot `BUILDINGS_DB_NAME`: everything had been copied back, but the old server
still showed the old buildings, and no check noticed. The server check now asks for a building that Make DB changed
and compares it with the database; it failed on the wrong setting and passes on the right one.

**The old server's Redis must be emptied before it starts again**, and `allkeys-lru` does not replace that. Tried with the policy on: the
old server first ran on the old `archi_data`, then on `archi_data_back` without emptying Redis. It went on showing the building's old
name, and `api_smoke.py` failed; `evicted_keys` was 0, because Redis was far from full. After `redis-cli flushall` it showed the new
name and passed ([commands](#single-tests-to-repeat)). The policy drops keys when Redis is full, not when they are out of date.

**Switching again.** People wrote in all three periods: before the first switch, on the new server, and on the old one after the
way back. Make DB's login or its stand-in changed buildings in the last two. After the second switch `run.sh` does not rely on the comparison, which only says that a copy equals its source. It
looks for the accounts made in each period by name, and for the building and pictures that Make DB changed on either side. All were
there. The outdated `user_data`, the wrong source, holds only the accounts from before the first switch, and copying it was refused.

After the switch a way back costs a second freeze (§3). `archi_data_back` is copied before that freeze. If Make DB
has not loaded into the new database, it could be left out; that was not rehearsed.

**What cannot be brought back:**

- Photos that people deleted after the switch are deleted on the new store only. They remain in the old one.
  `photos.py ... verify` counts them ("only on"), and removing them is a manual step.
- An upload under way at the moment of either switch. The person has to repeat it.
- Redis: caches and rate-limit counters start empty.

## 7. Decisions

| Decision | Why |
|---|---|
| `pg_dump`/`pg_restore`, not replication | 33 MB inside the freeze takes a second. Replication would add settings on Neon and does not carry sequences |
| `archi_data` before the freeze, `user_data` inside it | Only Make DB writes to the first |
| Vector indexes last, with 512 MB of memory | Faster than filling them row by row; 512 MB fits a 2 GB server |
| Everything restored as the database's owner (`--role`) | Default grants then apply by themselves; `trial-reown.sql` is not needed |
| The extension is left out of the restore | It exists already, belongs to the admin, and has a newer version |
| Way back into new databases, not over the old ones | The old data stays as a second safety net |
| A copy marks its database as copying, copied from where, or live (a comment on the database) | A rerun can empty its own work, never a live database and never a finished copy of another one. `db_init.py target` stops on a second run without changing anything |
| "The same database" is decided by the number that each server gives itself (`pg_control_system()`) and the database's | One server can have several names and tunnels |
| No new option to overwrite a finished copy | There are two deliberate steps already: `--empty`, and the mark that releases a live one |
| rclone `copy --immutable`, never `sync` | It cannot delete or overwrite. The one exception takes the photo's name ([why, and who wins](all-on-aws.md#a-photo-replaced-under-the-same-name)) |

## 8. What this could not tell

- **Network.** Everything ran inside one PC. The real times depend on the line from Neon to AWS, and from R2 to S3. Run the copy
  on a machine in Seoul next to RDS.
- **RDS hardware.** Two CPUs of this PC are not two of RDS's, and its disk is not a cloud disk.
- **Neon.** Its locale was not read; `C.UTF-8` is an assumption (`select datname, datcollate from pg_database`). Also open: whether
  a sleeping database adds a delay, whether the read login may read every table, and whether the plan has room for
  the `_back` databases. The scripts need Neon's direct address: they set a read-only option at sign-in, which a
  connection pooler may refuse.
- **R2 and S3.** SeaweedFS accepts region `auto`; S3 does not, and the code change for that is still to be made
  ([all-on-aws.md §2](all-on-aws.md#2-images-r2-to-s3)). Permissions, CORS, CloudFront and photos in a browser were not tested.
- **TLS** to the databases was off here (`SSLMODE=disable`).
- Sign-in with Google, Kakao and Naver, and paid AI. Search used the built-in dictionary.
- Load: one visitor, no traffic.
- Settings that `pg_dump` leaves out: `ALTER DATABASE ... SET` and `ALTER ROLE ... SET`. Look for them on Neon with
  `select * from pg_db_role_setting`.
- Every script asks each server for its number with `pg_control_system()`. Ordinary logins may do so here. If Neon or RDS refuses, the
  scripts stop at the first sign-in, before anything is written. The words "Neon" and "Amazon RDS" in the line `reached` come from the roles
  `neon_superuser` and `rds_superuser`; a real one was never seen.
- If Neon keeps schemas of its own in a database, the copy and the comparison include them. The rehearsal on AWS will show it.
- Not tried: a second way back after a second switch, a works picture replaced through its upload link, and the extra photo copy 10
  minutes after the photo switch. Changes by Make DB were made in SQL, not with its own loaders.
- `photos.py` does not ask the stores who they are: two addresses of one store pass as two stores.

Known limits of the scripts, most of them found by the independent check, left as they are:

- **A rerun of `db_copy.py` that stops with "is not empty after dropping its tables"**: the source has a view, sequence, composite type or
  materialized view in `public` that depends on no table. The first copy works. Before each rerun drop what the message names, by hand on the
  side copied to, as the admin: `DROP VIEW`, `DROP SEQUENCE`, `DROP TYPE` or `DROP MATERIALIZED VIEW`. Then the same command works. Tried with one of each.
- `db_compare.py` ends in a traceback at a materialized view that was never filled. `REFRESH MATERIALIZED VIEW` or drop it at the source first.
- A comment of one's own on the schema `public` is not copied, so the result is always DIFFERENT, with that line shown.
- Default grants made with `IN SCHEMA` count as missing in `db_roles.py`: a false FAIL. `trial-init.sql` makes them without it.
- A photo whose headers alone changed under the same name: `plan` and `copy` pass over it, `verify` names it and fails, and `--replace` refuses it
  because the bytes are the same. Delete it on the side copied to, then `copy` again. Tried.
- A photo sent in parts and uploaded again with the same bytes is named as different, because the store has no md5 of it. `--replace` settles it.
- `--replace` twice for one photo in one direction: `/work/replaced` keeps only the version that lost last.
- A photo that people deleted on the new server is still in the old store, and a second switch brings the file back. Remove such files from the old store by hand after the way back (§6).

## 9. What this rehearsal changed in the plan

A record. All of it is now in [cutover-checklist.md](cutover-checklist.md), [all-on-aws.md](all-on-aws.md) and
`backend/Dockerfile.aws.dockerignore`; where the wording differs, those files count.

| Where | Change |
|---|---|
| [Checklist §1](cutover-checklist.md#1-preparation-no-user-impact), create databases | Create **both** target databases with the source's locale: `CREATE DATABASE x TEMPLATE template0 ENCODING 'UTF8' LOCALE '...'`. `trial-init.sql` creates `archi_data` with the server's default. `db_init.py` does it. A database made from `template0` starts without pgvector, so keep the script's `CREATE EXTENSION` line. [Followed literally](#single-tests-to-repeat): works |
| Checklist §1, restore | Use `db_copy.py` in place of the single `pg_restore` line. It builds the vector indexes last and checks them, and a rerun starts cleanly |
| Checklist §1, "close `archi_data` to the admin" | Moved to §9: closed once `archi_data` is copied and compared, opened only to mark it as live, closed again before the new server starts. [What needs it open](#the-admins-access-to-archi_data) |
| [Checklist §10](cutover-checklist.md#10-rollback), first line | `GRANT make_db_loader TO CURRENT_USER;` comes first in every way back that touches `archi_data`: it is read as the admin |
| Checklist §1, read-only login | A login on Neon that can read **every** table and sequence of both databases, for the dump and the comparison |
| [Checklist §9](cutover-checklist.md#9-the-switch), step 2 | After the copy compare `archi_data` in full, and keep Make DB's loads paused from then until step 7 of the plan |
| Checklist §9, step 4 | "Compare row counts" becomes `db_compare.py` and `db_roles.py`. Both fit in the freeze: 0.5 seconds, and with marking as live 1.8 |
| Checklist §9, step 5 | The trial account and photo made while testing are real rows. Delete them |
| [Checklist §10](cutover-checklist.md#10-rollback) | "Going back loses what was written on AWS unless it is copied back": copying back is now a tested step (§6), with a second freeze, `DB_NAME=user_data_back` and `BUILDINGS_DB_NAME=archi_data_back`. Empty the old server's Redis first (§6): it keeps building cards for an hour. It works for as long as Railway and Neon are kept |
| [all-on-aws.md §2](all-on-aws.md#2-images-r2-to-s3), copy | `rclone copy` needs `--metadata`. Without it the content type arrived but `Cache-Control` was lost, and `rclone check` does not notice. `photos.py verify` does |
| all-on-aws.md §2, order | Copy; switch the server; copy again at once; verify; then change the addresses. Between switch and second copy the newest photos are missing, and a replaced profile photo is not cleaned up until its address is changed |
| all-on-aws.md §2, buckets | S3 bucket names are normally unique across all of AWS, so a plain name such as `avatars` is probably taken. `R2_AVATAR_BUCKET` and `R2_WORKS_BUCKET` change too, not only the keys |
| all-on-aws.md §2, buckets | Set a rule that removes unfinished multi-part uploads; a killed copy can leave some behind (not checked here) |
| `backend/Dockerfile.aws.dockerignore` | `aws-move` added: these scripts ended up in the server's image. Rebuilt, the image has no such folder and its 262 files equal the branch's. [`trial-check.py`](../2026-12-repo-merge/joined-rehearsal.md#6-container-trial) on it: 42 checks, 0 failed |
| Checklist §10, trying again after a switch that was called off | Open `archi_data` to the admin, mark both databases as copied (§5), start over |
| Checklist §10, Make DB after a way back | It must load into `archi_data_back`, the database the old server then reads. Rehearsed later, with changes made in SQL |
| Checklist §10, switching again after a way back (new) | The source is then `user_data_back` and `archi_data_back`. The retry list above it was the only one, and following it lost everything written since the first switch without any message |
| all-on-aws.md §2, a photo replaced under the same name (new) | Which side wins, and the command. Before, copy and verify stopped without a next step. New too: copy once more 10 minutes after the photo switch |
| Checklist §9, step 8 (new) | The dump holds personal data. Keep it on the machine that makes the copy and delete it once the switch is accepted |

### The admin's access to `archi_data`

As `run.sh` does it, signed in as the admin and connected to `user_data`:

```bash
psql -h target-db -U trial_admin user_data -c "REVOKE make_db_loader FROM CURRENT_USER"
psql -h target-db -U trial_admin user_data -c "GRANT make_db_loader TO CURRENT_USER"
```

| Step | Result |
|---|---|
| Copy and compare `archi_data`, then REVOKE | The same |
| Closed: copy and compare `user_data`, `db_roles.py`, the new server and `api_smoke.py`, which reads `archi_data` as `make_web` | Work |
| Closed: `db_copy.py` with `--open`, `--empty` or `--from` on `archi_data`, `db_compare.py` on it | Stop at sign-in, exit code 1: "permission denied for database" (tried on the small set) |
| GRANT, then `--open`, then REVOKE | Works |
| Way back: GRANT, copy and compare `archi_data` into `archi_data_back`, REVOKE | Works; everything after it runs with `archi_data` closed |

### What changes for the real move

**Where: on the new AWS server itself**, before it serves anyone. It is the only machine that reaches RDS, which is private; it reaches Neon and R2 over
the internet; and it stands in Seoul, next to RDS. So no tunnel is needed. **Not rehearsed on AWS.** The form of the command was tried
on this PC, on the rehearsal's network and without `--allow-remote`: `db_copy.py`, `db_compare.py` and `photos.py plan` worked.

```bash
# On the server, with Docker, in backend/aws-move of a copy of this repository. In tmux, so that a lost connection ends nothing.
docker build -t aws-move-tools -f tools.Dockerfile .    # PostgreSQL 17 clients, rclone, Python; nothing else to install
mkdir -m 700 ~/aws-move-work                            # becomes /work: dumps, logs, replaced photos
move(){ docker run --rm -v "$PWD:/aws-move:ro" -v ~/aws-move-work:/work -v ~/aws-move.env:/settings.env:ro aws-move-tools "$@"; }
E='--env /settings.env --allow-remote'
move python3 db_copy.py $E --from SOURCE:archi_data --to TARGET:archi_data       # every "python3 ..." of the checklist: "move python3 ..."
docker run --rm -it aws-move-tools psql "host=<RDS> dbname=user_data user=<admin> sslmode=require"      # GRANT, REVOKE, COMMENT; asks for the password
```

`compose.yml` is not used there: its network has no way out, on purpose. `~/aws-move-work` holds personal data: delete it once the switch is
accepted. It needs room for the dumps, about 600 MB here for one switch and 1.8 GB after a way back and a second one.

**From a PC through a tunnel instead** it would work too, but slower, and the guard against real servers does not help: the
address is then `localhost`. Only the line `reached` tells what answered.

A way back and a second switch run on the same machine, beside the API while it serves people. How much that slows either was not measured.

What differs from the rehearsal:

1. A copy of `rehearsal.env` outside the repository (`~/aws-move.env`, readable only by you) with real values, `SSLMODE=require`, without `TARGET_DB_SUPER`.
2. `--allow-remote` on every command.
3. `db_init.py target` signs in as the superuser of the stand-in, as `trial-init.sql` expects. RDS has none: run the
   marked part of `trial-init.sql` by hand as the RDS admin, with real passwords and the locale above.
4. `db_init.py back` grants to logins named as in `trial-init.sql`; use the names that exist on Neon.
5. Buckets are created beforehand.
6. The server's address must be allowed on Neon, if Neon limits addresses, and in the security group of RDS.
7. `prove.*`, `make-data.sh`, `reset-target.sh` and `run.sh` are never used.

## 10. How the scripts changed

Found while rehearsing. The first two rows were corrected before run 3, the third before run 4, the last one after run 5, the others before it:

| Found | Commit |
|---|---|
| Emptying a database stopped on another session's temporary table; a second way back stopped because its databases existed | a296261 |
| After the way back the old server still read the old `archi_data` (§6); shell scripts were not executable outside Windows | 1a52cbe |
| `run.sh` never closed the admin's access and `api_smoke.py` read `archi_data` as the admin; the help of `db_copy.py` named a mark that does not release a live database; the rehearsal's Redis had neither limit nor policy | bc99be0 |
| `db_copy.py` accepted one database as source and target and emptied it; it replaced a finished copy of another database; after a way back it copied the outdated database again; it stopped on a source with its own schema, function or type | f5c00c2 |
| `db_compare.py` said "the same" with materialized views, other schemas, comments and large objects that differed, and without anything to compare with; `db_roles.py` missed a missing default grant | df3b84d |
| `photos.py` stopped without a next step at a photo replaced under the same name, and on file names in decomposed Unicode | 0b44594, 68d2e72 |
| `reset-target.sh` could wait forever | 8f6a188 |
| `db_copy.py` emptied a database before it marked it as copying, so a stop in between left "finished" on it and `--open` accepted it; `photos.py copy` failed without a next step when a photo was uploaded again with the same bytes. Both seen with the old scripts | 3c230a7 |

# Moving the databases and photos to Amazon: scripts and local rehearsal

Results, times, decisions and what a local run cannot tell:
[move-rehearsal.md](../../docs/research/2026-12-aws-move/move-rehearsal.md).
The plan: [all-on-aws.md](../../docs/research/2026-12-aws-move/all-on-aws.md),
[cutover-checklist.md](../../docs/research/2026-12-aws-move/cutover-checklist.md).

## Rehearse on one PC

Needs Docker and bash (Git Bash on Windows), about 15 GB of disk. No password, account or internet is used after the
images are built; the containers sit on a network without internet and publish no port.

```bash
cd backend/aws-move
docker compose --env-file rehearsal.env --profile api build
./make-data.sh                 # made-up data at production's row counts; ./make-data.sh 0.02 150 for a quick look
./reset-target.sh && ./prove.sh   # refusals, damage, breaks, way back before the switch
./run.sh                       # the whole move, timed, in cutover order, the way back after the switch, and the switch once more
docker compose --env-file rehearsal.env --profile api --profile data down -v    # remove everything again
```

## The scripts

| Script | Does | Writes to |
|---|---|---|
| `db_init.py` | Databases, logins and grants (`backend/trial-init.sql`), or the databases for the way back | target, or new databases on the source |
| `db_copy.py` | `pg_dump` and `pg_restore`, vector indexes last | the side after `--to` |
| `db_compare.py` | Every row, index, constraint, sequence, extension, comment; its `--help` says what it leaves out | nothing |
| `db_roles.py` | Signs in as each login and checks its rights | nothing (rolled back) |
| `photos.py` | `plan`, `copy`, `verify` with rclone | the side after `--to`, `copy` only; never deletes, overwrites only what `--replace` names |
| `avatar_urls.py` | Profile photo addresses to the new base; counts only, unless `--apply` | the side after `--on` |

Each has `--help`, stops at the first error with a non-zero exit code, and can be run again. `common.py` reads
settings **only** from the file after `--env`, never from `backend/.env`, and refuses every host that is not local
unless `--allow-remote` is given. **A tunnel to a real server ends on `localhost` and passes that guard**: read the line
`reached`, with which every script says what kind of server answered. `make-data.sh`, `make_*.py`, `source_init.sql`, `reset-target.sh`, `prove.*`, `api_smoke.py`,
`run.sh`, `rehearsal.env` and the compose file belong to the rehearsal only.

For the real move to AWS, `infra/aws` runs them on the server and makes the settings file: [RUN.md](../../infra/aws/RUN.md). By hand:
[move-rehearsal.md](../../docs/research/2026-12-aws-move/move-rehearsal.md#what-changes-for-the-real-move).

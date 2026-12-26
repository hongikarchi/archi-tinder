# Runbook — release develop → main (production)

**Audience**: the operator, and any agent asked to assist. This file is the only place that describes a release; other
documents link here. How the AWS side is built, and every other `archi.sh` command: [`infra/aws/RUN.md`](../../infra/aws/RUN.md).

Production runs on AWS in Seoul. **A merge to `main` changes nothing live**: a release is the merge plus the commands of section 3.

A release needs a deploy keyword from the user (`AGENTS.md` § Working and publishing). Agents never start one on their own.

## 1. Before

| Check | How | Must be |
|---|---|---|
| develop's CI | `gh run list --branch develop --limit 3` | the latest run succeeded |
| open pull requests into develop | `gh pr list --base develop --state open` | empty, or left out on purpose |
| new migrations | `git fetch origin && git diff origin/main origin/develop --name-only -- 'backend/**/migrations/*.py'` | each one read, and its order chosen (section 4) |
| new settings | `git diff origin/main origin/develop -- backend/config/settings.py` | each new name is in the secret `archi/railway-env`, or left out on purpose |
| new libraries | `git diff origin/main origin/develop -- backend/requirements.txt` | if it changed, `backend/requirements.aws.lock` was renewed; its first lines say how |
| memory fix of the tag refresh (first release only) | [2026-12-first-aws-release.md](../research/2026-12-first-aws-release.md) §4 | `git grep -c 'gc.collect()' origin/develop -- backend/apps/recommendation/taste_start/matching.py` finds 1 |
| this PC | Docker Desktop runs, `aws login --profile archi` is done, the checkout is a clean and current `develop` | `./archi.sh status` answers |

## 2. Merge

```bash
gh pr create --base main --head develop --title "Release: $(date +%F) — <summary>" \
  --body "Included PRs: #... Migrations: <list or none>. Risk: <notes>."
gh pr checks <N> --watch && gh pr merge <N> --squash --admin
```

Then `develop` has to follow `main`: **section 5, which holds an open decision**.

## 3. Release

In `infra/aws/`, from Git Bash or [a Mac](../../infra/aws/RUN.md#7-from-a-mac). Everything is built from `origin/main`; each command prints the commit it uses and may be repeated.
Times marked ~ are estimates.

| # | Command | Good when | min | Live site |
|---|---|---|---|---|
| 1 | `./archi.sh deploy-api push` | it ends without `STOPPED` | ~12: 10 to build, then the upload | unchanged |
| 2 | `./archi.sh server migrate plan` | it lists exactly the migrations of section 1. **Anything else: stop** | ~1 | unchanged |
| 3 | `./archi.sh server migrate apply` | type `migrate`; ends with `OK` for each | ~5, most of it the snapshot | may stand still for a moment while the snapshot starts |
| 4 | `./archi.sh deploy-api` | `healthy: <commit>` | ~2 | API off while the new one starts |
| 5 | `./archi.sh deploy-site`, right after 4 | `now shows releases/...` and no `NOTE` | ~3 | new for everyone who reloads |
| 6 | the checks below | all as expected | 5 | |

Between 4 and 5 the old site talks to the new API, and calls that the new API no longer has fail. Do not pause there.

```bash
S=https://archi.archibe.app
curl -s -o /dev/null -w '%{http_code}\n' $S/api/v1/meta/roles/   # 200
curl -s -o /dev/null -w '%{http_code}\n' $S/api/v1/discovery/    # 401
./archi.sh server log                                            # no errors
```

By hand: sign in, search, swipe to a result, report picture, photo upload.

## 4. Migrations: before or after the API

The API never migrates by itself, and its login may not change tables. `server migrate` uses the login that owns them. It gives up
after 5 seconds of waiting for a busy table; that migration is then undone, and the same command goes on from there.

| The migration | Order |
|---|---|
| only adds: table, nullable column, index | migrate, then the API (steps 3, 4) |
| removes or renames a column or table that the old code uses | the API first: step 4, then step 3 |
| does both | split it into two releases |
| `RunPython`, `RunSQL`, a new constraint, NOT NULL | read it and rehearse it on made-up data (`backend/aws-image/compose.yml`, with `SEED_TAG` for the old tables) |

The review of the seven that wait for the first release on AWS: [2026-12-first-aws-release.md](../research/2026-12-first-aws-release.md).

## 5. develop after the merge — OPEN, the user decides

`main` demands linear history, so a release is a squash: `main` gets the files and not the commits behind them. Until 2026-12
`develop` was then force-reset to `main`. **Doing that now would drop the 292 commits of `pipeline/` (#526) from `develop`.**
Do not force-reset while this is open.

| | Proposed: merge `main` back | Until now: force-reset |
|---|---|---|
| Command, right after the merge | `gh api -X POST repos/hongikarchi/archi-tinder/merges -f base=develop -f head=main` | see `git log` of this file |
| History of `pipeline/` | stays on `develop` | lost, unless kept on a branch or tag of its own |
| Force on a shared branch | none; the exception in HARD RULE 4 can go | once per release |
| Other clones | plain fast-forward | `tools/git-sync-develop.sh` |

Tried in a throw-away repository: the merge back changes no file, the next release has no conflict, `main` stays linear.

## 6. Way back

| What is wrong | Command |
|---|---|
| The new API does not start | nothing: `deploy-api` puts the previous one back by itself |
| It runs but is wrong | `./archi.sh deploy-api back` and `./archi.sh deploy-site back`, together |
| `back` is not the version you want, because `deploy-api` ran twice | `./archi.sh deploy-api COMMIT` |
| The database | leave the new tables: added ones do not disturb the old code. The snapshot of step 3 is the last resort. It becomes a **second** database server and lacks everything written since, so that is a decision of the user and has no command here |

Afterwards `main` gets a revert through a pull request; otherwise the next release brings the fault back.

## 7. Settings and single commands

- Settings live in the secret `archi/railway-env`, which the user edits in the AWS console. They take effect with
  `./archi.sh deploy-api`; what the site needs of them, with `deploy-site`. `infra/aws/server/settings.py` lists the names and sets
  those that belong to AWS itself.
- A management command: AWS console > EC2 > `archi` > Connect > Session Manager, then
  `sudo docker exec api python manage.py grant_admin EMAIL`. Admin access also needs a linked Google account and the address in `ADMIN_EMAILS`.

## 8. After

1. Issues close through the pull requests' `Closes #N`.
2. If the release changed the speed of search or swiping: `tools/perf/prod_bench.py --warmup 1 --stream` against the new address.
   It writes guest rows, so it needs the user's yes.

## Why these rules exist

- INFRA-DB-1, 2026-05-25: the API's login has no right to change tables.
- 2026-07-04, #259: new code ran on old tables. Hence section 4.
- 2026-09-29, #339: NOT NULL without a default gave a minute of errors. Hence "adds first".
- 2026-12-26: Railway and Vercel were replaced by AWS; until then a merge to `main` was the release.

# First release on AWS: what waits on develop

**Date** 2026-12-26 · production = `main` c3ec3c8 plus the AWS patch · develop = db9591c. How to release:
[deploy.md](../runbooks/deploy.md).

## 1. The seven migrations

Verdict: **migrate first, then the API, then the site at once.** Rehearsed on PostgreSQL 17.12 with `main`'s tables and made-up rows
(300 people, 201 contests, 199 contact requests), as an owner who is no superuser. All seven together took less than 0.3 s.

| Migration | What it does | Old code goes on? | Lock | Undo | Data |
|---|---|---|---|---|---|
| contests 0003 | published contests without a source address become `pending`; a rule forbids new ones | yes | contests, milliseconds | the rule yes; the changed rows stay `pending` | no row lost; those contests vanish from the list |
| contests 0004 | two empty columns; publish date filled from the creation date | yes | contests, milliseconds | yes | none lost |
| feedback 0001 | two new tables | yes | writes to profiles, milliseconds | yes, with the reports in them | none lost |
| social 0008 | new table for following people | yes | writes to profiles, milliseconds | yes, with the follows in it | none lost |
| messaging 0002 | contact requests become follows; their table stays, without its links to profiles | yes | **all of profiles**, milliseconds, but it has to wait for running queries | **no**: undoing changes nothing back | none lost; see below |
| notifications 0002 | nothing in the database | yes | none | yes | none |
| recommendation 0034 | nothing in the database. The new code makes new boards public | yes | none | yes | existing boards keep their setting |

What was checked:

- Every one of the 35 tables was compared before and after: only contests (the change above) and Django's own lists of tables and rights differ.
- The follows equal a list made by separate SQL: accepted requests both ways, pending ones one way, none for guests, blocked pairs,
  or a pending request to someone who opted out of being found.
- With a long query open on profiles, messaging 0002 gave up after 5 s, was undone completely, and went through on the second run.
- `main`'s image passed its whole smoke test on the new tables, and develop's image passed its own, on ARM and amd64.

Two things to know:

- messaging 0002 converts once. A contact request made between step 3 and step 4 of the release is not carried over. That matters
  only if `MESSAGING_ENABLED` is on in production.
- After a way back, the old code cannot delete a profile that follows someone, is followed, or has sent a report. It deletes
  profiles only when a guest signs in to an existing account.

## 2. Settings that develop reads and `main` did not

| Name | Without it |
|---|---|
| `TYPESAFE_API_KEY` | search recognises only words of the built-in list, not free sentences |
| `KAKAO_CLIENT_ID` | no Kakao button. The site gets it at build time as `VITE_KAKAO_REST_KEY`, by `deploy-site` |
| `KAKAO_CLIENT_SECRET` | see the Kakao console: needed when the app there has a client secret switched on |
| `KAKAO_REDIRECT_URIS` | set by `settings.py`; nothing to enter. The same address, `<site>/auth/kakao/callback`, must be registered in the Kakao console |
| `FOLLOW_ENABLED` | following people is off (404); opening a conversation needs it as well as `MESSAGING_ENABLED` |
| `JEV_MODEL`, `JEV_TIMEOUT_SECONDS` | the defaults apply |

The Kakao names existed before, but `main`'s site used another way to sign in. `R2_REGION` and `REDIS_URL` are set by `settings.py`.
No longer read: `GEMINI_THINKING_BUDGET`, `OPENAI_STRICT_SCHEMA`, `STAGE_DECOUPLE_ENABLED`.

## 3. Left over from Railway

- `send_contest_deadline_reminders` is meant to run daily at 09:00 in Korea. Nothing on AWS starts it.
- The admin page's deploy panel reads `RAILWAY_*` values, which do not exist on AWS, and its service list still names the old hosts.

## 4. Start-up and memory

All 39,478 buildings (made-up rows), amd64, 2 processors, three workers. Memory is the workers' share (PSS) together. The server
has 2 GB, shared with Redis (at most 128 MB) and the system, and 2 GB of swap.

| Image | First answer | Warm-up in the background | At rest | After 12 smoke tests |
|---|---|---|---|---|
| `main` | 4 s | 0.8 s | 559 MiB | not measured |
| develop before #531 | 4 s | 1.1 s | 585 to 633 MiB | 747 MiB |
| develop db9591c | 3 s | 7.8 s, of which tag matches 6.7 s | 843 to 860 MiB | 970 MiB |
| the same, tag matches refreshed every 15 s instead of 30 min | | | 848 MiB | 1,497 MiB, still rising (9 tests) |

**Verdict: db9591c does not fit the server for long.** With a refresh due every 2 s and requests reaching all workers, the container
went from 1,168 MiB to its limit of 1,700 MiB after 2 to 6 refreshes per worker, and stayed there by swapping. One worker reached 1 GiB
after 34 refreshes and was still growing. In production a refresh comes at most every 30 minutes per worker, and only with visitors:
the same point could come after 1 to 3 busy hours. The server has swap, so expect it to become slow before anything stops.

The matches themselves take 3 MiB per worker. The rest is memory left over from fetching them: the refresh asks for all 106 tags in one
query, in a new thread each time. In a single process, handing freed memory back (`malloc_trim`) brought 360 MiB down to 81.
A trial with twenty tags per query and `malloc_trim` after each refresh was lower (1,009 MiB after 12 tests at 15 s) but is **not
shown to level off**. The change belongs in `taste_start/matching.py`; measure it again with the 2 s run before the release.

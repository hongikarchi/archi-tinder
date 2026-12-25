# First release on AWS: what waits on develop

**Date** 2026-12-26 · production = `main` c3ec3c8 plus the AWS patch · develop = 71338ca. How to release:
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

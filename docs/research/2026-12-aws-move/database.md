# Database measurement (2026-12-24)

**Production was not measured.** Both logins in `backend/.env` point at Neon
development branches. The buildings login is SELECT-only (0 writable tables); the
app login can write (39 tables). No production read-only login is set up on this
PC, and `docs/runbooks/deploy.md` keeps production reads with the user.

The numbers below are from the development branches, in a session forced read-only.
The buildings branch has data only up to 2026-05-23 and has no `building_images`.

| | `user_data` | `archi_data` |
|---|---|---|
| PostgreSQL | 17.12 | 17.12 |
| Extensions | plpgsql 1.0 | plpgsql 1.0, vector 0.8.0 |
| Total size | 36 MB | 1,151 MB |

`max_connections` is 901 on both branches. Only the measuring session was
connected, so that says nothing about production load.

## Largest tables

| Table | Rows | Heap | TOAST etc. | Indexes | Total |
|---|---|---|---|---|---|
| canonical_v2_buildings | 39,478 | 218 MB | 581 MB | 266 MB | 1,064 MB |
| canonical_v2_architects | 14,216 | 21 MB | 28 MB | 28 MB | 77 MB |
| recommendation_project | 221 | 0.3 MB | 10 MB | 32 kB | 11 MB |
| recommendation_sessionevent | 9,187 | 4.4 MB | 40 kB | 2.1 MB | 6.5 MB |
| recommendation_analysissession | 142 | 0.4 MB | 2.9 MB | 48 kB | 3.3 MB |

Vector (HNSW) indexes: buildings 233 MB + architects 26 MB = **259 MB**. This is
what should stay in memory, so it matters more than disk when picking an instance.

## `building_images` (missing from the plan)

Make DB's handoff doc (§5.4) records 699,038 rows / 39,248 buildings applied to
production on 2026-10-26. It has no vector column; its classification columns are
still empty and will be filled later.

**Estimate: 320 MB** (228 MB table + 93 MB indexes). Method: 699,038 synthetic
rows in local PostgreSQL 17 with the table's columns, the 146-character average URL length
seen in development, and an assumed 64-character `image_asset_id`. The six partial
cover indexes are empty today and were left out. Filling the classification
columns will grow the table. Make DB's export file for the same rows is 689 MB, so
treat it as 0.3 to 1 GB until production is measured.

Working total: 1,151 + 36 + 320 MB, about **1.5 GB** (up to about 2.2 GB with the
upper bound). Production may also hold
`canonical_v2_tag_*` tables that this development branch lacks.

## Still needed from production

| Needed | How |
|---|---|
| Sizes, rows, versions, connections now | `measure_db.py DB_` and `measure_db.py BUILDINGS_DB_` with a production read-only login exported in the shell |
| Peak connections | Neon console, Monitoring. PostgreSQL keeps no history of it |

The script prints no host, user or password.

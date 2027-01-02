# Load files of the new buildings, and the tool that loads them (2027-01-02, #541)

Scope: `tools/vnext_new_buildings_bundle.py` makes the files, `tools/vnext_new_buildings_load.py` loads, checks and undoes.
Tried with the 5,000 texts that were ready and, for size, with about 30,000 copies. **Not loaded to test or live.**
Texts: `20270102_new_buildings_text.md`; pictures and covers: `20261229_new_buildings_pictures_text.md`.

## Commands

In `building-data/`, with its `.venv`. `<DATA>` is the raw data folder, `<DIR>` is `<DATA>/new_buildings_v1/load`.
`ARCHI_DATA_DSN` is the name of an environment variable with the address of the database (login `make_db_loader`).

| Step | Command | Time on the office PC |
|---|---|---|
| Make the files again when `text_full/texts.jsonl` has grown | `python tools/vnext_new_buildings_bundle.py --data <DATA>` | 1 to 3 min for 5,000; about 10 min for all (embeddings at 65 a second) |
| Dry run: does everything, prints the row counts, rolls back | `python tools/vnext_new_buildings_load.py load --dir <DIR> --dsn-env ARCHI_DATA_DSN` | as the load |
| Load | the same with `--apply --confirm-db-write` | 24 s for 3,494 rows, 183 s for 30,001 |
| Check (read only) | `python tools/vnext_new_buildings_load.py check --dir <DIR> --dsn-env ARCHI_DATA_DSN` | 15 s for 30,001 |
| Undo (dry run without the last two flags) | `python tools/vnext_new_buildings_load.py undo --dir <DIR> --dsn-env ARCHI_DATA_DSN --run <DIR>/run_<time>.jsonl --apply --confirm-db-write` | 22 s for 30,001 |

- Keep the `run_<time>.jsonl` of each load: the undo needs it. Several loads are undone last first; the tool refuses otherwise.
- Load a longer file with the same command: buildings that are there are skipped.
- The loader takes up to 2.4 GB of memory. Run it on a PC, never on the app server (2 GB).
- A dry run takes the same lock as the load: other writers to the three tables wait, readers do not (slowest read during an
  undo of 30,001 rows: 113 ms).
- After the load: the app's caches hold old lists for up to 24 hours, or until the backend and Redis are restarted.
- The live load is a release: `docs/HANDOFF_ARCHIBE_DB.md` §8.

## What changes in the database

| Table | New rows | Rows that were there |
|---|---|---|
| `canonical_v2_buildings` | the new buildings | none |
| `building_images` | their pictures | none |
| `canonical_v2_architects` | offices that it does not have | an office that gets a new building: only the columns worked out from its buildings (`DERIVED` in the loader) and `updated_at` |
| `canonical_v2_tag_stats`, `_tag_centroids`, `_tag_vocabulary` | | made again in full |

One transaction. Before the commit the loader compares the row counts, counts the rows that it wrote itself, and reads the new
rows back.

`tools/vnext_building_images_apply.py sync` makes the table equal to its file: with the file of 2026-12-29 it would delete the
new pictures.

## Rules

- **Ids.** `bld_100000` + the number of the `vnx_bld_` id; offices `arch_100000` + place in the sorted list of firms. The old
  registry (not on this PC) counts on from about 040000, so the ranges cannot meet. Six digits, because the app's URLs accept
  nothing else. All 46,767 ids are in `ids.jsonl`, loaded or not; a rerun that gives other ids stops.
- **Only publishable rows are loaded**, by the present rules (`map_row`, `validate_rows`). The rest is in `left_out.jsonl` with
  every reason and its reserved id; the same tool loads it when the reason is gone.
- **Country and city** only from the building's own address. Without a sure city, or with only a state ("CA"): NULL. The office's country is not used.
- **Doubles.** Out: possible double of a building in the app; waiting for a decision; same name and office, or same cover, as
  one in the app. Of a pair inside the set the one with more pictures goes in.
- **Office.** The app's office when its buildings come from the same Architizer firm, else a new one. The loader asks the
  live table again by firm.
- **Pictures.** Only those that downloaded, at `images.architizer.com`. `is_cover_default` only for photographs of tier 1 to 3, as in
  the present rows; a rendering can still be the shown cover.
- **Empty.** `image_derived` `{}` with `needs_image_derived_backfill`, the four R4 axes that a model fills NULL (`era` comes from
  the year), width, height and bytes NULL.
- **Embedding.** `embed_strict.make_embedding_text` and the same model, not normalised. Proof: of 500 present rows made again,
  94.2 % are equal (difference under 0.0001). The other 5.8 % have a stored vector of some other text (`bld_037904` is one): a
  flaw of the present data, not touched here.

## Counts with 5,000 texts

3,494 publishable of 46,767; 52,658 pictures; 1,017 new offices, 912 present ones get buildings. Without a city 210, without a
typology 83. With all texts: about 30,000 publishable. SHA-256 of this `manifest.json`, which holds those of the files:
`16a13e83b540abecb2f45547b735320cc23c05484ceeb3ab4cdc4b9519cb970d`.

| Reason to stay out (first one that applies) | Buildings |
|---|---|
| text not ready | 26,693 |
| address without a country | 10,205 |
| no description | 3,624 |
| possible double of a building in the app | 840 |
| no suitable cover | 834 |
| double of another new building | 579 |
| no picture | 280 |
| possible double, waiting for a decision | 182 |
| material list is noise only | 25 |
| same name and office as a building in the app | 8 |
| generic title | 3 |

A building can have several: 12,317 have no country in the address (12,283 have no address at all), 4,137 no description.

## Trial

Throwaway PostgreSQL 16.15 with pgvector 0.8.6 on the office PC, filled from the dump of 2027-01-02 (39,478 buildings, 699,038
pictures). Live is 17.12. The dump has no offices, so 14,216 were made up from the buildings: the names and facts of the real
offices, and how many of them the loader finds by firm, are **not** checked.

Dry run, load, check, second load (0 inserted), undo: all as expected. After the dry run and after the undo the md5 over all rows
of buildings, offices, pictures and tag tables is the same as before; after the load it is the same for the old buildings and
pictures.

### Size and speed with 30,001 more rows

The rows are the 3,494 repeated under new ids with disturbed vectors. So the lists of different materials and tags do not grow
as they will, and the tag tables will be larger than here.

| | Before | After |
|---|---|---|
| Database on disk | 928 MB | 1,443 MB |
| `canonical_v2_buildings` with indexes | 438 MB | 645 MB |
| its HNSW index | 76 MB | 135 MB |
| `building_images` with indexes | 383 MB | 624 MB |
| Nearest 10 (median) | 3.4 ms | 2.7 ms |
| Nearest 450, the pool of a session (median) | 46 ms | 55 ms |
| Pages read for the nearest 450 | 11,265 | 11,528 |
| Ten word tags over all buildings | 610 ms | 1,168 ms |
| Material counts over all buildings | 64 ms | 133 ms |
| Id lists and 400 tag arrays in one backend worker | 23 MB | 41 MB |

- **Disk:** 0.5 GB more, and as much write-ahead log for a while (0.9 GB in the trial). 20 GB is enough.
- **Database memory (2 GB):** HNSW index and table heap, which a search needs, grow from 151 to 263 MB. That fits in its cache.
- **Backend memory (2 GB):** at most 18 MB more per worker, 54 MB for the three.
- Searches stay as fast; whatever reads every building takes twice as long. The app does that in the background or once a day.
- Time of the live load: not measured. The server has 2 small cores and the rows go over the network; expect 10 to 20 minutes.

### Where the new buildings show up in the app

- **Home feed: almost never.** `discovery_feed.py` and `discovery_pool.py` take `TABLESAMPLE SYSTEM (2) ... LIMIT 120` (or 400). The
  sample comes in the order of the table and the limit cuts off its end, where new rows are. In the trial 0.3 % and 0.7 % of the
  drawn buildings were new, at a share of 45 %. The present rows at the end have the same problem. Fixed in `backend/` with #687.
- **Start by tags:** on equal score, buildings from more sources and a better tier come first; the new ones have one source and
  tier T3, so they come last.
- **Nearest neighbours, the random part of a session, offices:** they take part like any other.

## `material_visual`

85 % of the material words of the 3,494 are also in the building's own source text; 66 % of the buildings have all of theirs there,
13 % none. "Glass" is the most common one that is not (789 buildings). The values are loaded as they are. The app reads them live
from the buildings (start tags, counts of the cards) and does not read the three tag tables, so leaving them out of those tables
would change nothing. Proposal: drop a word that the building's own text does not have. That is the user's decision.
The picture classes say nothing about materials, so they cannot check it.

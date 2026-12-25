# Search and swipe speed: where our own code spends time (2026-12-26)

Question: outside AI calls, is there time to save in our own code, and would Rust help?

## Setup

- Copy of the two real building tables (39,478 rows, 36,864 publishable) in Docker:
  PostgreSQL 17 + pgvector 0.8.0; app in Linux on 2 cores / 2 GB of an x86 PC.
- AI replaced by a stand-in; made-up users; in-memory cache instead of Redis.
- 11 search phrases, 13 swipes per session. Times are server-side medians in ms.
- "After" includes the start-up warming (`prewarm.py` step `tag_sets`).

## Result

| Step | Before | After | Where the time went |
|---|---|---|---|
| Recognise (AI excluded) | 92 | 3 | DB: tag match over all buildings |
| First 3 cards | 94 | 3 | same query again |
| Create session | 102 | 12 | same query again |
| Swipe | 12 | 10 | DB 3, cache and session work 7 |
| Swipe that refills the pool | 113 | 20 | tag match again |
| Result | 16 | 15 | DB 8, JSON 8 (255 KB before gzip) |
| Discovery, first entry / warm | 49 / 4 | 36 / 2 | DB and embedding work (unchanged code; run-to-run noise) |
| Promote, not prefetched / prefetched | 108 / 8 | 84 / 10 | DB and vector work; 4 samples, so noise. Adds 3 short statements (retry check, row lock) |
| Cards without tags, 30 / 100 excluded | 1258 / 5088 | 38 / 42 | pure Python distance loop |

The regular expression on `visual_description` dominated the tag query: 14 ms with
no element tag, 80 ms with one, 256 ms with four.

Real AI recognition, 8 calls: 193-413 ms. Reusing the connection saved about 20 ms;
not changed.

## Rust

The only pure-Python hot spot above 100 ms was `engine.get_diverse_random`
(100 candidates, 384 dimensions, identical selections):

| Buildings picked | Python | numpy | Rust |
|---|---|---|---|
| 3 | 8.7 ms | 0.67 ms | 0.21 ms |
| 33 | 1229 ms | 0.94 ms | 0.51 ms |
| 103 | 5028 ms | 1.43 ms | 0.79 ms |

numpy, already a dependency, removes 99.9 %. Rust would save under 1 ms more.

## What changed

- `taste_start/matching.py`: tag matches are kept per worker (106 vocabulary tag sets,
  4 MB of arrays, about 18 MB of process memory) and ranked with numpy. Warming takes
  about 2.7 s in the background at start; the refresh every 30 minutes about 2.2 s.
  A new or edited building reaches matching after the first search that follows the
  30 minutes; that search still uses the old sets, and workers can differ until then.
  An unpublished building is left out at once: the picked ids are re-checked by primary
  key on every call (0.13 ms for 3 cards, 0.43 ms for a pool of 150). Fetching the card
  is not a sufficient gate, because cached cards are returned without a check.
- `engine.get_diverse_random`: numpy loop.
- Same output: 309 tag sets on the real rows (top 3, pool of 150, next page, scores of
  given ids, with 0/3/100 excluded) and diverse sampling at 3/10/33/103 were identical.

## Not measured

The production machine (ARM), real Redis round trips, image loading and the browser.
No index is needed in the building tables for these steps after the change.

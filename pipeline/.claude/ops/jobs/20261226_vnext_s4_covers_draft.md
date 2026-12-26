# vNext S4 cover selection: draft builder and checker (2026-12-26)

Scope: `tools/vnext_s4_covers.py`, `tools/vnext_s4_covers_validate.py`, `tests/test_vnext_s4_covers.py`.
Input: finished S3 results (read only). No model call, no network, no database. Output: a local draft outside `data/`.

| Run | Result |
|---|---|
| Full build | 39,248 buildings x 6 slots, 19 s with 4 workers |
| Independent checker | 39,248 / 39,248 buildings pass, 17 s |
| Tests | 11 passed |

| Slot | Filled | Empty | First two within 0.05 |
|---|---|---|---|
| default | 38,522 | 726 | - (codex choice copied) |
| exterior | 26,228 | 13,020 | 639 |
| interior | 31,799 | 7,449 | 15,042 |
| drawing | 20,393 | 18,855 | 14,484 |
| aerial | 4,343 | 34,905 | 492 |
| detail | 32,272 | 6,976 | 16,629 |

1,948 defaults carry `tier_downgrade`: a label says a better tier exists than the one codex chose.

Against the N100 gold labels (1,656 images; mostly unjudged codex labels, so agreement and not proven accuracy):
default acceptable 66 / 66 where the gold has an answer (34 buildings have none under the older v1.0 rule);
right slot kind or rightly empty: exterior 92, interior 95, drawing 99, aerial 95, detail 88 of 100.
This checks the kind of picture, not whether it is the best one of its kind.

Not decided here, waiting for the user:
- registry id next to `canonical_bld_id`, and whether default tiers 4-6 (2,393 buildings) are served;
- which close slots go to a codex comparison. At about 7,400 tokens per building-level comparison, exterior + aerial
  (1,131 slots) is about 8.4M tokens; all 47,286 close slots would be about 350M.
Score weights and the 0.05 margin are first values, not calibrated.

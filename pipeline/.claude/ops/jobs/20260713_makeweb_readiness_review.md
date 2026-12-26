# 2026-07-13 — make_web readiness review (tracks A / V / C)

**Scope.** User asked: "is the DB actually usable by make_web — verify the
content, no user-visible '잉? this building is labeled THAT?' moments."
Selected tracks: A (contract replay), V (card label veracity — the priority),
C (recommendation E2E sanity). All Neon access read-only via the `make_web`
SELECT-only role; judging via in-session Fable subagents ($0 API).

**Inputs.** Live Neon `archi_data` (c27_cover2026q3, 39,478 / 36,673
publishable); `.env.make-web`; contract docs (MAKEDB_ALGO_SUPPORT_RESPONSE,
ARCHITECT_RECOMMENDATION, DATA_QUALITY_BENCHMARK).

**What ran.**
- A: `tools/canonical_v2_qc_benchmark.py` re-run + custom replay of every
  contract SQL shape as `make_web` role (21 checks) + write-denial probe.
- V: N=150 stratified (100 random + 50 top-n_sources) card audit — one vision
  subagent per card judging all 11 visible axes against the cover image +
  world knowledge. Smoke N=10 first.
- C: 6 taste personas → liked buildings → contract user-vector + cosine SQL →
  blind judge per persona + cold-start top-20 knowledge audit.
- Session limit hit mid-run (31 popular judges); resumed via workflow
  resumeFromRunId — cache replay + 31 live, 150/150 complete.

**Result.**
- A: 21/21 OK, benchmark 10 PASS / 0 FAIL (live re-confirm), display_ko
  doc_freq-weighted 100% on controlled axes / 82.2% material_visual.
- V: **22/150 user-WTF** (random 16/100, popular 6/50). 4 clusters:
  R4 label-vs-image contradictions (roof_type worst: 5 clearly wrong),
  material_visual feature-leak noise (post-F3 residue), color_tone vs display
  cover, non-building junk rows + wrong-subject covers (~2% junk). Identity
  axes clean: era 0 issues in 150, program/style/typology 0 clearly_wrong,
  zero fabricated buildings.
- C: 0/60 absurd recos; 4 good / 2 acceptable personas; ranking order weak for
  style-driven tastes (program dominates embedding); heavy Italy concentration;
  cold-start top-20 has 5 metadata problems (Foster+Partners country, AMO,
  SHERMAN/AVR anomalies, "La Corbusier" misspelling — verified in DB;
  primary_city street-name leak: "Zelena Street", "10 Lai Ying Street").

**Verdict:** structurally launch-ready; content error tail ~15% of cards, all
in 4 fixable producer-side clusters. Full report:
`data/reports/makeweb_readiness_review_2026-07.md`; evidence JSONs in
`data/reports/makeweb_readiness_2026-07/`.

**Cost.** $0 API (in-session subagents, ~4.9M subagent tokens); Neon reads only.

**Pending (user decisions).** Priority order proposed in the report:
(1) R4 cover-contradiction NULL-out pass, (2) material_visual noise pass 2,
(3) junk-row sweep (previously deferred, now evidenced), (4) fold cover
subject-mismatch into full-census re-pick, (5) architects display metadata
(HQ override / city cleanup / La Corbusier / cold-start curation),
(6) color_tone from display cover.

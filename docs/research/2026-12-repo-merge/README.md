# Rehearsal: merging Make DB into archi-tinder

**Date** 2026-12-24 · **Branch** `feature/claude-merge-make-db` (local only, off `origin/develop` 8b30112)
**Imported** `reference-crawling` `main` @ 8fd0f51 (292 commits, 781 files, 5 MB packed)

Verdict: the merge works technically. It is byte-exact, neither side's test results change, and no real secret
was found. Two things block the real merge until they are decided: **how history is kept** (§2) and
**GitHub's merge settings** (§3).

**Update 2026-12-25:** method B (§2) was carried out on a second local branch together with two other branches, and
tested including a container run: [joined-rehearsal.md](joined-rehearsal.md). Old-to-new commit ids are in
[commit-map.txt](commit-map.txt). This file describes the first branch; later results are marked "Update".
The advice on raw data (§7) and on the way back (§8) was corrected the same day.

## 1. Layout

| Folder | Holds | Change |
|---|---|---|
| `backend/` | the one backend (Django) | none |
| `frontend/` | the one frontend (React) | none |
| `pipeline/` | all of Make DB: crawl, enrich, canonical, load | new; same tree as `reference-crawling` |
| `web-testing/`, `tools/`, `hooks/`, `project/` | shared tooling | none |
| `docs/` | shared docs | none now; see "Later" |

Inside `pipeline/` nothing was moved: `core/`, `crawl/<source>/`, `enrich/`, `canonical/`, `tools/`, `tests/`,
`docs/`, `archive/`, `data/` (two tracked files, the rest ignored), `.claude/ops/jobs/` (run history).

Why nothing moved: validators pin files by path, size and SHA-256 (including job cards under
`.claude/ops/jobs/`), and `.gitattributes` lists byte-frozen files by path. Every path is relative to the Make DB
root, so moving the whole tree is safe and moving things inside it is not. Internal moves would also make the
OFFICE-PC commits harder to bring in.

Later, each as its own change:

| Change | Why |
|---|---|
| `structure.json` with parts `backend`, `frontend`, `pipeline` | code-manager rule. The language record for `pipeline` is open decision 8 |
| Merge the rules of `pipeline/AGENTS.md` and `pipeline/CLAUDE.md` into one file under the root rulebook | they say "single `main`, no feature branches", which contradicts root HARD RULES. They are also two diverging copies |
| Replace the hand-written schema in `docs/database-schema.md` with a pointer to `pipeline/docs/schema/` | one fact, one place |
| Reword "sibling repo" in `AGENTS.md`, `README.md`, `docs/database-schema.md` | no longer true |
| CODEOWNERS entry and a CI job for `pipeline/` | neither exists for it today |

### Archive list

There are no notebooks and no old data dumps in the tracked tree.

| What | Where it goes |
|---|---|
| `archive/cross_source_semantic_v1x/` and its conftest (85 files) | already archive; stays at `pipeline/archive/` |
| `docs/archive/` (25 files) | already archive; stays |
| Finished one-off scripts (candidates, below) | `pipeline/archive/one-off/`, after the owner confirms each |
| Dead subcommands of `run.py`: `label-golden`, `eval`, `reprocess` (their `enrich` modules are gone) and its `upload.py` instructions (file is gone) | remove from `run.py`; git keeps them |

Candidates were chosen by reference search: no other live code, test, or live doc names the file. 95 scripts meet
that test, but it is **not proof that they are dead**, since command-line entry points are run by hand. The
`run_vnext_*` and `validate_vnext_*` runners meet it too and are excluded because that work is active.

- Applied corrections: `tools/apply_{buildings_unified,program_corrections_neon,round2_results,tiebreak_buildings_results,typology_corrections_neon}.py`, `tools/backfill_*.py`, `tools/dump_overrides_from_neon.py`, `tools/fix_typology_oov.py`, `tools/refresh_architect_programs.py`
- Kept out of this list on purpose: `tools/dump_changed_sidecar.py` and `tools/apply_remediation_neon.py`; they belong to
  the tracked 6 MB remediation file, which is kept so that corrections survive a reload
- Finished experiments: `tools/accuracy_{compare,fetch_multi,metrics}.py`, `tools/neighbor_eval_{textjudge,visual}.py`, `tools/recaption_experiment.py`, `tools/typology_{ab_build,rederive_queue}.py`, `tools/{program_diag,program_verify,typ_err_verify,typ_recheck}_wf.js`, `tools/vnext_merge_audit_pairs_prev_live_only.js`
- Old Divisare sweeps: `tools/divisare_{gap_check,smartsweep,topup}.py`, `tools/refetch_divisare_missing_architects.py`
- Old matching: `canonical/match_buildings.py`, `tools/{split_code_diffs,split_false_merges,rule_resolve_buildings,match_architects_regression}.py`

## 2. Merge method and history

Used on this branch:

```bash
git fetch --no-tags <bare clone of reference-crawling> main
git subtree add --prefix=pipeline FETCH_HEAD      # no --squash
```

Check: `git rev-parse HEAD:pipeline` equals the source's `main^{tree}`, and nothing outside `pipeline/` changed.
293 commits were added: 292 imported and 1 merge.

**Plain subtree does not give a working `git log -- pipeline`.** The old commits still carry the old paths. A second
method was tested in a throwaway clone: rewrite the paths first, then merge.

```bash
git filter-repo --to-subdirectory-filter pipeline      # in a fresh clone of reference-crawling
git merge --allow-unrelated-histories --no-ff <rewritten main>
```

| | A. subtree (this branch) | B. rewrite paths, then merge |
|---|---|---|
| Resulting files | exact | exact (same tree) |
| `git log -- pipeline` | **1 commit** | **292 commits** |
| `git log --follow -- pipeline/run.py` | **0** | 15 (same as the source repo) |
| `git blame` | works | works |
| Old log on A | only as `git log HEAD^2 -- run.py` (old path) | not needed |
| Commit ids | unchanged | all change; 27 old ids are mentioned 32 times in tracked files. filter-repo writes an old-to-new map |

Recommendation: **B** for the real merge. The original repo stays, archived, so old ids still resolve.

## 3. GitHub settings that would destroy the history

Read on 2026-12-24, nothing changed:

- `archi-tinder` allows **squash merges only** (merge commits and rebase are off).
- The `main` ruleset requires linear history and squash.
- After a deploy, `develop` is force-reset to `main` (`docs/runbooks/deploy.md` §4).

A squash at either hop turns the import into one commit, and the post-deploy reset removes it from `develop` too.
With either method, a real merge commit is needed once into `develop` and once into `main`. That means allowing merge
commits and lifting the two `main` rules for that window, then putting them back. Later squash deploys are harmless.
Otherwise, accept one squashed commit and keep `reference-crawling` as the read-only history.

## 4. Tests

| Suite | Result | Notes |
|---|---|---|
| Frontend | lint 0 errors (4 warnings), typecheck ok, **331/331 pass**, build ok | the four CI steps |
| Backend | **2763 pass, 0 fail, 12 skipped** in 1 of 16 full runs; 1 or 2 intermittent failures in the other 15 (below) | on a throwaway local Postgres 16 + pgvector, CI's env values. Migration and hyperparameter checks ok |
| Make DB, original location | 1326 pass, **14 fail**, 25 skipped | fresh clone of `reference-crawling` |
| Make DB, `pipeline/` | 1326 pass, **14 fail**, 25 skipped | identical list: the move breaks nothing |

`make test-local` was not used: it creates a database on Neon with the owner password. With no database at all the backend
gives 1100 pass, 12 skipped, 1663 errors, every error a failed connection. Those tests need any Postgres with pgvector, not Neon.

**Backend, intermittent.** Of 16 full runs (8 at a time), 1 was fully green; the others failed one or both of
`test_notifications.py::...::test_list_ordered_newest_first` and
`test_discovery.py::test_promote_without_draft_id_uses_most_recent`. Both order two rows by a timestamp taken
moments apart, and the clock on this Windows PC is coarse enough to give both the same value. One of the two also failed
once in six runs of just that pair. Backend code is identical to `develop`, so this is not caused by the merge.
Update: cause proven and fixed in the test data ([details](joined-rehearsal.md#the-two-intermittent-backend-tests)).

**Make DB's 14 failures.** None needs a live database or a secret.

| Cause | Tests |
|---|---|
| Local data file missing (12). The files are git-ignored and live on the office PC | `test_vnext_identity_instrument_v21_probe.py` (3): `data/enrichment/vnext_identity_n100_v1.db` |
| | `test_vnext_identity_instrument_v21_probe_repair_validator.py` (3): `data/enrichment/vnext_identity_instrument_probe_v1.db` |
| | `test_vnext_identity_instrument_v2_probe_validator.py` (2): `data/reports/vnext_identity_instrument_probe_v1_report.json` |
| | `test_vnext_identity_instrument_v21_probe_validator.py` (1), `test_vnext_identity_wp24.py` (1): N100 database |
| | `test_vnext_identity_wp22.py` (1): `data/enrichment/vnext_identity_candidates_v2.db` |
| | `test_vnext_identity_instrument_v21_probe_repair.py::test_initialize_is_recoverable_after_criteria_freeze` (1): projection source DB; also hit by the next row |
| Line endings (2) | same file: `test_frozen_contract_and_conservative_gate_math`, `test_proof_records_hash_the_persisted_integer_flag` |

Line endings: `canonical/divisare_vision_benchmark.py` and `canonical/image_fingerprint.py` are pinned by a SHA of their
CRLF form, but git stores them as LF and `.gitattributes` does not list them. Storing both as CRLF with a `-text` entry
fixes both tests (tested: 12 failures left, all missing data). It is not applied here, to keep the import exact.
Update: applied on the joined branch as its own commit after the import. A checkout
with `core.autocrlf=true` is worse: 16 failures. 24 of the 25 skips also need local data; 1 needs symlink rights.

Make DB needs its own environment: Python 3.12, `pipeline/requirements.txt` plus `pytest`, `numpy`, `ijson` (`pytest` is in
no requirements file). About 1 GB, because of `torch`. Run it from inside `pipeline/`, never from the repo root, where
`tools` means another folder:

```bash
cd pipeline && <its venv>/python -m pytest tests -q      # 4.5 min with pytest-xdist -n 5
```

## 5. OFFICE-PC: the 9 local commits

Tested with two dummy commits, one of them editing a byte-frozen CRLF file. "Exact" means the result equals the office tree.

| Route | Result | Works when |
|---|---|---|
| `git subtree pull --prefix=pipeline <office repo> main` | exact | method A, imported with a real merge commit |
| Rerun the filter-repo command on a **fresh clone** of the office repo (it rewrites the repo it runs in), fetch that, `git merge` | exact; the first 292 commits got the same new ids, so only new commits arrive. Shown on one PC with git-filter-repo 2.47.0: use that version on both | method B, real merge commit |
| `git format-patch --binary origin/main..main`, then `git am -3 --keep-cr --directory=pipeline *.patch` | exact, also on top of a squashed import | always |
| `git subtree pull` after a squash merge | refused: unrelated histories | never |

Simplest: the office PC pushes its 9 commits to `reference-crawling` **before** the real merge, and they come in with the
rest. If that is not possible, use the patch route. Do no moves inside `pipeline/` until they are in. The 9 commits were not
available here, so they still need the scan in §6 before they enter a public repo.

## 6. Scan of everything that comes in, all history

gitleaks 8.30.1 on all of `main`'s history (`gitleaks git <repo> --log-opts=main --redact=100`) and on the current tree:
**0 findings**. `history_scan.py`, in this folder, then checked all 1,415 file versions; it prints no values. Commit messages
and a size and file-name listing were checked too. No path that Make DB's `.gitignore` excludes was ever committed.
Values are not recorded here.
**Both repos are already public**, so anything below is already exposed; the merge copies it into a second repo.

| Kind | Place (first commit, path) | Judgement |
|---|---|---|
| API key, token, password, private key | none | the 4 pattern hits are made-up test values: 9480f01 `tests/test_vnext_preview_seed.py`; 5216286 `tests/test_cross_source_image_evidence_sidecar.py`; 0c870e3 `tests/test_cross_source_image_selection_sidecar.py`; 73f7c0b `tests/test_cross_source_semantic_vision_sidecar.py` |
| Real `.env`, cookie or session file ever committed | none | only the two `.example` templates |
| Amounts in US dollars: what AI calls cost, were estimated to cost, or may cost at most | [listed below](#cost-figures-and-database-ids-in-the-current-files) | **user decision** (§9, 9) |
| Database branch id and project id | the same list | same decision |
| Database endpoint ids (no password) | 721b489 `docs/MAKEWEB_DB_SWAP_HANDOFF.md` (history only); 9a7f266 `.claude/ops/jobs/20260524_neon_db_rename_and_makeweb_handoff.md`; 9480f01 `docs/HANDOFF_ARCHIBE_DB.md`, `docs/schema/CHANGELOG.md`, `tools/vnext_preview_seed.py`, `tests/test_vnext_preview_seed.py`, `.claude/ops/jobs/20261016_archibe_handoff_ksangjo.md`; c52ddd8 `.claude/ops/jobs/20261023_vnext_s6_lite_building_images.md` | not a secret alone, but names the servers and roles. Two commit messages hold one too (9a7f266, 721b489). archi-tinder already has such ids in 3 docs |
| Phone numbers, private people's email addresses in files | none | phone hits are digits inside hashes; emails are bot, example, or websites' public contacts |
| Author's personal name, and an address that names a personal computer | metadata of 118 commits | the same address is already on 202 archi-tinder commits |
| PC user names in home paths | 21 paths, e.g. 79c2f88 `core/config.py`, 1641b28 `docs/DATA_LAYOUT.md`, 3dd4a8d `canonical/divisare_area_decisions_v1.json` | low |
| Collaborator's handle | 7 files, e.g. 9480f01 `docs/HANDOFF_ARCHIBE_DB.md` | low |
| Copied article text (short excerpts, up to 280 characters each, about 96,000 in total) | 3dd4a8d `canonical/divisare_d2_decisions_v1.json` | **the one copyright item to decide on**; the file is SHA-pinned |
| Names, links and image links for 100 building pairs | f99cdcb `tools/vnext_merge_audit_pairs.js`, `..._prev_live_only.js` | links only |
| Notes stating that source sites forbid scraping or AI training | b6c5073 `.claude/research/_crawl-targets.md`, `archello-schema.md` | not a leak; sensitive to publish beside the crawler |
| Large data file (6 MB; 3 versions) | `data/canonical/remediation_typmat_changed_rem2026q2.jsonl` | 24,827 rows of own tags; no source text |
| Image files, full scraped pages, database dumps | none | only a 2 KB HTML test sample |

### Cost figures and database ids in the current files

Lines in `pipeline/` as imported; no values here. `J` = `.claude/ops/jobs/`. A cost line is one with a dollar amount above zero.

| Kind | Place | Lines |
|---|---|---|
| Cost, job cards (34 lines) | J`20260625_embedding_space_quality_eval.md` | 55–58, 62, 82, 119, 161, 179, 185, 186, 218, 223, 247, 256 |
| | J`20260804_divisare_vision_resolution_benchmark.md` | 164, 165, 168, 176, 238 |
| | J`20260615_audit_remediation_F1_F3.md` | 8, 45, 49 |
| | J`20260619_accuracy_eval_loop.md` | 33, 68, 69 |
| | J`20260621_program_contradiction_diagnosis.md` | 10, 88, 89 |
| | J`20260614_r4_discriminative_axes.md` | 32, 68 |
| | J`20260612_makeweb_algo_support_tables.md`, J`20260614_full_census_audit.md`, J`20260705_cover_repick_rereview.md` | 77; 42; 47 |
| Cost, other documents (4 lines) | `docs/archive/DIVISARE_VISION_BENCHMARK.md` | 216, 223 |
| | `AGENTS.md`, `CLAUDE.md` (a spending limit) | 50; 110 |
| Cost estimates in code comments and texts | `canonical/build.py`, `canonical/consolidate.py`, `canonical/match_tiebreaker.py` | 552; 18; 42 |
| Database endpoint ids | J`20260524_neon_db_rename_and_makeweb_handoff.md`, J`20261016_archibe_handoff_ksangjo.md`, J`20261023_vnext_s6_lite_building_images.md` | 6; 9; 226 |
| | `docs/HANDOFF_ARCHIBE_DB.md`, `docs/schema/CHANGELOG.md` | 25, 32, 59, 60; 3 |
| | `tools/vnext_preview_seed.py`, `tests/test_vnext_preview_seed.py` | 17, 49; 77–79, 89, 90 |
| Database branch id | J`20261016_archibe_handoff_ksangjo.md` | 9 |
| Database project id | J`20260524_neon_db_rename_and_makeweb_handoff.md`, J`20261016_archibe_handoff_ksangjo.md` | 13; 8 |

All of it is already public in `reference-crawling`. No file here is pinned by a SHA-256 stored in the repository. Older versions of
the files were not listed line by line.

**Commit messages hold some as well** (ids in `reference-crawling`):

| Kind | Commits |
|---|---|
| What a run cost | 8a7992e, 3fc6952 |
| What a run was estimated to cost | f5741d6, fd24d64, 7241b3c, 01fb6b2 |
| Price of one AI call; a spending limit | c89fd71; 79c2f88 |
| Database endpoint id | 9a7f266, 721b489 |

## 7. Risks

| Risk | What to do |
|---|---|
| History lost by squash (§3) | decide before the real merge |
| `backend/.env` and `pipeline/.env` use the same `DB_*` names; the pipeline's is the **production writer** | keep two files, never one shared `.env`; rename the pipeline's to `PIPELINE_DB_*` later |
| Raw data can be **deleted by `git clean`** if it is moved into `pipeline/data/` | leave it where it is: [raw data stays outside the checkout](#raw-data-stays-outside-the-checkout) |
| Collaborators and the deploy services now see pipeline commits | a push touching only `pipeline/` may redeploy Railway or Vercel. Their path filters were not checked |
| CI never runs the pipeline tests | add a separate job, and make the 12 data-dependent tests skip when the file is absent |
| The pipeline's git-aware tools read the whole repo (`build_dashboard.py`, `build_vnext_workspace_freeze.py`, `validate_vnext_workspace_freeze.py`, `manual_review_workflow.py`, `build_current_image_handoff_manifest.py`) | branch, commit and status then describe archi-tinder, and stored freeze records no longer match |

### Raw data stays outside the checkout

Make DB's raw data is the git-ignored folder `data/` in the office PC's `reference-crawling` folder. Part of it cannot be crawled
again. An earlier version of this plan moved it into `pipeline/data/`. That is unsafe: only `pipeline/.gitignore` hides it there, and
that file is missing on every branch without the import, and everywhere after a revert.

Seen in a throwaway repository, on a branch without the import (git 2.49, Windows 11):

| Where the data is | `git clean -fd` | `git clean -fdx` |
|---|---|---|
| a normal folder in `pipeline/data/` | **deleted** | **deleted** |
| the same, with `/pipeline/data/*` in `.git/info/exclude` | kept | **deleted** |
| outside the checkout, linked into `pipeline/data/` with a directory junction | kept | kept; also after `git rm -r` and `rm -rf pipeline` |

```bash
T=$(mktemp -d); mkdir $T/repo $T/outside; cd $T/repo; git init -q      # a checkout without the import; Git Bash
git -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m base
raw(){ mkdir -p pipeline/data/enrichment; echo x > pipeline/data/enrichment/raw.db; }
left(){ [ -f ${1:-pipeline/data/enrichment/raw.db} ] && echo kept || echo DELETED; }
raw; git clean -fdq; left;  raw; git clean -fdxq; left                                   # row 1
echo '/pipeline/data/*' > .git/info/exclude; raw; git clean -fdq; left; git clean -fdxq; left       # row 2
: > .git/info/exclude; echo x > ../outside/raw.db
link(){ mkdir -p pipeline/data; cmd //c "mklink /J pipeline\\data\\enrichment ..\\outside" >/dev/null; left; }
link; git clean -fdq; left ../outside/raw.db; link; git clean -fdxq; left ../outside/raw.db; link; rm -rf pipeline; left ../outside/raw.db     # row 3
cd / && rm -rf $T
```

1. **The merge moves no data.** It stays in `reference-crawling/data`, and jobs that need it keep running from that folder. Do not run
   `git clean -x` there: it would delete the data today as well.
2. **Second copy first.** Copy everything to S3 ([AWS plan, step 4](../2026-12-aws-move/all-on-aws.md#6-order-of-steps)) or an external
   disk, with a list of files, sizes and SHA-256 sums, and compare the copy with that list. Until this is done nothing may be moved or
   deleted. The office PC may hold the only copy: `pipeline/docs/DATA_LAYOUT.md` says the archive folder was deleted on 2026-10-19.
3. **Moving the jobs to `pipeline/` is a later step of its own.** Put the data in a folder outside every git checkout. Link each
   subfolder (`enrichment`, `curated`, `reports`, ...) into `pipeline/data/` with `mklink /J`. `data/canonical/` also holds tracked files, so it stays
   a normal folder and gets a copy. Add `/pipeline/data/*` to `.git/info/exclude` as well.
4. Delete the old folder only after one full pipeline run has worked this way, and only with the user's approval.

**The links are not tested with Make DB's code.** Make DB has no setting for its data folder: `core/config.py` line 28 fixes it as
`data` beside the code, and 191 files name `data/` themselves. A link opens normally, but its real path lies outside the project. At least one
checker (`canonical/vnext_identity_band_precision.py`, line 530) would then record a full path instead of a relative one. A real setting would
be cleaner; that is a change for Make DB's owner.

**How big is it?** Three figures, which do not measure the same thing:

| Figure | What it is |
|---|---|
| 53.02 GB | `data/` alone, measured on 2026-10-16 after a clean-up (61.97 GB before): `pipeline/docs/DATA_LAYOUT.md` §1 |
| 84.5 GB | the user's figure for raw data on the office PC. **Unresolved:** what it includes and when it was measured is not recorded |
| 25.8 GB, 67,036 files | the copy on this PC |

Measure the folder on the office PC before step 2.

## 8. Way back

- **This rehearsal:** delete the local branch. Nothing was pushed.
- **After the real merge:** make Make DB **its own merge**, the last of [five pull requests](joined-rehearsal.md#8-for-the-real-merge). These
  documents go in with an earlier one; inside Make DB's, the revert would remove this page and the commit map too. Then `git revert -m 1 <Make DB's merge commit>` removes `pipeline/` and nothing else. Tried in a throwaway clone: the files were
  exactly those from before the merge. The app does not import from `pipeline/`. To import again later, revert that revert.
- **Do not merge the joined branch as one pull request.** The same command would then also remove everything else on it. If it
  happened anyway, undo Make DB alone with `git rm -r pipeline` in a new commit
  ([tried](joined-rehearsal.md#8-for-the-real-merge)).
- **Both ways also remove `pipeline/.gitignore`.** Raw data inside `pipeline/data/` would then be open to `git clean`. Check that none is there first.
- `reference-crawling` is untouched. Work can continue there at once **as long as the raw data is still there**. If it was moved, copy it
  back and compare the checksums first.
- Archive `reference-crawling` on GitHub only after the 9 commits are in and one pipeline run has worked from `pipeline/`.

## 9. Open decisions

| # | Question | Recommendation |
|---|---|---|
| 1 | Keep commit ids (A) or a working folder history (B)? | B |
| 2 | Allow two real merge commits, or accept a squash? | allow them once, then restore the settings |
| 3 | When do the 9 office commits come in? | pushed to `reference-crawling` before the merge, after a scan |
| 4 | Fix the two line-ending files? | done on the joined branch. If the merge is repeated from scratch, do it again after the import or in `reference-crawling` |
| 5 | The copied excerpts in `divisare_d2_decisions_v1.json`? | decide before the merge. Taking them out changes a pinned file, and they stay public in the old repo unless that is made private |
| 6 | Archive the one-off scripts, and under the name `archive`? | yes, after the merge. The code-manager checker rejects that folder name, so it needs an `allow` entry |
| 7 | Which working rules hold in `pipeline/`? | the root `AGENTS.md`; keep only pipeline-specific rules there |
| 8 | Which language record does `pipeline/` get? The code-manager rules allow Python only where a library requires it, and call a pipeline that keeps running core logic (Rust) | keep it in Python, recorded as the user's exception in a decision record: it is about 780 files of working, tested code, and `sentence-transformers` needs Python |
| 9 | Cost figures and database ids in Make DB's files ([list](#cost-figures-and-database-ids-in-the-current-files))? | leave them. None is a password, all are public in `reference-crawling`, and archi-tinder has such ids too, so taking them out of the copy hides nothing. **If `reference-crawling` is to become private, decide before the merge:** the import rewrites every commit anyway, and `git filter-repo` can blank them in the same run: `--replace-text <file>` for file contents, `--replace-message <file>` for commit messages. Tried on a copy: `--replace-text` alone left all 10 messages as they were; `--replace-message` cleared them and changed no file. List the exact strings: a pattern for "dollar sign and digit" changed 82 files, among them `$1` and `$2` in shell scripts, which would break them. The [commit map](commit-map.txt) must then come from that run. Later it would mean rewriting shared history |

#!/usr/bin/env python3
"""vNext WP3 covers v1.1: local tier ranking, free offline recall, scoring rule, pre-registration.

COVERS contract v1.1 (docs/vnext/CONTRACT_COVERS.md §1) default fallback ladder, applied to v1.4 labels:
  1 photograph + exterior + overall              (sub 0 non-aerial, sub 1 aerial)
  2 photograph + exterior + site_context / element_detail
  3 photograph + interior / threshold + overall
  4 rendering + overall                           (sub 0 exterior, sub 1 other)
  5 physical_model (v1.4 §5 sets framing not_applicable for models, so any in-scope model)
  6 drawing                                       (sub 0 perspective / axonometric, sub 1 other)
  None: out of scope (in_scope false) or outside every tier (e.g. photo interior detail, material_detail,
        mixed / other / unknown medium).

Subcommands (all $0, no network, no model calls, no Neon/R2; frozen inputs are only read):
  rank    -> data/smoke_vnext/wp3_cover_v11_v1/local_tier_rank.jsonl + recall.json
             local tier per image from the frozen probe labels (wp3_n100_v1/local_pred.jsonl), order
             (tier, sub, -tier score, idx), untiered images last by (-P_in_scope, idx); top-K = first K.
             Free recall for K in K_GRID against gold targets derived from wp3_n100_v1/gold_n100.json.
  prereg  -> candidates_arm_a.json / candidates_arm_b.json + preregistration.json + .sha256
Outputs are no-clobber: an existing file with different content is a hard error.

The pure functions `tier_v11`, `gold_building`, `score_pick`, `score_arm` are the registered scoring rule
(this file's SHA is in the pre-registration).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
N100 = ROOT / "data/smoke_vnext/wp3_n100_v1"
OUT = ROOT / "data/smoke_vnext/wp3_cover_v11_v1"
LOCAL_PRED = N100 / "local_pred.jsonl"
GOLD = N100 / "gold_n100.json"
CODEX_V02 = N100 / "codex/cover.jsonl"
MANIFEST = ROOT / "data/smoke_vnext/wp3_pool_v1/holdout_n100_manifest.json"
FETCH_LOG = N100 / "fetch_log.jsonl"
CONTRACT = ROOT / "docs/vnext/CONTRACT_COVERS.md"
ENGINE_TOOL = ROOT / "tools/vnext_s3_codex_engine.py"
VERSION = "vnext-wp3-cover-v11-v1"
K_GRID = [6, 8, 10, 12, 16]
K_PREREG = 12
TOK_OVERHEAD, TOK_PER_IMAGE = 4486.0, 258.5  # WP3 N100 fit (R^2 0.9794), cover prompt v0.2
TOKEN_CAP = 1_100_000
NO_TIER = 7  # comparison value for "outside every tier"


# ====================================================================== tier rule (registered)
def tier_v11(lab: dict | None):
    """(tier, sub) of one image under the COVERS v1.1 ladder, or None."""
    if not lab or not lab.get("in_scope"):
        return None
    med, sp, fr = lab.get("medium"), lab.get("spatial_context"), lab.get("framing_scale")
    if med == "photograph":
        if sp == "exterior" and fr == "overall":
            return (1, 1 if lab.get("camera_angle") in ("aerial_oblique", "aerial_top_down") else 0)
        if sp == "exterior" and fr in ("site_context", "element_detail"):
            return (2, 0)
        if sp in ("interior", "threshold") and fr == "overall":
            return (3, 0)
        return None
    if med == "rendering":
        return (4, 0 if sp == "exterior" else 1) if fr == "overall" else None
    if med == "physical_model":
        return (5, 0)
    if med == "drawing":
        return (6, 0 if lab.get("drawing_kind") in ("perspective", "axonometric") else 1)
    return None


def tier_num(t) -> int:
    return t[0] if t else NO_TIER


def tier_score(P: dict, t) -> float:
    """Local probability score within a tier (frozen probe heads); untiered -> P_in_scope."""
    g = lambda h, k, d=0.0: float((P.get(h) or {}).get(k, d))  # noqa: E731
    pin = g("scope", "true", 1.0)
    if t is None:
        return pin
    n = t[0]
    if n == 1:  # == frozen s5 cover score
        return pin * g("medium", "photograph") * g("spatial_context", "exterior") * g("framing_scale", "overall") \
            * g("project_state", "visibly_finished", 1.0)
    if n == 2:
        return pin * g("medium", "photograph") * g("spatial_context", "exterior") * (
            g("framing_scale", "site_context") + g("framing_scale", "element_detail"))
    if n == 3:
        return pin * g("medium", "photograph") * (g("spatial_context", "interior") + g("spatial_context", "threshold")) \
            * g("framing_scale", "overall")
    if n == 4:
        return pin * g("medium", "rendering") * g("framing_scale", "overall")
    if n == 5:
        return pin * g("medium", "physical_model")
    return pin * g("medium", "drawing")


def rank_building(recs: list[dict]) -> list[dict]:
    """recs: [{idx, labels, P}] -> ordered [{idx, tier, sub, score}]."""
    rows = []
    for r in recs:
        t = tier_v11(r["labels"])
        sc = tier_score(r.get("P") or {}, t)
        key = (t[0], t[1], -sc, r["idx"]) if t else (NO_TIER, 0, -sc, r["idx"])
        rows.append((key, {"idx": r["idx"], "tier": t[0] if t else None, "sub": t[1] if t else None,
                           "score": round(sc, 6)}))
    rows.sort(key=lambda x: x[0])
    return [x[1] for x in rows]


def top_k(ranked: list[dict], k: int) -> list[int]:
    return [x["idx"] for x in ranked[:k]]


# ====================================================================== gold rule (registered)
def gold_building(bld: str, gold_labels: list[dict], gold_cover: dict) -> dict:
    """gold_best_tier = min tier over gold-labelled in-scope images (primary values; None if no tier applies).
    group covered (non-empty gold acceptable set) -> target = that set; group ex_null -> target = images with
    gold tier == gold_best_tier (empty if None)."""
    tiers = {l["idx"]: tier_v11(l) for l in gold_labels}
    present = [t[0] for t in tiers.values() if t]
    best = min(present) if present else None
    acc = sorted(gold_cover.get("acceptable_default_idx") or [])
    if acc:
        group, target = "covered", acc
    else:
        group = "ex_null"
        target = sorted(i for i, t in tiers.items() if t and t[0] == best) if best is not None else []
    return {"canonical_bld_id": bld, "group": group, "gold_best_tier": best,
            "gold_tier": {i: (t[0] if t else None) for i, t in tiers.items()},
            "gold_sub": {i: (t[1] if t else None) for i, t in tiers.items()},
            "in_scope": {l["idx"]: bool(l["in_scope"]) for l in gold_labels},
            "target_idx": target, "gold_cover_source": gold_cover.get("source")}


def score_pick(pick, gb: dict, judge: dict | None = None) -> dict:
    """One pick (idx or None) of one building.
    judge (optional, judge phase): {"verdict": {idx: "accept"|"reject"}, "tier": {idx: corrected tier|None}}.
    critical: pick out of scope, or its (judge-corrected) gold tier > gold_best_tier (untiered = 7), except a
    covered-group pick inside the gold acceptable set (or judge-accepted) is never critical.
    correct: covered -> pick in gold acceptable set or judge-accepted (and not judge-rejected);
             ex_null -> pick gold tier == gold_best_tier and not judge-rejected; best None -> correct iff no pick.
    A NULL pick while a tier is available is a miss (not critical): it is a review_required, unpublished row."""
    judge = judge or {}
    verdict = {int(k): v for k, v in (judge.get("verdict") or {}).items()}
    jtier = {int(k): v for k, v in (judge.get("tier") or {}).items()}
    best = gb["gold_best_tier"]
    if pick is None:
        return {"pick": None, "correct": best is None, "critical": False, "pick_gold_tier": None,
                "miss": None if best is None else "null_when_tier_available"}
    t = jtier[pick] if pick in jtier else gb["gold_tier"].get(pick)
    oos = not gb["in_scope"].get(pick, False) and pick not in jtier
    v = verdict.get(pick)
    if gb["group"] == "covered":
        ok = (pick in gb["target_idx"] or v == "accept") and v != "reject"
        crit = (not ok) and (oos or best is None or (t if t is not None else NO_TIER) > best)
    else:
        tt = t if t is not None else NO_TIER
        crit = oos or best is None or tt > best
        ok = (not crit) and best is not None and tt == best and v != "reject"
    miss = None if ok else ("critical" if crit else ("judge_rejected" if v == "reject" else "not_acceptable"))
    return {"pick": pick, "correct": bool(ok), "critical": bool(crit), "pick_gold_tier": t, "miss": miss}


def score_arm(recs: dict, gold: dict, judges: dict | None = None) -> dict:
    """recs {bld: cover record (ranked_idx)}; a missing / failed record counts as a NULL pick.
    top-1 = ranked[0]; top-3 = any of ranked[:3] correct (or NULL correct when no tier applies)."""
    judges = judges or {}
    per, t1, t3, crit = {}, 0, 0, 0
    for bld, gb in gold.items():
        r = recs.get(bld) or {}
        ranked = (r.get("ranked_idx") or []) if r.get("status") == "ok" else []
        s1 = score_pick(ranked[0] if ranked else None, gb, judges.get(bld))
        s3 = [score_pick(p, gb, judges.get(bld)) for p in ranked[:3]] or [s1]
        top3 = any(x["correct"] for x in s3)
        t1 += s1["correct"]
        t3 += top3
        crit += s1["critical"]
        per[bld] = {"group": gb["group"], "top1": s1, "top3_correct": top3, "status": r.get("status", "missing"),
                    "default_tier": r.get("default_tier")}
    n = len(gold)
    return {"n": n, "top1": t1, "top3": t3, "critical": crit, "top1_rate": round(t1 / n, 4) if n else None,
            "top3_rate": round(t3 / n, 4) if n else None, "per_building": per}


# ====================================================================== io helpers
def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def rel(p: Path) -> str:
    p = Path(p).resolve()
    try:
        return str(p.relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(p).replace("\\", "/")


def rj(p: Path) -> list[dict]:
    with open(p, encoding="utf-8") as fh:
        return [json.loads(x) for x in fh if x.strip()]


def write_noclobber(p: Path, text: str):
    """Write text; an existing identical file is kept, a different one is a hard error."""
    data = text.encode("utf-8")
    if p.exists():
        if p.read_bytes() == data:
            return "unchanged"
        raise SystemExit(f"no-clobber: {rel(p)} exists with different content")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return "written"


def dumps(o) -> str:
    return json.dumps(o, indent=1, ensure_ascii=False) + "\n"


def load_all():
    preds = [r for r in rj(LOCAL_PRED) if r.get("status") == "ok"]
    g = json.loads(GOLD.read_text(encoding="utf-8"))
    gl = defaultdict(list)
    for l in g["labels"]:
        gl[l["canonical_bld_id"]].append(l)
    gc = {c["canonical_bld_id"]: c for c in g["covers"]}
    byb = defaultdict(list)
    for r in preds:
        byb[r["canonical_bld_id"]].append({"idx": r["idx"], "labels": r["labels"], "P": r.get("P") or {}})
    blds = sorted(gc)
    if set(blds) != set(byb) or set(blds) != set(gl):
        raise SystemExit("building sets differ between local_pred and gold")
    gold = {b: gold_building(b, gl[b], gc[b]) for b in blds}
    for b in blds:
        if sorted(x["idx"] for x in byb[b]) != sorted(l["idx"] for l in gl[b]):
            raise SystemExit(f"{b}: image sets differ between local_pred and gold")
    return blds, byb, gold


def compute_rank():
    blds, byb, gold = load_all()
    ranks = {b: rank_building(byb[b]) for b in blds}
    rows = []
    for b in blds:
        gb = gold[b]
        rows.append({"canonical_bld_id": b, "n_images": len(ranks[b]), "group": gb["group"],
                     "gold_best_tier": gb["gold_best_tier"], "local_best_tier": ranks[b][0]["tier"] if ranks[b] else None,
                     "target_idx": gb["target_idx"], "ranked": ranks[b]})
    recall = {}
    for k in K_GRID:
        res = {"all": [0, 0], "covered": [0, 0], "ex_null": [0, 0], "ex_null_best_none": 0, "sent_all": 0,
               "misses": []}
        for r in rows:
            g = r["group"]
            if r["n_images"] <= k:
                res["sent_all"] += 1
            if not r["target_idx"]:
                res["ex_null_best_none"] += 1
                continue
            hit = bool(set(top_k(r["ranked"], k)) & set(r["target_idx"]))
            res["all"][1] += 1
            res[g][1] += 1
            res["all"][0] += hit
            res[g][0] += hit
            if not hit:
                res["misses"].append(r["canonical_bld_id"])
        for g in ("all", "covered", "ex_null"):
            h, n = res[g]
            res[g] = {"hit": h, "n": n, "recall": round(h / n, 4) if n else None}
        recall[str(k)] = res
    # diagnostics
    diag = {"groups": dict(Counter(r["group"] for r in rows)),
            "gold_best_tier_by_group": {g: dict(Counter(str(r["gold_best_tier"]) for r in rows if r["group"] == g))
                                        for g in ("covered", "ex_null")},
            "local_best_tier_by_group": {g: dict(Counter(str(r["local_best_tier"]) for r in rows if r["group"] == g))
                                         for g in ("covered", "ex_null")},
            "covered_acceptable_gold_tier": dict(Counter(
                str(gold[r["canonical_bld_id"]]["gold_tier"].get(i)) for r in rows if r["group"] == "covered"
                for i in r["target_idx"])),
            "covered_best_tier_not_1": [r["canonical_bld_id"] for r in rows
                                        if r["group"] == "covered" and r["gold_best_tier"] != 1],
            "gallery_size": {"min": min(r["n_images"] for r in rows), "max": max(r["n_images"] for r in rows),
                             "mean": round(sum(r["n_images"] for r in rows) / len(rows), 2)}}
    return blds, rows, recall, diag, gold


def cmd_rank(_a) -> int:
    blds, rows, recall, diag, _ = compute_rank()
    lines = "".join(json.dumps({**r, "top_k_prereg": top_k(r["ranked"], K_PREREG)}, ensure_ascii=False) + "\n"
                    for r in rows)
    st1 = write_noclobber(OUT / "local_tier_rank.jsonl", lines)
    summ = {"version": VERSION, "tool": rel(Path(__file__)), "tool_sha256": sha(Path(__file__)),
            "inputs": {rel(p): sha(p) for p in (LOCAL_PRED, GOLD)},
            "rule": {"local_order": "(tier, sub, -tier_score, idx); untiered last by (-P_in_scope, idx)",
                     "recall_target": "covered (66): gold acceptable_default_idx; ex_null (34): images with gold "
                                      "tier == gold_best_tier; ex_null with no tier at all excluded (NULL correct)",
                     "hit": "target intersects top-K"},
            "recall": recall, "diagnostics": diag}
    st2 = write_noclobber(OUT / "recall.json", dumps(summ))
    print(json.dumps({"local_tier_rank.jsonl": st1, "recall.json": st2}))
    print("K  all            covered        ex_null        sent_all  misses")
    for k, r in recall.items():
        f = lambda x: f"{x['hit']}/{x['n']} ({x['recall']:.1%})"  # noqa: E731
        print(f"{k:>2} {f(r['all']):<14} {f(r['covered']):<14} {f(r['ex_null']):<14} {r['sent_all']:>8}  {r['misses']}")
    print(json.dumps(diag, indent=1))
    return 0


def tok_est(n: int) -> float:
    return TOK_OVERHEAD + TOK_PER_IMAGE * n


def cmd_prereg(_a) -> int:
    rank_p, recall_p = OUT / "local_tier_rank.jsonl", OUT / "recall.json"
    if not rank_p.exists() or not recall_p.exists():
        raise SystemExit("run `rank` first")
    blds, rows, recall, diag, gold = compute_rank()
    # local_tier_rank.jsonl must be what this tool computes now (fail-closed)
    want = "".join(json.dumps({**r, "top_k_prereg": top_k(r["ranked"], K_PREREG)}, ensure_ascii=False) + "\n"
                   for r in rows)
    if rank_p.read_text(encoding="utf-8") != want:
        raise SystemExit("local_tier_rank.jsonl drift vs recomputation")
    pre_p = OUT / "preregistration.json"
    if pre_p.exists():
        raise SystemExit("no-clobber: preregistration.json exists")
    if (OUT / "ledger.json").exists():
        raise SystemExit("ledger.json exists: a codex call may already have happened")
    arm_b = {r["canonical_bld_id"]: sorted(top_k(r["ranked"], K_PREREG)) for r in rows}
    ex_null = [r["canonical_bld_id"] for r in rows if r["group"] == "ex_null"]
    arm_a = {r["canonical_bld_id"]: sorted(x["idx"] for x in r["ranked"]) for r in rows if r["group"] == "ex_null"}
    write_noclobber(OUT / "candidates_arm_b.json", dumps({"version": VERSION, "arm": "B", "K": K_PREREG,
                                                          "candidates": arm_b}))
    write_noclobber(OUT / "candidates_arm_a.json", dumps({"version": VERSION, "arm": "A", "K": None,
                                                          "candidates": arm_a}))
    nimg = {r["canonical_bld_id"]: r["n_images"] for r in rows}
    reused = [b for b in ex_null if len(arm_b[b]) == nimg[b]]
    a_tok = sum(tok_est(nimg[b]) for b in ex_null)
    b_tok_all = sum(tok_est(len(arm_b[b])) for b in blds)
    b_tok = sum(tok_est(len(arm_b[b])) for b in blds if b not in reused)
    sys.path.insert(0, str(ROOT))
    from tools import vnext_s3_codex_engine as ce
    fz = ce.frozen_shas()
    contract_sha = sha(CONTRACT)
    inputs = [LOCAL_PRED, GOLD, CODEX_V02, MANIFEST, FETCH_LOG, N100 / "preregistration.json",
              N100 / "local_covers.jsonl", N100 / "judge_decisions.jsonl", N100 / "eval.json"]
    pre = {
        "version": VERSION,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": "registered before any codex call of this WP (ledger absent); no image viewed by Claude",
        "scope": "COVERS v1.1 default fallback ladder on the WP3 N100 holdout: codex cover prompt v0.3 on a local "
                 "top-K candidate subset (arm B, all 100) vs full gallery (arm A, 34 ex-NULL buildings)",
        "contract": {"path": rel(CONTRACT), "sha256": contract_sha, "version": "COVERS v1.1"},
        "tools": {rel(ENGINE_TOOL): sha(ENGINE_TOOL), rel(Path(__file__)): sha(Path(__file__))},
        "engine": {"name": ce.ENGINE, "engine_version": ce.ENGINE_VERSION, "cover_version": "0.3.0",
                   "model": ce.DEFAULT_MODEL, "reasoning_effort": ce.DEFAULT_EFFORT,
                   "transform": ce.TRANSFORM_COVER, "frozen_sha256": fz,
                   "prompt_cover_v03": ce.PROMPT_COVER_V03,
                   "harness": "read-only sandbox, --ephemeral, --ignore-user-config, agent tools disabled, empty cwd",
                   "order": "images shuffled by sha256('" + ce.COVER_SHUFFLE_SALT + "'+bld+'|'+idx) asc, opaque ids #1..n",
                   "retry": "one retry on invalid output, then explicit failed row (failed = NULL pick in scoring)",
                   "resume": "record key (bld, version, candidate set sha)"},
        "inputs_sha256": {rel(p): sha(p) for p in inputs},
        "outputs_pre_codex_sha256": {rel(p): sha(p) for p in (rank_p, recall_p, OUT / "candidates_arm_a.json",
                                                              OUT / "candidates_arm_b.json")},
        "tier_rule": {"function": "tools/vnext_wp3_cover_v11_local.py::tier_v11",
                      "ladder": {"1": "photograph exterior overall (sub 0 non-aerial, 1 aerial)",
                                 "2": "photograph exterior site_context|element_detail",
                                 "3": "photograph interior|threshold overall",
                                 "4": "rendering overall (sub 0 exterior)",
                                 "5": "physical_model (v1.4 §5: framing not_applicable for models -> any in-scope model)",
                                 "6": "drawing (sub 0 perspective|axonometric)",
                                 "none": "out of scope or outside every tier"}},
        "local_rank": {"labels": "frozen probe labels + probabilities, wp3_n100_v1/local_pred.jsonl (no recompute)",
                       "order": "(tier, sub, -tier_score, idx), untiered last by (-P_in_scope, idx)",
                       "tier_score": "tier 1 = frozen s5; 2 = Pin*Pphoto*Pext*(Psite+Pelem); 3 = Pin*Pphoto*(Pint+Pthr)*Poverall; "
                                     "4 = Pin*Prend*Poverall; 5 = Pin*Pmodel; 6 = Pin*Pdrawing",
                       "top_k": "first K", "K": K_PREREG},
        "free_recall": {k: {g: recall[k][g] for g in ("all", "covered", "ex_null")} | {
            "misses": recall[k]["misses"], "sent_all": recall[k]["sent_all"]} for k in recall},
        "gold": {
            "source": rel(GOLD),
            "image_tier": "tier_v11 of the gold primary label values",
            "gold_best_tier": "min tier over gold-labelled in-scope images of the building (None if no tier applies)",
            "groups": {"covered": "66 buildings with non-empty gold acceptable_default_idx",
                       "ex_null": "34 buildings with empty gold acceptable set (NULL covers in WP3 N100)"},
            "group_counts": diag["groups"],
            "gold_best_tier_by_group": diag["gold_best_tier_by_group"],
            "scoring_function": "tools/vnext_wp3_cover_v11_local.py::score_pick / score_arm",
            "critical": "pick out of scope, or pick gold tier (judge-corrected if judged) > gold_best_tier "
                        "(untiered = 7); a covered-group pick in the gold acceptable set (or judge-accepted) is never critical",
            "top1_correct": {"covered": "ranked[0] in gold acceptable set, or judge-accepted",
                             "ex_null": "ranked[0] gold tier == gold_best_tier and not judge-rejected; "
                                        "gold_best_tier None -> correct iff NULL"},
            "top3_correct": "any of ranked[:3] correct by the same rule",
            "null_pick": "NULL / failed while a tier is available = miss (not critical: review_required, unpublished)"},
        "arms": {
            "B": {"buildings": len(blds), "candidates": "local top-12 (galleries <= 12 send all)",
                  "file": "data/smoke_vnext/wp3_cover_v11_v1/candidates_arm_b.json",
                  "out_dir": "data/smoke_vnext/wp3_cover_v11_v1/codex_arm_b",
                  "reuse": "ex-NULL buildings whose arm B set == full gallery reuse the arm A record (identical "
                           "request: same version, prompt, model, candidate set, deterministic order)",
                  "reused_buildings": reused},
            "A": {"buildings": len(ex_null), "candidates": "full gallery, prompt v0.3, ex-NULL buildings only (reference)",
                  "file": "data/smoke_vnext/wp3_cover_v11_v1/candidates_arm_a.json",
                  "out_dir": "data/smoke_vnext/wp3_cover_v11_v1/codex_arm_a", "order": "arm A runs first"}},
        "judge": {
            "who": "Claude; views images only in the judge phase, only the queued buildings",
            "queue": ["(a) ex-NULL building where arm A pick != arm B pick, or either pick fails the tier rule "
                      "(score_pick not correct)",
                      "(b) covered building where arm B ranked[0] is not in the gold acceptable set"],
            "decision": "per queued building: verdict accept|reject per pick image, optional corrected tier per pick "
                        "image; it replaces the gold tier of that image in score_pick",
            "blinding": "candidate source (arm A/B, local rank) hidden; opaque order"},
        "gates": {"adopt_top12_for_full_run": {"armB_top1_min": 0.95, "armB_top3_min": 0.99, "armB_critical_max": 0},
                  "report": ["arm A on ex-NULL (top-1, critical, default_tier distribution)",
                             "arm B per group (covered / ex_null)", "arm B vs arm A agreement on ex-NULL",
                             "tokens per call vs estimate"]},
        "tokens": {
            "formula": f"{TOK_OVERHEAD:g} + {TOK_PER_IMAGE:g} * n per call (WP3 N100 v0.2 fit; v0.3 prompt is "
                       "~110 tokens longer -> engine estimate uses overhead 4700)",
            "arm_a_calls": len(ex_null), "arm_a_images": sum(nimg[b] for b in ex_null), "arm_a_est": round(a_tok),
            "arm_b_calls_total": len(blds), "arm_b_calls_new": len(blds) - len(reused),
            "arm_b_images_new": sum(len(arm_b[b]) for b in blds if b not in reused),
            "arm_b_est_all": round(b_tok_all), "arm_b_est_new": round(b_tok),
            "total_est": round(a_tok + b_tok),
            "cap": TOKEN_CAP, "ledger": "data/smoke_vnext/wp3_cover_v11_v1/ledger.json (shared by both arms)",
            "engine_guard": "--token-cap 1100000 --est-overhead 4700 --est-tokens-per-image 258.5: no call starts "
                            "whose estimate would exceed the cap",
            "weekly_quota_stop": "stop if codex weekly used_percent >= 70% (quota probe before each arm)"},
        "stops": ["token cap", "weekly quota >= 70%", "input SHA drift vs this file", "retry rate > 5% (engine guard)"],
    }
    text = dumps(pre)
    write_noclobber(pre_p, text)
    psha = sha(pre_p)
    write_noclobber(OUT / "preregistration.sha256", f"{psha}  preregistration.json\n")
    print(json.dumps({"preregistration_sha256": psha, "tokens": pre["tokens"], "reused": reused}, indent=1))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("rank")
    sub.add_parser("prereg")
    a = ap.parse_args(argv)
    return {"rank": cmd_rank, "prereg": cmd_prereg}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""vNext WP3 covers v1.1 smoke: evaluation exactly per the pre-registration ($0: no network, no model calls).

Pre-registration: data/smoke_vnext/wp3_cover_v11_v1/preregistration.json (sha in preregistration.sha256).
Scoring = the registered pure functions of tools/vnext_wp3_cover_v11_local.py (tier_v11 / gold_building /
score_pick / score_arm); that file's SHA must equal the registered one (fail-closed), as must every registered
input / pre-codex output SHA.

Records used per arm: the latest complete record per building whose engine_version is 0.3.0, prompt sha is the
registered v0.3 prompt and candidate_sha256 equals the registered candidate set of that arm. A missing / failed
record is a NULL pick (score_arm). Arm B buildings listed in prereg arms.B.reused_buildings take the identical
arm A record when the arm B file has none (same request: version, prompt, model, candidate set, order) - this is
what `--reuse-from` writes; such rows are counted as reuse (0 tokens).

Judge: judge_queue.json (letter -> idx key) + judge_decisions.jsonl ({canonical_bld_id, best_tier_present,
picks: {letter: {verdict, tier}}}). The queue must have been built from the current arm files (input SHA check);
a judge tier "none" becomes untiered. Judge best_tier_present is reported, never used to change gold_best_tier.

Completeness: arm A 34/34 + arm B 100/100 records + judge queue current and every queued building decided.
  complete   -> eval.md + eval.json, first line 'COVER v1.1 smoke: armB top12 PASS|FAIL (...)'
  incomplete -> eval_interim_<digest8>.md / .json, gate verdict INCOMPLETE (eval.md is reserved for the final
                result so the no-clobber rule never blocks it); digest = sha256 of the arm / judge file SHAs.
No-clobber: an existing output with different content is a hard error.

Free references (no tokens, frozen inputs): local v1.1 tier rank top-1 (local_tier_rank.jsonl), the v0.2
local-confident rule (wp3_n100_v1/local_covers.jsonl) and codex v0.2 covers (wp3_n100_v1/codex/cover.jsonl), all
scored with the v1.1 rule.

Projection: population gallery sizes counted from data/canonical/vnext_s6_lite_building_images_v1.jsonl (read
only); cover tokens/call = measured v0.3 OLS fit when >= 10 v0.3 calls with varied n, else the registered
estimate (4700 + 258.5 n); label tokens = WP3 N100 T_primary; weekly capacity = WP3 N100 lower bound.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vnext_s3_codex_engine as E  # noqa: E402  candidate_sha (pure)
import vnext_wp3_cover_v11_local as L  # noqa: E402  registered rule

ROOT, OUT, N100 = L.ROOT, L.OUT, L.N100
PREREG = OUT / "preregistration.json"
PREREG_SHA = OUT / "preregistration.sha256"
ARM_A = OUT / "codex_arm_a" / "cover.jsonl"
ARM_A_CALLS = OUT / "codex_arm_a" / "calls.jsonl"
ARM_B = OUT / "codex_arm_b" / "cover.jsonl"
ARM_B_CALLS = OUT / "codex_arm_b" / "calls.jsonl"
JUDGE_QUEUE = OUT / "judge_queue.json"
JUDGE_DEC = OUT / "judge_decisions.jsonl"
LEDGER = OUT / "ledger.json"
QUOTA = OUT / "quota_probes.jsonl"
RANK = OUT / "local_tier_rank.jsonl"
N100_EVAL = N100 / "eval.json"
LOCAL_COVERS = N100 / "local_covers.jsonl"
POP_FILE = ROOT / "data/canonical/vnext_s6_lite_building_images_v1.jsonl"
POP_FILE_SHA = "4b7c7eee89aecc8a8c723a95ae8bfa803223d3b08e7e2add9323d9dc732803e6"  # holdout manifest inputs
VERSION = "vnext-wp3-cover-v11-eval-v1"
POP_BUILDINGS_REF = 39_248
K = 12
MIN_FIT_CALLS = 10


# ====================================================================== pure helpers (tested)
def latest_records(rows: list[dict], cands: dict, prompt_sha: str, version: str = "0.3.0") -> dict:
    """{bld: latest complete record of the registered request} (version, prompt, candidate set)."""
    want = {b: E.candidate_sha(list(v)) for b, v in cands.items()}
    out = {}
    for r in rows:
        b = r.get("canonical_bld_id")
        if (b in want and r.get("complete") and r.get("engine_version") == version
                and r.get("prompt_sha256") == prompt_sha and r.get("candidate_sha256") == want[b]):
            out[b] = r
    return out


def merge_reuse(b_recs: dict, a_recs: dict, reused: list[str], cands_a: dict, cands_b: dict) -> tuple[dict, list]:
    """Arm B records + registered reuse of identical arm A requests (only ok records, as --reuse-from)."""
    out, applied = dict(b_recs), []
    for b in reused:
        if b in out or b not in a_recs or a_recs[b].get("status") != "ok":
            continue
        if sorted(cands_a.get(b, [])) != sorted(cands_b.get(b, [])):
            raise SystemExit(f"{b}: registered reuse but arm A / arm B candidate sets differ")
        out[b] = {**a_recs[b], "reused_from": "codex_arm_a/cover.jsonl (eval)", "source_attempts":
                  a_recs[b].get("attempts", []), "attempts": []}
        applied.append(b)
    return out, applied


def judges_from(queue: dict, decisions: list[dict]) -> tuple[dict, dict]:
    """judge_queue letters + decisions -> {bld: {"verdict": {idx: v}, "tier": {idx: int|None}}}, best_tier map."""
    key = {q["canonical_bld_id"]: {k: int(v) for k, v in q["letters"].items()} for q in queue.get("queue", [])}
    out, best = {}, {}
    for d in decisions:
        b = d["canonical_bld_id"]
        if b not in key:
            raise SystemExit(f"judge decision for unqueued building {b}")
        ver, tier = {}, {}
        for letter, p in (d.get("picks") or {}).items():
            if letter not in key[b]:
                raise SystemExit(f"{b}: judge letter {letter} not in queue key")
            i = key[b][letter]
            v = p.get("verdict")
            if v not in ("accept", "reject"):
                raise SystemExit(f"{b}/{letter}: verdict must be accept|reject, got {v!r}")
            ver[i] = v
            t = p.get("tier")
            if t is not None:
                tier[i] = None if str(t) == "none" else int(t)
        out[b] = {"verdict": ver, "tier": tier}
        best[b] = d.get("best_tier_present")
    return out, best


def pick_tier(pick, gb: dict, judge: dict | None):
    if pick is None:
        return None
    jt = (judge or {}).get("tier") or {}
    return jt[pick] if pick in jt else gb["gold_tier"].get(pick)


def summarize(per: dict, blds) -> dict:
    blds = [b for b in blds if b in per]
    n = len(blds)
    t1 = sum(per[b]["top1"]["correct"] for b in blds)
    t3 = sum(per[b]["top3_correct"] for b in blds)
    cr = sum(per[b]["top1"]["critical"] for b in blds)
    nul = sum(per[b]["top1"]["pick"] is None for b in blds)
    return {"n": n, "top1": t1, "top3": t3, "critical": cr, "null_picks": nul,
            "top1_rate": round(t1 / n, 4) if n else None, "top3_rate": round(t3 / n, 4) if n else None}


def ols(xs: list[float], ys: list[float]):
    n = len(xs)
    if n < 2:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    a = my - b * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - a - b * x) ** 2 for x, y in zip(xs, ys))
    return {"a": round(a, 1), "b": round(b, 2), "r2": round(1 - ss_res / ss_tot, 4) if ss_tot else None, "n": n}


def gate(s: dict, g: dict) -> bool:
    return (s["top1_rate"] or 0) >= g["armB_top1_min"] and (s["top3_rate"] or 0) >= g["armB_top3_min"] \
        and s["critical"] <= g["armB_critical_max"]


def pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


# ====================================================================== io
def sha_or_none(p: Path):
    return L.sha(p) if p.exists() else None


def pop_gallery_sizes(path: Path) -> Counter:
    pat = re.compile(rb'"canonical_bld_id":\s*"([^"]+)"')
    c = Counter()
    with open(path, "rb") as fh:
        for line in fh:
            m = pat.search(line)
            if m:
                c[m.group(1)] += 1
    return c


def call_tokens(calls_path: Path, blds: set) -> list[dict]:
    if not calls_path.exists():
        return []
    return [{"bld": c["canonical_bld_id"], "n": c["n_images"], "tokens": c["tokens"]["total"],
             "attempt": c["attempt"]} for c in L.rj(calls_path)
            if c.get("stage") == "cover" and c.get("engine_version") == "0.3.0" and c["canonical_bld_id"] in blds]


# ====================================================================== main
def run(args) -> int:
    pr_sha = L.sha(PREREG)
    if pr_sha != PREREG_SHA.read_text().split()[0]:
        raise SystemExit("preregistration sha mismatch")
    pr = json.loads(PREREG.read_text(encoding="utf-8"))
    drift = []
    for group in ("tools", "inputs_sha256", "outputs_pre_codex_sha256"):
        for p, s in pr[group].items():
            if L.sha(ROOT / p) != s:
                drift.append(p)
    if L.sha(ROOT / pr["contract"]["path"]) != pr["contract"]["sha256"]:
        drift.append(pr["contract"]["path"])
    if drift:
        raise SystemExit(f"SHA drift vs pre-registration: {drift}")
    prompt_sha = pr["engine"]["frozen_sha256"]["prompt_cover_v03"]
    if E.cover_spec("0.3.0")["prompt_sha256"] != prompt_sha:
        raise SystemExit("engine v0.3 prompt sha differs from the registered one")

    _, byb, gold = L.load_all()
    manifest = json.loads(L.MANIFEST.read_text(encoding="utf-8"))
    stratum = {b["canonical_bld_id"]: b["stratum"] for b in manifest["buildings"]}
    ca = json.loads((ROOT / pr["arms"]["A"]["file"]).read_text(encoding="utf-8"))["candidates"]
    cb = json.loads((ROOT / pr["arms"]["B"]["file"]).read_text(encoding="utf-8"))["candidates"]
    ex = sorted(b for b, g in gold.items() if g["group"] == "ex_null")
    cov = sorted(b for b, g in gold.items() if g["group"] == "covered")
    if sorted(ca) != ex or sorted(cb) != sorted(gold):
        raise SystemExit("candidate files do not match the registered groups")

    A = latest_records(L.rj(ARM_A), ca, prompt_sha) if ARM_A.exists() else {}
    Bf = latest_records(L.rj(ARM_B), cb, prompt_sha) if ARM_B.exists() else {}
    B, reuse_eval = merge_reuse(Bf, A, pr["arms"]["B"]["reused_buildings"], ca, cb)
    reuse_file = sorted(b for b, r in Bf.items() if r.get("reused_from"))

    # judge
    arm_sha = {"codex_arm_a/cover.jsonl": sha_or_none(ARM_A), "codex_arm_b/cover.jsonl": sha_or_none(ARM_B)}
    judges, judge_best, judge_state = {}, {}, "queue_not_built"
    queued = []
    if JUDGE_QUEUE.exists():
        q = json.loads(JUDGE_QUEUE.read_text(encoding="utf-8"))
        qin = q.get("inputs_sha256", {})
        stale = qin.get(L.rel(ARM_A)) != arm_sha["codex_arm_a/cover.jsonl"] or \
            qin.get(L.rel(ARM_B)) != arm_sha["codex_arm_b/cover.jsonl"]
        queued = [x["canonical_bld_id"] for x in q.get("queue", [])]
        if stale:
            judge_state = "queue_stale"
        else:
            dec = L.rj(JUDGE_DEC) if JUDGE_DEC.exists() else []
            judges, judge_best = judges_from(q, dec)
            missing = sorted(set(queued) - set(judges))
            judge_state = "done" if not missing else f"pending ({len(judges)}/{len(queued)} decided)"
    complete = len(A) == len(ex) and len(B) == len(gold) and judge_state == "done"

    gold_ex = {b: gold[b] for b in ex}
    sA = L.score_arm(A, gold_ex, judges)
    sB = L.score_arm(B, gold, judges)
    perA, perB = sA["per_building"], sB["per_building"]
    sum_b = {"all": summarize(perB, sorted(gold)), "covered": summarize(perB, cov), "ex_null": summarize(perB, ex),
             "divisare": summarize(perB, [b for b in gold if stratum[b] == "divisare"]),
             "architizer": summarize(perB, [b for b in gold if stratum[b] == "architizer"]),
             "run_subset": summarize(perB, sorted(B))}
    sum_a = {"ex_null": summarize(perA, ex), "run_subset": summarize(perA, sorted(A)),
             "divisare": summarize(perA, [b for b in ex if stratum[b] == "divisare"]),
             "architizer": summarize(perA, [b for b in ex if stratum[b] == "architizer"])}
    g = pr["gates"]["adopt_top12_for_full_run"]
    verdict = ("PASS" if gate(sum_b["all"], g) else "FAIL") if complete else "INCOMPLETE"

    def pick(r):
        return (r.get("ranked_idx") or [None])[0] if r and r.get("status") == "ok" else None

    covered_a = sum(pick(A.get(b)) is not None for b in ex)
    a_detail = []
    for b in ex:
        r = A.get(b)
        pa = pick(r)
        a_detail.append({"canonical_bld_id": b, "stratum": stratum[b], "gold_best_tier": gold[b]["gold_best_tier"],
                         "status": (r or {}).get("status", "missing"), "codex_default_tier": (r or {}).get("default_tier"),
                         "pick": pa, "pick_gold_tier": pick_tier(pa, gold[b], judges.get(b)),
                         "top1_correct": perA[b]["top1"]["correct"], "top3_correct": perA[b]["top3_correct"],
                         "critical": perA[b]["top1"]["critical"], "miss": perA[b]["top1"]["miss"],
                         "arm_b_pick": pick(B.get(b)) if b in B else "not_run",
                         "agree_b": (pick(B.get(b)) == pa) if (b in B and b in A) else None,
                         "judge_best_tier_present": judge_best.get(b)})
    both = [d for d in a_detail if d["agree_b"] is not None]
    tierdist = {
        "armA_codex_default_tier": dict(Counter(str(d["codex_default_tier"]) for d in a_detail if d["status"] != "missing")),
        "armA_pick_gold_tier": dict(Counter(str(d["pick_gold_tier"]) for d in a_detail if d["status"] != "missing")),
        "armA_gold_best_tier_ex_null": dict(Counter(str(gold[b]["gold_best_tier"]) for b in ex)),
        "armB_codex_default_tier": dict(Counter(str(B[b].get("default_tier")) for b in B)),
        "armB_final_pick_gold_tier": dict(Counter(str(pick_tier(pick(B[b]), gold[b], judges.get(b))) for b in B)),
        "armB_final_pick_gold_tier_by_group": {
            grp: dict(Counter(str(pick_tier(pick(B[b]), gold[b], judges.get(b))) for b in B if gold[b]["group"] == grp))
            for grp in ("covered", "ex_null")}}

    # free references (no tokens)
    rank = {r["canonical_bld_id"]: r for r in L.rj(RANK)}
    loc = {b: {"status": "ok", "ranked_idx": [x["idx"] for x in r["ranked"] if x["tier"] is not None][:3]}
           for b, r in rank.items()}
    s_loc = L.score_arm(loc, gold)
    lcov = {r["canonical_bld_id"]: r for r in L.rj(LOCAL_COVERS)}
    conf = sorted(b for b, r in lcov.items() if r["local_confident"])
    s_conf = L.score_arm({b: {"status": "ok", "ranked_idx": [lcov[b]["default_idx"]] + [
        i for i in lcov[b]["top3_idx"] if i != lcov[b]["default_idx"]]} for b in conf}, {b: gold[b] for b in conf})
    v02 = {r["canonical_bld_id"]: r for r in L.rj(L.CODEX_V02) if r.get("complete")}
    s_v02 = L.score_arm(v02, gold)
    refs = {"local_v11_rank_top1": {"all": summarize(s_loc["per_building"], sorted(gold)),
                                    "covered": summarize(s_loc["per_building"], cov),
                                    "ex_null": summarize(s_loc["per_building"], ex)},
            "v02_local_confident_under_v11": {**summarize(s_conf["per_building"], conf), "buildings": conf},
            "codex_v02_cover_under_v11": {"all": summarize(s_v02["per_building"], sorted(gold)),
                                          "covered": summarize(s_v02["per_building"], cov),
                                          "ex_null": summarize(s_v02["per_building"], ex)}}

    # tokens
    ca_calls = call_tokens(ARM_A_CALLS, set(ex))
    cb_calls = call_tokens(ARM_B_CALLS, set(gold))
    est = lambda n, a=4700.0: a + L.TOK_PER_IMAGE * n  # noqa: E731

    def tok_block(calls):
        if not calls:
            return {"calls": 0}
        n = len(calls)
        return {"calls": n, "retries": sum(c["attempt"] > 1 for c in calls),
                "tokens": sum(c["tokens"] for c in calls), "mean_tokens_per_call": round(sum(c["tokens"] for c in calls) / n),
                "mean_images_per_call": round(sum(c["n"] for c in calls) / n, 2),
                "mean_est_4700": round(sum(est(c["n"]) for c in calls) / n),
                "mean_est_4486_v02": round(sum(est(c["n"], L.TOK_OVERHEAD) for c in calls) / n),
                "measured_over_est_4700": round(sum(c["tokens"] for c in calls) / sum(est(c["n"]) for c in calls), 4)}
    allc = ca_calls + cb_calls
    fit = ols([c["n"] for c in allc], [c["tokens"] for c in allc])
    use_fit = bool(fit and fit["n"] >= MIN_FIT_CALLS and len({c["n"] for c in allc}) >= 3)
    a_tok, b_tok = (fit["a"], fit["b"]) if use_fit else (4700.0, L.TOK_PER_IMAGE)
    led = json.loads(LEDGER.read_text(encoding="utf-8")) if LEDGER.exists() else {}
    probes = L.rj(QUOTA) if QUOTA.exists() else []
    tokens = {"ledger_total": led.get("total_tokens"), "ledger_calls": led.get("calls"),
              "ledger_images_sent": led.get("images_sent"), "cap": led.get("cap_total_tokens"),
              "prereg_total_est": pr["tokens"]["total_est"], "arm_a": tok_block(ca_calls), "arm_b": tok_block(cb_calls),
              "arm_b_reused_buildings": len(reuse_eval) + len(reuse_file),
              "fit_v03": fit, "fit_used_for_projection": use_fit,
              "quota_probes": [{"ts": p["ts"], "label": p.get("label"),
                                "used_percent": ((p.get("rate_limits") or {}).get("primary") or {}).get("used_percent")}
                               for p in probes]}

    # projection
    n100 = json.loads(N100_EVAL.read_text(encoding="utf-8"))["projection"]
    pop_sha = L.sha(POP_FILE) if not args.skip_pop_sha else "not_checked"
    if pop_sha not in (POP_FILE_SHA, "not_checked"):
        raise SystemExit("population file sha differs from the holdout manifest input")
    sizes = pop_gallery_sizes(POP_FILE)
    pb, pn = len(sizes), sum(sizes.values())
    pk = sum(min(v, K) for v in sizes.values())
    full_cover = a_tok * pb + b_tok * pn
    k_cover = a_tok * pb + b_tok * pk
    label = n100["scenarios"]["T_primary"]["label_tokens"]
    cap_lb = n100["quota"]["weekly_capacity_lower_bound_floor_display"]
    usable = n100["quota"]["usable_tokens_per_week_lower_bound"]
    frac_conf = len(conf) / len(gold)
    conf_save = frac_conf * k_cover  # skip codex cover on local-confident buildings (holdout fraction)
    scen = {}
    for name, cover in (("top12_all", k_cover), ("full_gallery_all", full_cover),
                        ("top12_with_local_confident_skip", k_cover - conf_save)):
        tot = label + cover
        scen[name] = {"cover_tokens": round(cover), "label_tokens": label, "total_tokens": round(tot),
                      "weeks_usable70_lb": round(tot / usable, 2), "weeks_full100_lb": round(tot / cap_lb, 2)}
    proj = {"population": {"buildings": pb, "images": pn, "sum_min_n_K": pk, "K": K,
                           "mean_gallery": round(pn / pb, 2), "mean_min_n_K": round(pk / pb, 2),
                           "galleries_le_K": sum(v <= K for v in sizes.values()), "file_sha256": pop_sha,
                           "matches_ref_39248": pb == POP_BUILDINGS_REF},
            "cover_tokens_per_call": {"a": a_tok, "b": b_tok, "source": "measured v0.3 OLS" if use_fit
                                      else "registered estimate 4700 + 258.5 n"},
            "label_tokens_T_primary": label, "weekly_capacity_lb": cap_lb, "usable70_lb": usable,
            "local_confident": {"holdout_frac": frac_conf, "cover_tokens_saved": round(conf_save),
                                "v02_top1": f"{s_conf['top1']}/{len(conf)}",
                                "v11_top1": refs["v02_local_confident_under_v11"]["top1"],
                                "v11_critical": refs["v02_local_confident_under_v11"]["critical"]},
            "scenarios": scen}

    state = {"complete": complete, "arm_a_records": f"{len(A)}/{len(ex)}", "arm_b_records": f"{len(B)}/{len(gold)}",
             "arm_b_from_file": len(Bf), "arm_b_reuse_applied_in_eval": reuse_eval, "arm_b_reuse_in_file": reuse_file,
             "arm_a_status": dict(Counter(r.get("status") for r in A.values())),
             "arm_b_status": dict(Counter(r.get("status") for r in B.values())),
             "judge": judge_state, "judge_queued": len(queued), "judge_decided": len(judges)}
    first = (f"COVER v1.1 smoke: armB top12 {verdict} (top1 {pct(sum_b['all']['top1_rate']) if complete else 'n/a'}, "
             f"top3 {pct(sum_b['all']['top3_rate']) if complete else 'n/a'}, "
             f"crit {sum_b['all']['critical'] if complete else 'n/a'}), armA exNULL {covered_a}/{len(ex)} covered, "
             f"tokens {led.get('total_tokens')}")
    if not complete:
        first += (f" [interim: arm A {len(A)}/{len(ex)} run, arm B {len(B)}/{len(gold)} "
                  f"({len(reuse_eval)} via registered reuse), judge {judge_state}]")

    inputs = {L.rel(p): sha_or_none(p) for p in (PREREG, ARM_A, ARM_A_CALLS, ARM_B, ARM_B_CALLS, JUDGE_QUEUE, JUDGE_DEC,
                                                  LEDGER, RANK, LOCAL_COVERS, L.CODEX_V02, N100_EVAL)}
    out = {"eval_version": VERSION, "tool": L.rel(Path(__file__)), "tool_sha256": L.sha(Path(__file__)),
           "preregistration_sha256": pr_sha, "summary_line": first, "state": state, "gate": g, "verdict": verdict,
           "arm_b": sum_b, "arm_a": {**sum_a, "covered": covered_a, "agree_with_b": {
               "both_run": len(both), "same_pick": sum(d["agree_b"] for d in both)}, "detail": a_detail},
           "tier_distribution": tierdist, "free_references": refs, "tokens": tokens, "projection": proj,
           "arm_b_per_building": {b: {**v, "stratum": stratum[b]} for b, v in perB.items()},
           "inputs_sha256": inputs, "paid_calls": 0, "network_requests": 0}
    md = render(out, ex)
    if complete:
        names = ("eval.md", "eval.json")
    else:
        dg = hashlib.sha256(json.dumps({k: v for k, v in inputs.items()}, sort_keys=True).encode()).hexdigest()[:8]
        names = (f"eval_interim_{dg}.md", f"eval_interim_{dg}.json")
    st = [L.write_noclobber(OUT / names[0], md), L.write_noclobber(OUT / names[1], L.dumps(out))]
    print(json.dumps({"written": dict(zip(names, st)), "summary_line": first}, ensure_ascii=False))
    return 0


def row(name, s):
    return (f"| {name} | {s['n']} | {s['top1']}/{s['n']} ({pct(s['top1_rate'])}) | {s['top3']}/{s['n']} "
            f"({pct(s['top3_rate'])}) | {s['critical']} | {s['null_picks']} |")


def render(o: dict, ex: list[str]) -> str:
    st, b, a, t, p = o["state"], o["arm_b"], o["arm_a"], o["tokens"], o["projection"]
    Lm = [o["summary_line"], "",
          f"Eval `{o['tool']}` sha `{o['tool_sha256']}`; pre-registration sha `{o['preregistration_sha256']}`. "
          f"$0 eval: no network, no model calls.", ""]
    Lm.append(f"**State**: complete={st['complete']}; arm A records {st['arm_a_records']} {st['arm_a_status']}; arm B "
              f"records {st['arm_b_records']} (file {st['arm_b_from_file']}, registered reuse applied in eval "
              f"{len(st['arm_b_reuse_applied_in_eval'])}) {st['arm_b_status']}; judge {st['judge']} "
              f"(queued {st['judge_queued']}, decided {st['judge_decided']}).")
    if not st["complete"]:
        Lm.append("")
        Lm.append("> INTERIM: gate not evaluated. Missing records count as NULL picks (misses) in the all-100 / all-34 "
                  "rows; the run-subset rows score only buildings with a record, against gold labels "
                  + ("plus judge verdicts." if st["judge"] == "done" else "only (no judge verdicts yet)."))
    Lm += ["", f"Gate (adopt top-{K} for the full run): arm B top-1 >= {o['gate']['armB_top1_min']:.0%}, top-3 >= "
           f"{o['gate']['armB_top3_min']:.0%}, critical <= {o['gate']['armB_critical_max']} -> **{o['verdict']}**", "",
           "## 1. Arm B: local top-12 candidates -> codex v0.3 (all 100)", "",
           "| subset | n | top-1 | top-3 | critical | NULL picks |", "|---|---:|---:|---:|---:|---:|"]
    for k, name in (("all", "all (missing = NULL)"), ("covered", "previously covered (66)"),
                    ("ex_null", "ex-NULL (34)"), ("divisare", "divisare"), ("architizer", "architizer"),
                    ("run_subset", "run subset only")):
        Lm.append(row(name, b[k]))
    Lm += ["", "## 2. Arm A: full gallery -> codex v0.3 (34 ex-NULL)", "",
           "| subset | n | top-1 | top-3 | critical | NULL picks |", "|---|---:|---:|---:|---:|---:|"]
    for k, name in (("ex_null", "ex-NULL (missing = NULL)"), ("run_subset", "run subset only"),
                    ("divisare", "divisare"), ("architizer", "architizer")):
        Lm.append(row(name, a[k]))
    Lm += ["", f"- covered (non-NULL pick): **{a['covered']}/{len(ex)}**; arm A vs arm B same pick: "
           f"{a['agree_with_b']['same_pick']}/{a['agree_with_b']['both_run']} (both run)", "",
           "| bld | src | gold best tier | status | codex tier | pick | pick gold tier | top-1 | top-3 | crit | miss | arm B pick |",
           "|---|---|---:|---|---:|---:|---:|---|---|---|---|---:|"]
    for d in a["detail"]:
        Lm.append(f"| {d['canonical_bld_id']} | {d['stratum']} | {d['gold_best_tier']} | {d['status']} | "
                  f"{d['codex_default_tier']} | {d['pick']} | {d['pick_gold_tier']} | {d['top1_correct']} | "
                  f"{d['top3_correct']} | {d['critical']} | {d['miss'] or '-'} | {d['arm_b_pick']} |")
    td = o["tier_distribution"]
    Lm += ["", "## 3. Tier distribution", ""]
    for k, v in td.items():
        Lm.append(f"- {k}: {json.dumps(v, sort_keys=True)}")
    r = o["free_references"]
    Lm += ["", "## 4. Free references (no tokens, v1.1 rule)", "",
           "| reference | subset | n | top-1 | top-3 | critical | NULL picks |", "|---|---|---:|---:|---:|---:|---:|"]
    for name in ("local_v11_rank_top1", "codex_v02_cover_under_v11"):
        for sub in ("all", "covered", "ex_null"):
            s = r[name][sub]
            Lm.append(f"| {name} | {sub} | {s['n']} | {s['top1']}/{s['n']} ({pct(s['top1_rate'])}) | {s['top3']}/{s['n']} "
                      f"({pct(s['top3_rate'])}) | {s['critical']} | {s['null_picks']} |")
    s = r["v02_local_confident_under_v11"]
    Lm.append(f"| v02_local_confident_under_v11 | local-confident | {s['n']} | {s['top1']}/{s['n']} ({pct(s['top1_rate'])}) | "
              f"{s['top3']}/{s['n']} ({pct(s['top3_rate'])}) | {s['critical']} | {s['null_picks']} |")
    Lm += ["", "## 5. Tokens", "",
           f"- ledger: {t['ledger_total']} tokens / {t['ledger_calls']} calls (incl. quota probes) / "
           f"{t['ledger_images_sent']} images; cap {t['cap']}; pre-registered estimate {t['prereg_total_est']}",
           f"- quota probes: {t['quota_probes']}", "",
           "| arm | calls | retries | tokens | mean tokens/call | mean imgs/call | est 4700+258.5n | est 4486+258.5n | measured / est4700 |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for k in ("arm_a", "arm_b"):
        x = t[k]
        if x["calls"]:
            Lm.append(f"| {k} | {x['calls']} | {x['retries']} | {x['tokens']} | {x['mean_tokens_per_call']} | "
                      f"{x['mean_images_per_call']} | {x['mean_est_4700']} | {x['mean_est_4486_v02']} | "
                      f"{x['measured_over_est_4700']} |")
        else:
            Lm.append(f"| {k} | 0 | - | - | - | - | - | - | - |")
    Lm.append(f"- arm B reused buildings (0 tokens): {t['arm_b_reused_buildings']}; v0.3 fit {t['fit_v03']} "
              f"(used for projection: {t['fit_used_for_projection']})")
    pp = p["population"]
    lc = p["local_confident"]
    Lm += ["", f"## 6. Full-run projection ({pp['buildings']:,} buildings / {pp['images']:,} images)", "",
           f"- population galleries: mean {pp['mean_gallery']}, mean min(n,{K}) {pp['mean_min_n_K']}, galleries <= {K}: "
           f"{pp['galleries_le_K']:,}; matches 39,248: {pp['matches_ref_39248']}",
           f"- cover tokens/call = {p['cover_tokens_per_call']['a']} + {p['cover_tokens_per_call']['b']} * n "
           f"({p['cover_tokens_per_call']['source']}); every building gets a cover call (v1.1 ladder, no NULL-by-design)",
           f"- label tokens (WP3 N100 T_primary): {p['label_tokens_T_primary']:,}; weekly capacity lower bound "
           f"{p['weekly_capacity_lb']:,} (usable 70%: {p['usable70_lb']:,})",
           f"- v0.2 local-confident skip: holdout {lc['holdout_frac']:.0%} of buildings, saves {lc['cover_tokens_saved']:,} "
           f"cover tokens; v0.2 top-1 {lc['v02_top1']}, under v1.1 rule top-1 {lc['v11_top1']}/{round(lc['holdout_frac'] * 100)}"
           f" crit {lc['v11_critical']}", "",
           "| scenario | cover tokens | label tokens | **total** | weeks (70% usable, LB) | weeks (100%, LB) |",
           "|---|---:|---:|---:|---:|---:|"]
    for k, v in p["scenarios"].items():
        Lm.append(f"| {k} | {v['cover_tokens']:,} | {v['label_tokens']:,} | **{v['total_tokens']:,}** | "
                  f"{v['weeks_usable70_lb']} | {v['weeks_full100_lb']} |")
    Lm += ["", "## 7. Inputs", ""]
    for k, v in o["inputs_sha256"].items():
        Lm.append(f"- `{k}` `{v}`")
    return "\n".join(Lm) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--skip-pop-sha", action="store_true", help="do not hash the 727 MB population file")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())

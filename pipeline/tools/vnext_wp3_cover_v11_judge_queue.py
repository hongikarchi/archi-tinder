#!/usr/bin/env python3
"""vNext WP3 covers v1.1: judge queue + blinded judge chunks (pre-registered rule, $0, no model calls).

Queue rule (preregistration.json "judge.queue"):
  (a) ex_null building where arm A pick != arm B pick, or either pick fails the tier rule
      (score_pick not correct; a NULL / failed pick counts as a pick of None)
  (b) covered building where arm B ranked[0] is not in the gold acceptable set
"pick" = ranked_idx[0] of an ok record (None if failed / missing / empty).

Images to judge per queued building = union of ranked_idx[:3] of arm A (ex_null only) and arm B, so both
the top-1 and the top-3 metric can use the judge verdicts. NULL picks are not judge items (no image).

Outputs (no-clobber) in data/smoke_vnext/wp3_cover_v11_v1/:
  judge_queue.json        UNBLINDED key: reasons, picks per arm, opaque-id -> idx map, letter -> idx map
                          (the judge must NOT open it)
  judge_chunks/chunk_N.json  BLINDED: per building its whole gallery (image paths, shuffled by
                          sha256(salt|bld|idx), opaque ids g01..), the picks to evaluate as letters A, B, ...
                          in sha256(salt|bld|idx) order -> opaque gallery id. No arm names, no local rank,
                          no gold tiers, no codex default_tier. Each chunk <= MAX_CHUNK_IMAGES gallery images.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vnext_wp3_cover_v11_local as L  # noqa: E402  registered rule (tier_v11 / gold_building / score_pick)

ROOT = L.ROOT
OUT = L.OUT
PREREG = OUT / "preregistration.json"
ARM_A = OUT / "codex_arm_a" / "cover.jsonl"
ARM_B = OUT / "codex_arm_b" / "cover.jsonl"
FETCH_LOG = L.FETCH_LOG
VERSION = "vnext-wp3-cover-v11-judge-v1"
SALT_GAL = "vnext-wp3-cover-v11-judge-gallery-v1"
SALT_PICK = "vnext-wp3-cover-v11-judge-pick-v1"
MAX_CHUNK_IMAGES = 120

LADDER = [
    "1 photograph, exterior, whole building or whole facade (non-aerial first, aerial second)",
    "2 photograph, exterior, building partly visible (site context or facade/element detail)",
    "3 photograph, interior or entrance/threshold, whole room or space",
    "4 rendering, whole building or space (exterior first)",
    "5 photograph of a physical model",
    "6 drawing (perspective or axonometric first)",
    "none: out of scope (logo, text, people/event, product, furniture, artwork, material sample, "
    "collage without a dominant image, not the project) or outside every tier",
]


def h(salt: str, bld: str, idx: int) -> str:
    return hashlib.sha256(f"{salt}|{bld}|{idx}".encode()).hexdigest()


def latest_ok(path: Path) -> dict:
    out = {}
    for r in L.rj(path):
        if r.get("complete"):
            out[r["canonical_bld_id"]] = r
    return out


def pick_of(r: dict | None):
    if not r or r.get("status") != "ok" or not r.get("ranked_idx"):
        return None
    return r["ranked_idx"][0]


def top3(r: dict | None) -> list[int]:
    if not r or r.get("status") != "ok":
        return []
    return list(r.get("ranked_idx") or [])[:3]


def main() -> int:
    pr_sha = L.sha(PREREG)
    exp = (OUT / "preregistration.sha256").read_text().split()[0]
    if pr_sha != exp:
        raise SystemExit("preregistration sha mismatch")
    _, byb, gold = L.load_all()
    A, B = latest_ok(ARM_A), latest_ok(ARM_B)
    paths = {r["idx"]: r["image_path"] for r in L.rj(FETCH_LOG) if r.get("status") == "ok"}
    queue, chunks_src = [], []
    for bld in sorted(gold):
        gb = gold[bld]
        pa, pb = pick_of(A.get(bld)), pick_of(B.get(bld))
        reasons = []
        if gb["group"] == "ex_null":
            sa, sb = L.score_pick(pa, gb), L.score_pick(pb, gb)
            if pa != pb:
                reasons.append("a:arm_a_pick_ne_arm_b_pick")
            if not sa["correct"]:
                reasons.append(f"a:arm_a_fails_tier_rule({sa['miss']})")
            if not sb["correct"]:
                reasons.append(f"a:arm_b_fails_tier_rule({sb['miss']})")
            imgs = sorted(set(top3(A.get(bld))) | set(top3(B.get(bld))))
        else:
            if pb not in gb["target_idx"]:
                reasons.append("b:arm_b_top1_not_in_gold_acceptable" + ("(null)" if pb is None else ""))
            imgs = sorted(set(top3(B.get(bld))))
        if not reasons:
            continue
        gal = sorted((x["idx"] for x in byb[bld]), key=lambda i: h(SALT_GAL, bld, i))
        gid = {i: f"g{k:02d}" for k, i in enumerate(gal, 1)}
        porder = sorted(imgs, key=lambda i: h(SALT_PICK, bld, i))
        letters = {chr(65 + k): i for k, i in enumerate(porder)}
        queue.append({"canonical_bld_id": bld, "group": gb["group"], "reasons": reasons,
                      "arm_a": None if gb["group"] == "covered" else {
                          "status": (A.get(bld) or {}).get("status", "missing"), "pick": pa,
                          "ranked_idx": top3(A.get(bld)), "default_tier": (A.get(bld) or {}).get("default_tier")},
                      "arm_b": {"status": (B.get(bld) or {}).get("status", "missing"), "pick": pb,
                                "ranked_idx": top3(B.get(bld)), "default_tier": (B.get(bld) or {}).get("default_tier")},
                      "judge_idx": imgs, "letters": letters, "gallery_ids": {v: k for k, v in gid.items()},
                      "n_gallery": len(gal)})
        chunks_src.append({"canonical_bld_id": bld, "n_gallery": len(gal),
                           "gallery": [{"id": gid[i], "image_path": str(ROOT / paths[i]).replace("\\", "/")}
                                       for i in gal],
                           "picks": [{"letter": L_, "image_id": gid[i]} for L_, i in letters.items()],
                           "no_image_pick": any(p is None for p in ([pa, pb] if gb["group"] == "ex_null" else [pb]))})
    # blind building order too, then greedy pack <= MAX_CHUNK_IMAGES
    chunks_src.sort(key=lambda c: hashlib.sha256(f"{SALT_GAL}|order|{c['canonical_bld_id']}".encode()).hexdigest())
    chunks, cur, n = [], [], 0
    for c in chunks_src:
        if cur and n + c["n_gallery"] > MAX_CHUNK_IMAGES:
            chunks.append(cur)
            cur, n = [], 0
        cur.append(c)
        n += c["n_gallery"]
    if cur:
        chunks.append(cur)
    task = ("Per building: look at every gallery image, decide which ladder tier is the best one present in the "
            "gallery (best_tier_present: 1..6 or none), then for each pick letter give verdict accept|reject as "
            "the building's default cover under the ladder (accept = a fit image of the best tier present) and the "
            "pick image's tier (1..6 or none). no_image_pick=true means some engine returned no cover.")
    written = []
    for k, ch in enumerate(chunks, 1):
        doc = {"version": VERSION, "chunk": k, "of": len(chunks), "contract": "docs/vnext/CONTRACT_COVERS.md v1.1",
               "ladder": LADDER, "task": task,
               "decision_format": {"canonical_bld_id": "...", "best_tier_present": "1..6|none",
                                   "picks": {"A": {"verdict": "accept|reject", "tier": "1..6|none"}}},
               "n_buildings": len(ch), "n_images": sum(c["n_gallery"] for c in ch), "buildings": ch}
        p = OUT / "judge_chunks" / f"chunk_{k}.json"
        L.write_noclobber(p, L.dumps(doc))
        written.append({"file": L.rel(p), "buildings": len(ch), "images": doc["n_images"],
                        "picks": sum(len(c["picks"]) for c in ch)})
    qdoc = {"version": VERSION, "tool": "tools/vnext_wp3_cover_v11_judge_queue.py",
            "tool_sha256": L.sha(Path(__file__)), "preregistration_sha256": pr_sha,
            "inputs_sha256": {L.rel(ARM_A): L.sha(ARM_A), L.rel(ARM_B): L.sha(ARM_B)},
            "rule": json.loads(PREREG.read_text(encoding="utf-8"))["judge"]["queue"],
            "judge_items": "union of ranked_idx[:3] of arm A (ex_null) and arm B per queued building",
            "blinding": "chunks hold no arm names / local rank / gold tier / default_tier; gallery and pick order "
                        "by salted sha256; THIS FILE IS THE UNBLINDED KEY - judge must not open it",
            "counts": {"queued": len(queue),
                       "a_ex_null": sum(q["group"] == "ex_null" for q in queue),
                       "b_covered": sum(q["group"] == "covered" for q in queue),
                       "judge_images": sum(len(q["judge_idx"]) for q in queue),
                       "gallery_images": sum(q["n_gallery"] for q in queue)},
            "chunks": written, "queue": queue}
    L.write_noclobber(OUT / "judge_queue.json", L.dumps(qdoc))
    print(json.dumps({"counts": qdoc["counts"], "chunks": written}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

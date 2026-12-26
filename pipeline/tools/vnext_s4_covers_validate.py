#!/usr/bin/env python3
"""Check an S4 covers folder against the raw S3 rows, without importing the builder.

    python tools/vnext_s4_covers_validate.py --s3 <data/s3_full_v1> --out <S4 folder>

Rebuilds each building's eligible images with its own reading of docs/vnext/CONTRACT_COVERS.md. Exit 1 on any failure.
"""
import argparse
import hashlib
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

PHOTO_RULES = {  # slot: (spatial_context, framing_scale, camera_angle); None = any
    "exterior": ({"exterior"}, {"overall"}, None),
    "interior": ({"interior", "threshold"}, {"overall"}, None),
    "aerial": ({"exterior"}, {"overall", "site_context"}, {"aerial_oblique", "aerial_top_down"}),
    "detail": (None, {"element_detail", "material_detail"}, None),
}
ORDER = ["default", "exterior", "interior", "drawing", "aerial", "detail"]


def allowed(slot, lab):
    if lab["in_scope"] is not True:
        return False
    if slot == "drawing":
        return lab["medium"] == "drawing"
    wanted = zip(PHOTO_RULES[slot], (lab["spatial_context"], lab["framing_scale"], lab["camera_angle"]))
    return lab["medium"] == "photograph" and all(w is None or v in w for w, v in wanted)


def is_tier_one(lab):
    return allowed("exterior", lab)


def check_building(rows, preds, codex, cover) -> list[str]:
    bad = []
    labels = {r["img_idx"]: codex.get(r["img_idx"], r["labels"]) for r in preds if r["status"] == "ok"}
    asset = {r["img_idx"]: r["image_asset_id"] for r in preds}
    if [r["slot"] for r in rows] != ORDER:
        return ["slots"]
    for r in rows:
        pick, slot = r["selected_img_idx"], r["slot"]
        if (pick is None) != (r["selected_image_asset_id"] is None) or (pick is not None and asset.get(pick) != r["selected_image_asset_id"]):
            bad.append("asset_id")
        if (pick is None) != (r["decision_method"] is None) or (pick is None and not r["review_required"]):
            bad.append("empty_slot")
        if r["review_required"] != bool(r["review_reasons"]):
            bad.append("review_flag")
        if slot == "default":
            if (pick, r["default_tier"]) != (cover["default_cover_idx"], cover["default_tier"]):
                bad.append("default_changed")
            if pick is not None and pick not in labels:
                bad.append("default_not_usable")
            if (r["default_tier"] or 0) > 1 and any(map(is_tier_one, labels.values())) and "tier_downgrade" not in r["review_reasons"]:
                bad.append("downgrade_not_flagged")
            continue
        want = {i for i, lab in labels.items() if allowed(slot, lab)}
        got = [c["img_idx"] for c in r["candidates"]]
        if r["n_eligible"] != len(want) or not set(got) <= want or len(set(got)) != len(got) or len(got) != min(len(want), 12):
            bad.append("candidates")
        if pick != (got[0] if got else None):
            bad.append("not_first_candidate")
        aerial = [labels[i]["camera_angle"].startswith("aerial") for i in got if i in labels]
        if slot == "exterior" and aerial != sorted(aerial):
            bad.append("aerial_before_ground")
        plain = [c["score"] for c in r["candidates"] if c["judged_place"] is None and not c["second_choice"]]
        if plain != sorted(plain, reverse=True):
            bad.append("score_order")
        if r["close_margin"] and r["decision_method"] != "deterministic":
            bad.append("close_but_judged")
    return bad


def check_part(job):
    path, blds = job
    preds = {b: [] for b in blds}
    with open(path, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r["canonical_bld_id"] in preds:
                preds[r["canonical_bld_id"]].append(r)
    count = Counter()
    for b, (rows, codex, cover) in blds.items():
        count.update(check_building(rows, preds[b], codex, cover) or ["ok"])
    return count


def jsonl(path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            yield json.loads(line)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--s3", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    manifest = json.loads((a.out / "manifest.json").read_text(encoding="utf-8"))
    fails = Counter()
    for base, files in ((a.s3, manifest["inputs"]), (a.out, manifest["outputs"])):
        for name, sha in files.items():
            fails["file_hash"] += hashlib.sha256((base / name).read_bytes()).hexdigest() != sha

    part_of = {b: line["part"] for line in jsonl(a.s3 / "full/checkpoint.jsonl") for b in line["buildings"]}
    codex, covers = {}, {}
    for kind, into in (("labels", codex), ("covers", covers)):
        for p in sorted((a.s3 / "codex" / kind).glob("part-*.jsonl")):
            for r in jsonl(p):
                b = r["canonical_bld_id"]
                if r.get("status") != "ok" or r["local_part"] != part_of[b]:
                    continue
                if r["kind"] == "label":
                    into.setdefault(b, {})[r["img_idx"]] = r["labels"]
                elif r["kind"] == "cover":
                    into[b] = {k: r[k] for k in ("default_cover_idx", "default_tier")}
    rows = {}
    for r in jsonl(a.out / "covers.jsonl"):
        rows.setdefault(r["canonical_bld_id"], []).append(r)
    fails["building_count"] += len(rows) != manifest["buildings"]
    if manifest["limit_parts"] is None:
        fails["buildings_missing"] += len(set(part_of) ^ set(rows))
    parts = {}
    for b, rs in rows.items():
        parts.setdefault(part_of[b], {})[b] = (rs, codex.get(b, {}), covers[b])
    with ProcessPoolExecutor(a.workers) as pool:
        for c in pool.map(check_part, ((a.s3 / f"full/parts/preds_{p:06d}.jsonl", d) for p, d in sorted(parts.items()))):
            fails.update(c)
    ok = fails.pop("ok", 0)
    fails = {k: v for k, v in fails.items() if v}
    print(json.dumps({"buildings_ok": ok, "buildings": len(rows), "failures": fails}))
    return 1 if fails or ok != len(rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())

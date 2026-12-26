#!/usr/bin/env python3
"""vNext S4: choose the default cover and the five typed covers of every building from the finished S3 results.

    python tools/vnext_s4_covers.py --s3 <data/s3_full_v1> --out <new folder> [--limit-parts N]

Reads S3 only (local labels, codex labels, codex cover choice), makes no network or model call, and writes
covers.jsonl (six rows per building), compare_queue.jsonl (slots whose first two candidates are close) and
manifest.json into a folder that must not exist yet. Contract: docs/vnext/CONTRACT_COVERS.md.

- `default` is the codex comparison already made in S3; it is copied, never re-ranked.
- Typed slots are ranked here. A codex comparison that covered eligible images of a JUDGED slot goes first.
- Two user decisions stay open and are not taken here: rows carry the S3 building key (canonical_bld_id) without
  the registry id, and default_tier 4-6 is recorded without deciding whether those covers are served.
"""
import argparse
import hashlib
import json
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

VERSION = "vnext-s4-covers-v0.1-draft"
CONTRACT = ROOT / "docs/vnext/CONTRACT_COVERS.md"
SLOTS = ("exterior", "interior", "drawing", "aerial", "detail")
JUDGED_SLOTS = ("exterior", "interior", "drawing", "aerial")  # codex ranked whole-building views, not details
AERIAL = ("aerial_oblique", "aerial_top_down")
CODEX_LABEL_CONFIDENCE = 0.966  # measured on 225 images, WP3 N10
LEGIBILITY = {"high": 1.0, "low": 0.4}
UNFINISHED = 0.5  # construction, ruin or demolition in an exterior view
FULL_SHORT_SIDE = 1000  # px; smaller originals lose score in proportion
CLOSE_MARGIN = 0.05
KEEP_CANDIDATES = 12


def config() -> dict:
    return {"judged_slots": JUDGED_SLOTS, "codex_label_confidence": CODEX_LABEL_CONFIDENCE, "legibility": LEGIBILITY,
            "unfinished": UNFINISHED, "full_short_side": FULL_SHORT_SIDE, "close_margin": CLOSE_MARGIN,
            "keep_candidates": KEEP_CANDIDATES}


def ladder_tier(lab: dict) -> int | None:
    """Tier 1-6 of the default ladder, or None."""
    from vnext_wp3_cover_v11_local import tier_v11
    t = tier_v11(lab)
    return t[0] if t else None


def eligible(slot: str, lab: dict) -> int | None:
    """0 = first choice, 1 = second choice, None = not allowed in this slot."""
    if not lab["in_scope"]:
        return None
    if slot == "drawing":
        return 0 if lab["medium"] == "drawing" else None
    if lab["medium"] != "photograph":
        return None
    space, framing, aerial = lab["spatial_context"], lab["framing_scale"], lab["camera_angle"] in AERIAL
    if slot == "exterior" and space == "exterior" and framing == "overall":
        return int(aerial)
    if slot == "interior" and space in ("interior", "threshold") and framing == "overall":
        return 0
    if slot == "aerial" and space == "exterior" and aerial and framing in ("overall", "site_context"):
        return 0
    if slot == "detail" and framing in ("element_detail", "material_detail"):
        return 0
    return None


def slot_probability(slot: str, P: dict) -> float:
    def p(head, *names):
        return sum(P[head].get(n, 0.0) for n in names)
    if slot == "drawing":
        return p("medium", "drawing")
    photo = p("medium", "photograph")
    if slot == "exterior":
        return photo * p("spatial_context", "exterior") * p("framing_scale", "overall")
    if slot == "interior":
        return photo * p("spatial_context", "interior", "threshold") * p("framing_scale", "overall")
    if slot == "aerial":
        return photo * p("spatial_context", "exterior") * p("camera_angle", *AERIAL)
    return photo * p("framing_scale", "element_detail", "material_detail")


def slot_score(slot: str, img: dict) -> float:
    lab = img["labels"]
    s = CODEX_LABEL_CONFIDENCE if img["label_engine"] == "codex" else slot_probability(slot, img["P"])
    s *= LEGIBILITY.get(lab["project_legibility"], LEGIBILITY["low"])
    s *= min(1.0, min(img["orig_wh"]) / FULL_SHORT_SIDE)
    if slot in ("exterior", "aerial") and lab["project_state"] != "visibly_finished":
        s *= UNFINISHED
    return round(s, 6)


def slot_row(slot: str, images: list[dict], judged: dict[int, int]) -> dict:
    """judged: {img_idx: place in the codex comparison}."""
    ranked = []
    for img in images:
        choice = eligible(slot, img["labels"])
        if choice is None:
            continue
        place = judged.get(img["img_idx"]) if slot in JUDGED_SLOTS else None
        score = slot_score(slot, img)
        order = (choice, place is None, place or 0, -score, img["sort_order"], img["img_idx"])
        ranked.append((order, {"img_idx": img["img_idx"], "image_asset_id": img["image_asset_id"], "score": score,
                               "second_choice": bool(choice), "judged_place": place,
                               "label_engine": img["label_engine"]}))
    ranked = [c for _, c in sorted(ranked, key=lambda x: x[0])]
    first, second = (ranked + [None, None])[:2]
    by_judge = bool(first) and first["judged_place"] is not None
    comparable = bool(second) and not by_judge and first["second_choice"] == second["second_choice"]
    margin = round(first["score"] - second["score"], 6) if comparable else None
    return {"slot": slot, "selected_img_idx": first and first["img_idx"],
            "selected_image_asset_id": first and first["image_asset_id"],
            "decision_method": None if not first else "comparative_vision" if by_judge else "deterministic",
            "margin": margin, "close_margin": margin is not None and margin < CLOSE_MARGIN,
            "n_eligible": len(ranked), "candidates": ranked[:KEEP_CANDIDATES],
            "review_reasons": [] if first else ["no_eligible_image"]}


def default_row(images: list[dict], cover: dict) -> dict:
    by_idx = {i["img_idx"]: i for i in images}
    pick, tier = cover["default_cover_idx"], cover["default_tier"]
    best = min((t for t in (ladder_tier(i["labels"]) for i in images) if t), default=None)
    reasons = []
    if pick is None:
        reasons.append("no_default")
    elif best is not None and best < tier:
        reasons.append("tier_downgrade")
    if pick is not None and pick not in by_idx:
        raise ValueError(f"{cover['canonical_bld_id']}: default image {pick} has no usable S3 row")
    return {"slot": "default", "selected_img_idx": pick,
            "selected_image_asset_id": by_idx[pick]["image_asset_id"] if pick is not None else None,
            "decision_method": "comparative_vision" if pick is not None else None,
            "default_tier": tier, "best_label_tier": best,
            "label_tier": ladder_tier(by_idx[pick]["labels"]) if pick is not None else None,
            "candidates": [{"img_idx": i, "image_asset_id": by_idx[i]["image_asset_id"], "judged_place": n}
                           for n, i in enumerate(cover["ranked_idx"])],
            "review_reasons": reasons}


def building_rows(bld: str, preds: list[dict], codex_labels: dict[int, dict], cover: dict) -> list[dict]:
    images = []
    for r in preds:
        if r["status"] != "ok":
            continue
        codex = codex_labels.get(r["img_idx"])
        images.append(r | {"labels": codex or r["labels"], "label_engine": "codex" if codex else "local"})
    judged = {i: n for n, i in enumerate(cover["ranked_idx"])}
    rows = [default_row(images, cover)] + [slot_row(s, images, judged) for s in SLOTS]
    return [{"canonical_bld_id": bld} | r | {"review_required": bool(r["review_reasons"]), "version": VERSION}
            for r in rows]


def run_part(job) -> list[tuple[str, list[dict]]]:
    path, sha, keep, labels, covers = job
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError(f"{path} is not the file recorded in the S3 checkpoint")
    preds = {b: [] for b in keep}
    for line in data.decode("utf-8").splitlines():
        r = json.loads(line)
        if r["canonical_bld_id"] in preds:
            preds[r["canonical_bld_id"]].append(r)
    return [(b, building_rows(b, preds[b], labels.get(b, {}), covers[b])) for b in keep]


def jobs(s3: Path, limit_parts: int | None):
    import vnext_s3_full_codex as codex
    import vnext_s3_full_local as local
    label_rows, cover_rows = codex.load_codex_latest(s3 / "codex", s3 / "full")
    labels: dict[str, dict[int, dict]] = {}
    for (b, i), r in label_rows.items():
        if r["status"] == "ok":
            labels.setdefault(b, {})[i] = r["labels"]
    covers = {b: {k: r[k] for k in ("canonical_bld_id", "default_cover_idx", "default_tier", "ranked_idx")}
              for b, r in cover_rows.items() if r["status"] == "ok"}
    latest = local.latest_parts(s3 / "full")
    if missing := set(latest) - set(covers):
        raise ValueError(f"{len(missing)} buildings have no finished codex cover")
    for line in local.read_jsonl_tolerant(s3 / "full/checkpoint.jsonl")[:limit_parts]:
        keep = [b for b in line["buildings"] if latest[b] == line["part"]]
        name = f"parts/preds_{line['part']:06d}.jsonl"
        yield (str(s3 / "full" / name), line["files"][name], keep,
               {b: labels[b] for b in keep if b in labels}, {b: covers[b] for b in keep})


def sha256_file(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def summary(rows: list[dict]) -> dict:
    count = {s: Counter() for s in ("default", *SLOTS)}
    for r in rows:
        c = count[r["slot"]]
        c["filled" if r["selected_img_idx"] is not None else "empty"] += 1
        c[f"by {r['decision_method']}"] += 1
        c["close_margin"] += r.get("close_margin", False)
        c.update(r["review_reasons"])
        if r["slot"] == "default":
            c[f"tier {r['default_tier']}"] += 1
    return {s: dict(sorted(c.items())) for s, c in count.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--s3", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--limit-parts", type=int, help="only the first N parts, for a smoke run")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True)
    built = {}
    with ProcessPoolExecutor(a.workers) as pool:
        for part in pool.map(run_part, jobs(a.s3, a.limit_parts)):
            built.update(part)
    rows = [r for b in sorted(built) for r in built[b]]
    dump = lambda rs: "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rs)  # noqa: E731
    for name, rs in (("covers.jsonl", rows), ("compare_queue.jsonl", [r for r in rows if r.get("close_margin")])):
        (a.out / name).write_text(dump(rs), encoding="utf-8", newline="\n")
    manifest = {
        "version": VERSION, "config": config(), "buildings": len(built), "limit_parts": a.limit_parts,
        "inputs": {p.relative_to(a.s3).as_posix(): sha256_file(p) for p in
                   [a.s3 / "full/checkpoint.jsonl", *sorted((a.s3 / "codex").glob("[lc]*s/part-*.jsonl"))]
                   if "calls" not in p.parts},
        "contract_sha256": sha256_file(CONTRACT), "tool_sha256": sha256_file(Path(__file__)),
        "outputs": {n: sha256_file(a.out / n) for n in ("covers.jsonl", "compare_queue.jsonl")},
        "summary": summary(rows)}
    (a.out / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8", newline="\n")
    print(json.dumps(manifest["summary"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

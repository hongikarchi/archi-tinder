#!/usr/bin/env python3
"""fix2026q3 item 1: SigLIP prescreen — does the display cover contradict the
deployed R4 label? (roof_type / facade_pattern / structural_system)

READ-ONLY vs Neon (one SELECT for targets). Local files only. The output flags
feed an in-session LLM confirm + refute pipeline; nothing here writes the DB.

Stages (all resume-safe, chunked foreground via --max):
  --targets   dump target rows + labels from Neon -> targets.jsonl
  --download  fetch covers -> shared cache data/reports/cover_audit/_cache/{cid}.img
              (resized <=800px JPEG q85; divisare-dominated hosts -> workers<=5 + backoff)
  --score     SigLIP sigmoid probs for all 3 axes' prompt sets -> siglip_scores.jsonl
  --flag      apply per-axis contradiction rule -> flags.jsonl + summary
  --calibrate print scores for known-bad (cid,axis) pairs to tune thresholds

Flag rule (per axis, conservative / precision-first):
  p(label) < t_low  AND  max p(other value) > t_high  AND  p(not_visible) < t_nv
structural_system: cross-family contradictions only; 'Hybrid' never flagged.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.canonical_v2_neon_loader import _connect  # noqa: E402
from tools.r4_axis_merge import VOCAB_BY_AXIS  # noqa: E402

OUT_DIR = ROOT / "data/reports/fix2026q3/r4_prescreen"
TARGETS = OUT_DIR / "targets.jsonl"
SCORES = OUT_DIR / "siglip_scores.jsonl"
FLAGS = OUT_DIR / "flags.jsonl"
CACHE = ROOT / "data/reports/cover_audit/_cache"

AXES = ("roof_type", "facade_pattern", "structural_system")
NOT_VISIBLE = "__not_visible"

PROMPTS: dict[str, dict[str, str]] = {
    "roof_type": {
        "Flat": "a building with a flat roof",
        "Gabled": "a building with a pitched gabled roof with a triangular ridge",
        "Hipped": "a building with a hipped or pyramidal roof with slopes on all sides",
        "Shed": "a building with a single-sloped shed roof",
        "Curved": "a building with a curved or wavy roof",
        "Green Roof": "a building with a green roof covered in plants or grass",
        "Vaulted/Domed": "a building with a dome or a vaulted roof",
        "Sawtooth": "a factory building with a sawtooth roof",
        NOT_VISIBLE: "the roof of the building is not visible in this photograph",
    },
    "facade_pattern": {
        "Grid": "a building facade with a regular rectangular grid of windows",
        "Louvered": "a building facade covered with louvers or slatted screens",
        "Solid/Mass": "a mostly solid windowless massive building facade",
        "Glazed Curtain": "a building with a full glass curtain wall facade",
        "Perforated": "a building facade formed by a perforated screen with many small openings",
        "Organic": "a building facade with flowing organic curved forms",
        "Layered": "a building facade with stacked layered horizontal bands",
        "Rhythmic Openings": "a building facade with a rhythmic pattern of window openings",
        NOT_VISIBLE: "the facade of the building is not clearly visible in this photograph",
    },
    "structural_system": {
        "Masonry": "a building built of brick or stone masonry walls",
        "Reinforced Concrete": "a building with exposed raw concrete structure",
        "Steel Frame": "a building with an exposed steel frame structure",
        "Timber Frame": "a building with an exposed wooden timber structure",
        "Shell/Membrane": "a tensile membrane or thin shell structure",
        "Earth": "a building with rammed earth walls",
        # 'Hybrid' has no visual proxy — exempt from contradiction logic
        NOT_VISIBLE: "the structural material of the building is not identifiable in this photograph",
    },
}

# structural families: a contradiction must cross family lines
STRUCT_FAMILY = {
    "Masonry": "masonry", "Earth": "masonry",
    "Reinforced Concrete": "concrete",
    "Steel Frame": "steel",
    "Timber Frame": "timber",
    "Shell/Membrane": "shell",
}

# SigLIP sigmoid probs are tiny in absolute terms (calibrated for exact caption
# matches) — measured on the veracity n150 known-bad set, all probs < 0.25.
# So the flag rule is RELATIVE: label must have far less support than the best
# other value (route a), or effectively zero support at all (route b).
DEFAULT_THRESHOLDS = {
    #        ratio  min_signal  t_nv    eps (route b)
    "roof_type": (0.15, 0.002, 0.30, 1e-4),
    "facade_pattern": (0.15, 0.002, 0.30, 1e-4),
    "structural_system": (0.15, 0.005, 0.25, None),  # route b off: too weak visually
}


def _check_vocab() -> None:
    for axis in AXES:
        vocab_vals = set(VOCAB_BY_AXIS[axis])
        prompt_vals = set(PROMPTS[axis]) - {NOT_VISIBLE}
        missing = vocab_vals - prompt_vals - ({"Hybrid"} if axis == "structural_system" else set())
        extra = prompt_vals - vocab_vals
        if missing or extra:
            raise SystemExit(f"prompt/vocab mismatch {axis}: missing={missing} extra={extra}")


def cmd_targets() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    conn = _connect()
    cur = conn.cursor()
    cur.execute(
        "SELECT canonical_bld_id, display_cover_url, roof_type, facade_pattern, "
        "structural_system FROM canonical_v2_buildings "
        "WHERE is_publishable AND display_cover_url IS NOT NULL "
        "AND (roof_type IS NOT NULL OR facade_pattern IS NOT NULL "
        "     OR structural_system IS NOT NULL) "
        "ORDER BY canonical_bld_id")
    n = 0
    with TARGETS.open("w", encoding="utf-8") as f:
        for cid, url, roof, facade, structural in cur.fetchall():
            f.write(json.dumps({
                "canonical_bld_id": cid, "url": url,
                "labels": {k: v for k, v in (("roof_type", roof),
                                             ("facade_pattern", facade),
                                             ("structural_system", structural))
                           if v is not None},
            }, ensure_ascii=False) + "\n")
            n += 1
    conn.close()
    print(f"wrote {TARGETS}: {n} targets")


def _load_targets() -> list[dict]:
    return [json.loads(l) for l in TARGETS.read_text(encoding="utf-8").splitlines() if l.strip()]


def _download_one(entry: dict, session) -> tuple[str, str]:
    from PIL import Image
    cid, url = entry["canonical_bld_id"], entry["url"]
    dest = CACHE / f"{cid}.img"
    if dest.exists() and dest.stat().st_size > 0:
        return cid, "cached"
    for attempt in range(3):
        try:
            r = session.get(url, timeout=30,
                            headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code in (429, 403, 503):
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            img = Image.open(BytesIO(r.content)).convert("RGB")
            img.thumbnail((800, 800))
            tmp = dest.with_suffix(".part")
            img.save(tmp, "JPEG", quality=85)
            tmp.replace(dest)
            return cid, "ok"
        except Exception as exc:  # noqa: BLE001
            if attempt == 2:
                return cid, f"error:{str(exc)[:80]}"
            time.sleep(2 * (attempt + 1))
    return cid, "error:retries"


def cmd_download(workers: int, max_new: int | None) -> None:
    import requests
    CACHE.mkdir(parents=True, exist_ok=True)
    targets = _load_targets()
    todo = [t for t in targets
            if not (CACHE / f"{t['canonical_bld_id']}.img").exists()]
    remaining = max(0, len(todo) - max_new) if max_new else 0
    if max_new:
        todo = todo[:max_new]
    print(f"downloading {len(todo)} covers ({len(targets) - len(todo) - remaining} cached, "
          f"{remaining} deferred)")
    counts: dict[str, int] = {}
    session = requests.Session()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(_download_one, t, session) for t in todo]
        for i, fut in enumerate(as_completed(futures), 1):
            _, status = fut.result()
            key = status.split(":", 1)[0]
            counts[key] = counts.get(key, 0) + 1
            if i % 500 == 0:
                print(f"  {i}/{len(todo)} {counts}")
    print(f"done: {counts}; deferred {remaining}")


def _read_done_scores() -> set[str]:
    done = set()
    if SCORES.exists():
        for line in SCORES.read_text(encoding="utf-8").splitlines():
            if line.strip():
                done.add(json.loads(line)["canonical_bld_id"])
    return done


def cmd_score(batch: int, max_new: int | None) -> None:
    import torch
    import torch.nn.functional as F
    from PIL import Image
    from transformers import AutoModel, AutoProcessor

    _check_vocab()
    targets = _load_targets()
    done = _read_done_scores()
    todo = [t for t in targets
            if t["canonical_bld_id"] not in done
            and (CACHE / f"{t['canonical_bld_id']}.img").exists()]
    remaining = max(0, len(todo) - max_new) if max_new else 0
    if max_new:
        todo = todo[:max_new]
    print(f"scoring {len(todo)} ({len(done)} done, {remaining} deferred)")
    if not todo:
        return

    model = AutoModel.from_pretrained("google/siglip-base-patch16-224")
    proc = AutoProcessor.from_pretrained("google/siglip-base-patch16-224")
    model.eval()

    def feat(x):
        return x if torch.is_tensor(x) else x.pooler_output

    # one flat prompt list; remember (axis, value) per index
    index: list[tuple[str, str]] = []
    texts: list[str] = []
    for axis in AXES:
        for value, prompt in PROMPTS[axis].items():
            index.append((axis, value))
            texts.append(prompt)
    with torch.no_grad():
        t = proc(text=texts, padding="max_length", return_tensors="pt")
        tf = F.normalize(feat(model.get_text_features(**t)), dim=-1)

    t0 = time.time()
    with SCORES.open("a", encoding="utf-8") as out:
        for i in range(0, len(todo), batch):
            chunk = todo[i:i + batch]
            imgs, kept = [], []
            for e in chunk:
                p = CACHE / f"{e['canonical_bld_id']}.img"
                try:
                    imgs.append(Image.open(p).convert("RGB"))
                    kept.append(e)
                except Exception as exc:  # noqa: BLE001
                    out.write(json.dumps({"canonical_bld_id": e["canonical_bld_id"],
                                          "error": str(exc)[:120]}) + "\n")
            if not imgs:
                continue
            with torch.no_grad():
                v = proc(images=imgs, return_tensors="pt")
                vf = F.normalize(feat(model.get_image_features(**v)), dim=-1)
                logits = vf @ tf.T * model.logit_scale.exp() + model.logit_bias
                probs = torch.sigmoid(logits)  # SigLIP: sigmoid head
            for e, pv in zip(kept, probs):
                rec: dict = {"canonical_bld_id": e["canonical_bld_id"], "probs": {}}
                for (axis, value), p in zip(index, pv):
                    rec["probs"].setdefault(axis, {})[value] = round(float(p), 5)
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if (i // batch) % 20 == 0:
                rate = (i + batch) / max(time.time() - t0, 1e-9)
                print(f"  {min(i + batch, len(todo))}/{len(todo)} ({rate:.1f}/s)")
    print("score chunk done")


def _flag_axis(axis: str, label: str, probs: dict[str, float],
               thresholds: dict) -> dict | None:
    ratio, min_signal, t_nv, eps = thresholds[axis]
    if label not in probs:  # e.g. structural 'Hybrid' — exempt
        return None
    p_label = probs[label]
    p_nv = probs.get(NOT_VISIBLE, 1.0)
    if p_nv >= t_nv:
        return None
    others = {v: p for v, p in probs.items() if v not in (label, NOT_VISIBLE)}
    if axis == "structural_system":
        fam = STRUCT_FAMILY.get(label)
        others = {v: p for v, p in others.items() if STRUCT_FAMILY.get(v) != fam}
    if not others:
        return None
    best_other, p_other = max(others.items(), key=lambda kv: kv[1])
    # route a: another value has real support and dwarfs the label
    if p_other > min_signal and p_label < ratio * p_other:
        return {"axis": axis, "label": label, "route": "contradiction",
                "p_label": p_label, "suggested": best_other,
                "p_other": p_other, "p_nv": p_nv}
    # route b: label has effectively zero visual support (weaker signal)
    if eps is not None and p_label < eps:
        return {"axis": axis, "label": label, "route": "no_support",
                "p_label": p_label, "suggested": best_other,
                "p_other": p_other, "p_nv": p_nv}
    return None


def cmd_flag(thresholds: dict) -> None:
    targets = {t["canonical_bld_id"]: t for t in _load_targets()}
    n_scored, flags = 0, []
    for line in SCORES.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if "probs" not in rec:
            continue
        n_scored += 1
        t = targets.get(rec["canonical_bld_id"])
        if not t:
            continue
        for axis, label in t["labels"].items():
            hit = _flag_axis(axis, label, rec["probs"].get(axis, {}), thresholds)
            if hit:
                flags.append({"canonical_bld_id": rec["canonical_bld_id"],
                              "url": t["url"], **hit})
    with FLAGS.open("w", encoding="utf-8") as f:
        for row in flags:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    by_axis: dict[str, int] = {}
    for row in flags:
        by_axis[row["axis"]] = by_axis.get(row["axis"], 0) + 1
    print(f"scored={n_scored} flagged={len(flags)} by_axis={by_axis} -> {FLAGS}")


def cmd_calibrate(pairs: list[tuple[str, str]]) -> None:
    scores = {}
    for line in SCORES.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            if "probs" in rec:
                scores[rec["canonical_bld_id"]] = rec["probs"]
    targets = {t["canonical_bld_id"]: t for t in _load_targets()}
    for cid, axis in pairs:
        probs = scores.get(cid, {}).get(axis)
        label = targets.get(cid, {}).get("labels", {}).get(axis)
        if not probs:
            print(f"{cid} {axis}: NOT SCORED (label={label})")
            continue
        ranked = sorted(probs.items(), key=lambda kv: -kv[1])[:4]
        print(f"{cid} {axis} label={label} p(label)={probs.get(label)} top={ranked}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--targets", action="store_true")
    ap.add_argument("--download", action="store_true")
    ap.add_argument("--score", action="store_true")
    ap.add_argument("--flag", action="store_true")
    ap.add_argument("--calibrate", help="comma list of cid:axis pairs")
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--max", type=int, default=None)
    ap.add_argument("--t", action="append", default=[],
                    help="axis:ratio:min_signal:t_nv:eps override (eps='off' to disable route b)")
    args = ap.parse_args()

    thresholds = dict(DEFAULT_THRESHOLDS)
    for spec in args.t:
        axis, ratio, sig, nv, eps = spec.split(":")
        thresholds[axis] = (float(ratio), float(sig), float(nv),
                            None if eps == "off" else float(eps))

    if args.targets:
        cmd_targets()
    if args.download:
        cmd_download(min(args.workers, 5), args.max)
    if args.score:
        cmd_score(args.batch, args.max)
    if args.flag:
        cmd_flag(thresholds)
    if args.calibrate:
        pairs = [tuple(p.split(":")) for p in args.calibrate.split(",")]
        cmd_calibrate(pairs)


if __name__ == "__main__":
    main()

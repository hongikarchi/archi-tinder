#!/usr/bin/env python3
"""Reconstruct data/canonical/r4_results.merged.jsonl from live Neon (READ-ONLY).

The original text/vision/merged R4 sidecars did not survive the Mac->Windows
migration. The loader overlays the merged sidecar at every upsert
(canonical_v2_upload_validator.map_row), so without this file a re-upsert would
NULL the four LLM axes on all rows. Neon's current axis state IS the deployed
merge result (no writes have touched these columns since the 2026-06-14
deploy), so a row-per-cid dump of the non-NULL axes round-trips exactly.

Writes entries in the exact load_merged format:
  {"canonical_bld_id": cid, <axis: value ...>, "sources": {axis: "neon_reconstruct_2026q3"}}

Usage:
  python tools/r4_sidecar_reconstruct.py            # refuse to overwrite
  python tools/r4_sidecar_reconstruct.py --force    # overwrite existing file
  python tools/r4_sidecar_reconstruct.py --verify   # full-table overlay parity check only
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.canonical_v2_neon_loader import _connect  # noqa: E402
from tools.r4_axis_merge import LLM_AXES, MERGED_SIDECAR, load_merged  # noqa: E402

SOURCE_TAG = "neon_reconstruct_2026q3"


def fetch_axis_rows() -> list[tuple]:
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT canonical_bld_id, scale, structural_system, roof_type, "
            "facade_pattern FROM canonical_v2_buildings ORDER BY canonical_bld_id"
        )
        rows = cur.fetchall()
        cur.close()
        return rows
    finally:
        conn.close()


def reconstruct(force: bool) -> None:
    if MERGED_SIDECAR.exists() and not force:
        raise SystemExit(f"{MERGED_SIDECAR} already exists; use --force to overwrite")
    rows = fetch_axis_rows()
    n_entries = 0
    tmp = MERGED_SIDECAR.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for cid, scale, structural, roof, facade in rows:
            values = {
                axis: v
                for axis, v in zip(LLM_AXES, (scale, structural, roof, facade))
                if v is not None
            }
            if not values:
                continue
            entry = {"canonical_bld_id": cid, **values,
                     "sources": {axis: SOURCE_TAG for axis in values}}
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            n_entries += 1
    tmp.replace(MERGED_SIDECAR)
    print(f"wrote {MERGED_SIDECAR}: {n_entries} entries (of {len(rows)} Neon rows)")


def verify() -> int:
    """Full-table check: loader overlay from the sidecar == Neon axis state."""
    merged = load_merged()
    rows = fetch_axis_rows()
    mismatches = 0
    for cid, scale, structural, roof, facade in rows:
        neon = dict(zip(LLM_AXES, (scale, structural, roof, facade)))
        entry = merged.get(cid, {})
        for axis in LLM_AXES:
            # loader semantics: r4.get(axis) or artifact-row value; the c27
            # artifact has no R4 columns, so overlay value is entry.get(axis)
            if entry.get(axis) != neon[axis]:
                mismatches += 1
                if mismatches <= 10:
                    print(f"MISMATCH {cid} {axis}: sidecar={entry.get(axis)!r} "
                          f"neon={neon[axis]!r}")
    extra = set(merged) - {r[0] for r in rows}
    if extra:
        print(f"WARN: {len(extra)} sidecar cids not in Neon")
    print(f"verify: {len(rows)} Neon rows x {len(LLM_AXES)} axes, "
          f"{len(merged)} sidecar entries, mismatches={mismatches}")
    return mismatches


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--verify", action="store_true",
                    help="only run the full parity check against Neon")
    args = ap.parse_args()
    if args.verify:
        sys.exit(1 if verify() else 0)
    reconstruct(force=args.force)
    sys.exit(1 if verify() else 0)


if __name__ == "__main__":
    main()

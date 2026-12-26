#!/usr/bin/env python3
"""fix2026q3 parity check (READ-ONLY): mapped artifact rows == live Neon.

Streams the loader's DEFAULT_INPUT artifact with ijson, maps sampled rows via
canonical_v2_upload_validator.map_row (+ the R4 merged sidecar overlay), and
compares the correction-relevant columns against Neon. Used at P0.4 (c27
baseline soundness) and again after the c28 bake (Phase 5 step 4e).

Usage: python tools/fix2026q3_parity_check.py [--n 500] [--seed fix2026q3] [--input PATH]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import ijson

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.canonical_v2_neon_loader import DEFAULT_INPUT, _connect  # noqa: E402
from tools.canonical_v2_upload_validator import map_row  # noqa: E402
from tools.r4_axis_merge import LLM_AXES, load_merged  # noqa: E402

COMPARE_COLS = [
    "typology_primary", "typology_primary_source", "typology_tags",
    "material_visual", "architectural_elements", "is_publishable",
    "publishability_reasons", "program", "display_cover_url",
    "era", *LLM_AXES,
]


def _norm(v):
    if isinstance(v, list):
        return sorted(str(x) for x in v)
    return v


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=500)
    ap.add_argument("--seed", default="fix2026q3")
    ap.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    args = ap.parse_args()

    conn = _connect()
    cur = conn.cursor()
    cur.execute(
        "SELECT canonical_bld_id FROM canonical_v2_buildings "
        "ORDER BY md5(canonical_bld_id || %s) LIMIT %s", (args.seed, args.n))
    sample = {r[0] for r in cur.fetchall()}

    overlay = load_merged()
    mapped: dict[str, dict] = {}
    with args.input.open("rb") as f:
        for row in ijson.items(f, "buildings.item"):
            cid = row.get("canonical_bld_id")
            if cid in sample:
                mapped[cid] = map_row(row, r4_overlay=overlay.get(cid))
                if len(mapped) == len(sample):
                    break

    missing = sample - set(mapped)
    if missing:
        print(f"FAIL: {len(missing)} sampled ids absent from artifact: "
              f"{sorted(missing)[:5]}")

    cur.execute(
        f"SELECT canonical_bld_id, {', '.join(COMPARE_COLS)} "
        f"FROM canonical_v2_buildings WHERE canonical_bld_id = ANY(%s)",
        (list(sample),))
    mismatches = 0
    for rec in cur.fetchall():
        cid, neon_vals = rec[0], rec[1:]
        m = mapped.get(cid)
        if not m:
            continue
        for col, nv in zip(COMPARE_COLS, neon_vals):
            if _norm(m.get(col)) != _norm(nv):
                mismatches += 1
                if mismatches <= 10:
                    print(f"MISMATCH {cid}.{col}: artifact={m.get(col)!r} neon={nv!r}")
    conn.close()
    print(f"parity: {len(mapped)}/{len(sample)} rows x {len(COMPARE_COLS)} cols, "
          f"mismatches={mismatches}")
    sys.exit(1 if (mismatches or missing) else 0)


if __name__ == "__main__":
    main()

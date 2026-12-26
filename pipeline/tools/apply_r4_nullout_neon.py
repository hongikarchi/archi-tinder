#!/usr/bin/env python3
"""fix2026q3 item 1: NULL-out R4 axis labels that contradict the display cover.
USER-GATED. Default = dry-run (txn + ROLLBACK). Live write needs BOTH --apply
and --confirm-db-write.

Input: data/canonical/r4_nullout_fix2026q3.jsonl
  {canonical_bld_id, axis, old_value, ...}  (axis in roof_type/facade_pattern/
  structural_system; every pair judged contradict + survived the refute pass)

Per (id, axis): SET <axis> = NULL, ONLY where the stored value still equals
old_value (guard). NULL is the schema's designed 'unresolved' state.

On live commit:
  1. reversal sidecar data/reports/fix2026q3/applied_r4_nullout_<date>.jsonl
  2. data/canonical/r4_results.merged.jsonl is rewritten with the NULLed axes
     REMOVED from their entries (atomic replace) — without this a re-upsert
     would resurrect the old labels via the loader overlay.
Verify sidecar parity afterwards: python tools/r4_sidecar_reconstruct.py --verify
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import psycopg2.extras  # noqa: E402
from tools.canonical_v2_neon_loader import _connect  # noqa: E402
from tools.r4_axis_merge import MERGED_SIDECAR  # noqa: E402

NULLOUT = ROOT / "data/canonical/r4_nullout_fix2026q3.jsonl"
AXES = ("roof_type", "facade_pattern", "structural_system")


def load_pairs(path: Path, limit: int | None) -> list[dict]:
    pairs, seen = [], set()
    for line in path.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        row = json.loads(line)
        cid, axis, old = row["canonical_bld_id"], row["axis"], row["old_value"]
        if axis not in AXES:
            raise SystemExit(f"{cid}: unexpected axis {axis!r}")
        if not old:
            raise SystemExit(f"{cid}:{axis}: old_value missing")
        key = (cid, axis)
        if key in seen:
            raise SystemExit(f"duplicate pair {key}")
        seen.add(key)
        pairs.append({"canonical_bld_id": cid, "axis": axis, "old_value": old})
    pairs.sort(key=lambda p: (p["canonical_bld_id"], p["axis"]))
    return pairs[:limit] if limit is not None else pairs


def edit_merged_sidecar(pairs: list[dict]) -> int:
    """Remove NULLed axes from the merged sidecar entries. Atomic replace."""
    drop: dict[str, set[str]] = {}
    for p in pairs:
        drop.setdefault(p["canonical_bld_id"], set()).add(p["axis"])
    n_edited = 0
    tmp = MERGED_SIDECAR.with_suffix(".jsonl.tmp")
    with MERGED_SIDECAR.open(encoding="utf-8") as src, \
            tmp.open("w", encoding="utf-8") as dst:
        for line in src:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            axes = drop.get(row.get("canonical_bld_id"))
            if axes:
                for axis in axes:
                    row.pop(axis, None)
                    (row.get("sources") or {}).pop(axis, None)
                n_edited += 1
            dst.write(json.dumps(row, ensure_ascii=False) + "\n")
    tmp.replace(MERGED_SIDECAR)
    return n_edited


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", default=str(NULLOUT))
    ap.add_argument("--limit", type=int, help="cap pairs (smoke ladder)")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--confirm-db-write", action="store_true")
    args = ap.parse_args()
    live = args.apply and args.confirm_db_write

    pairs = load_pairs(Path(args.input), args.limit)
    by_axis: dict[str, list[dict]] = {}
    for p in pairs:
        by_axis.setdefault(p["axis"], []).append(p)
    report = {"mode": "LIVE-COMMIT" if live else "dry-run(rollback)",
              "pairs": len(pairs),
              "by_axis": {a: len(v) for a, v in by_axis.items()}}
    if not pairs:
        print(json.dumps(report | {"note": "nothing to apply"}, indent=2))
        return 0

    conn = _connect()
    conn.autocommit = False
    try:
        qc_pass = True
        with conn.cursor() as cur:
            for axis, group in by_axis.items():
                values = [(p["canonical_bld_id"], p["old_value"]) for p in group]
                psycopg2.extras.execute_values(cur, f"""
                    UPDATE canonical_v2_buildings b SET {axis} = NULL
                    FROM (VALUES %s) AS v(id, oldv)
                    WHERE b.canonical_bld_id = v.id
                      AND b.{axis} IS NOT DISTINCT FROM v.oldv
                """, values, template="(%s, %s)", page_size=len(values) + 1)
                report[f"rows_affected_{axis}"] = cur.rowcount
                ids = [p["canonical_bld_id"] for p in group]
                cur.execute(f"SELECT count(*) FROM canonical_v2_buildings "
                            f"WHERE canonical_bld_id = ANY(%s) AND {axis} IS NOT NULL",
                            (ids,))
                still = cur.fetchone()[0]
                report[f"still_nonnull_{axis}"] = still
                if still:
                    qc_pass = False
        report["qc_in_txn"] = "PASS" if qc_pass else "FAIL"

        if live and not qc_pass:
            conn.rollback()
            report["committed"] = False
            report["note"] = "QC FAIL — rolled back despite --apply"
            print(json.dumps(report, indent=2))
            return 1

        if live:
            conn.commit()
            report["committed"] = True
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            sidecar = ROOT / f"data/reports/fix2026q3/applied_r4_nullout_{stamp}.jsonl"
            with sidecar.open("w", encoding="utf-8") as f:
                for p in pairs:
                    f.write(json.dumps(p, ensure_ascii=False) + "\n")
            report["reversal_sidecar"] = str(sidecar)
            report["merged_sidecar_entries_edited"] = edit_merged_sidecar(pairs)
        else:
            conn.rollback()
            report["committed"] = False
    finally:
        conn.close()
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

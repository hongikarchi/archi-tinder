#!/usr/bin/env python3
"""fix2026q3 item 2: apply material_visual noise pass 2 to Neon. USER-GATED.
Default = dry-run (txn + ROLLBACK). Live write needs BOTH --apply and
--confirm-db-write.

Input: data/reports/fix2026q3/material_corrections_pass2.json — array of
  {canonical_bld_id, old_mv, new_mv, add_elem, old_elements}
built from the dual-judged M/E/N term classification. new_mv is the filtered
order-preserved list; rows that emptied carry ['unspecified'] (user decision —
row stays publishable). add_elem = element-vocab values salvaged from E terms.

Guard: material_visual must still equal old_mv. architectural_elements gets a
set-union with add_elem (F3 precedent). In-txn QC: no publishable row may end
with empty/NULL material_visual; every targeted row must hold new_mv.
Reversal sidecar on live commit.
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

CORRECTIONS = ROOT / "data/reports/fix2026q3/material_corrections_pass2.json"


def load_rows(path: Path, limit: int | None) -> list[dict]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    seen = set()
    for r in rows:
        cid = r["canonical_bld_id"]
        if cid in seen:
            raise SystemExit(f"duplicate {cid}")
        seen.add(cid)
        if not isinstance(r["new_mv"], list) or not r["new_mv"]:
            raise SystemExit(f"{cid}: new_mv must be a non-empty list")
        if not isinstance(r.get("add_elem", []), list):
            raise SystemExit(f"{cid}: add_elem must be a list")
    rows.sort(key=lambda r: r["canonical_bld_id"])
    return rows[:limit] if limit is not None else rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", default=str(CORRECTIONS))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--confirm-db-write", action="store_true")
    args = ap.parse_args()
    live = args.apply and args.confirm_db_write

    rows = load_rows(Path(args.input), args.limit)
    report = {"mode": "LIVE-COMMIT" if live else "dry-run(rollback)",
              "rows": len(rows),
              "rows_to_unspecified": sum(1 for r in rows
                                         if r["new_mv"] == ["unspecified"])}
    if not rows:
        print(json.dumps(report | {"note": "nothing to apply"}, indent=2))
        return 0

    values = [(r["canonical_bld_id"], r["old_mv"], r["new_mv"],
               r.get("add_elem") or []) for r in rows]
    conn = _connect()
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            psycopg2.extras.execute_values(cur, """
                UPDATE canonical_v2_buildings b SET
                    material_visual = v.new_mv,
                    architectural_elements = (
                        SELECT COALESCE(array_agg(DISTINCT e ORDER BY e), '{}')
                        FROM unnest(COALESCE(b.architectural_elements, '{}')
                                    || v.add_elem) AS e)
                FROM (VALUES %s) AS v(id, old_mv, new_mv, add_elem)
                WHERE b.canonical_bld_id = v.id
                  AND b.material_visual IS NOT DISTINCT FROM v.old_mv::text[]
            """, values, template="(%s, %s::text[], %s::text[], %s::text[])",
                page_size=1000)
            report["rows_affected"] = cur.rowcount

            ids = [r["canonical_bld_id"] for r in rows]
            want = {r["canonical_bld_id"]: r["new_mv"] for r in rows}
            cur.execute("SELECT canonical_bld_id, material_visual "
                        "FROM canonical_v2_buildings WHERE canonical_bld_id = ANY(%s)",
                        (ids,))
            got = dict(cur.fetchall())
            stale = sorted(cid for cid, mv in got.items() if mv != want[cid])
            report["ids_stale_guard_blocked"] = stale[:10]
            report["n_stale"] = len(stale)
            cur.execute("SELECT count(*) FROM canonical_v2_buildings "
                        "WHERE is_publishable AND (material_visual IS NULL "
                        "OR cardinality(material_visual) = 0)")
            report["publishable_empty_material_after"] = cur.fetchone()[0]
            qc_pass = (not stale
                       and report["publishable_empty_material_after"] == 0)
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
            sidecar = ROOT / f"data/reports/fix2026q3/applied_material_pass2_{stamp}.jsonl"
            with sidecar.open("w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
            report["reversal_sidecar"] = str(sidecar)
        else:
            conn.rollback()
            report["committed"] = False
    finally:
        conn.close()
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""fix2026q3 item 3: unpublish confirmed non-building rows. USER-GATED.
Default = dry-run (txn + ROLLBACK). Live write needs BOTH --apply and
--confirm-db-write.

Input: data/reports/fix2026q3/junk_unpublish.jsonl — rows judged not_building
by the LLM judge AND surviving the refute pass. Action per row (precedent:
strip_material_noise_neon.py architect_unknown bundle):
  is_publishable := false
  publishability_reasons := reasons + 'non_building'   (if absent)
Guard: row must still be publishable. Reversal sidecar on live commit
(restore = is_publishable=true + remove the reason).
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.canonical_v2_neon_loader import _connect  # noqa: E402

UNPUBLISH = ROOT / "data/reports/fix2026q3/junk_unpublish.jsonl"
REASON = "non_building"


def load_ids(path: Path, limit: int | None) -> list[str]:
    ids = []
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line.strip():
            ids.append(json.loads(line)["canonical_bld_id"])
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate ids in unpublish set")
    ids.sort()
    return ids[:limit] if limit is not None else ids


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", default=str(UNPUBLISH))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--confirm-db-write", action="store_true")
    args = ap.parse_args()
    live = args.apply and args.confirm_db_write

    ids = load_ids(Path(args.input), args.limit)
    report = {"mode": "LIVE-COMMIT" if live else "dry-run(rollback)",
              "rows": len(ids)}
    if not ids:
        print(json.dumps(report | {"note": "nothing to apply"}, indent=2))
        return 0

    conn = _connect()
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM canonical_v2_buildings "
                        "WHERE is_publishable")
            before = cur.fetchone()[0]
            cur.execute("""
                UPDATE canonical_v2_buildings SET
                    is_publishable = false,
                    publishability_reasons = CASE
                        WHEN %(reason)s = ANY(COALESCE(publishability_reasons, '{}'))
                        THEN publishability_reasons
                        ELSE COALESCE(publishability_reasons, '{}') || %(reason)s
                    END
                WHERE canonical_bld_id = ANY(%(ids)s) AND is_publishable
            """, {"ids": ids, "reason": REASON})
            report["rows_affected"] = cur.rowcount
            cur.execute("SELECT count(*) FROM canonical_v2_buildings "
                        "WHERE is_publishable")
            after = cur.fetchone()[0]
            report["publishable_before"] = before
            report["publishable_after"] = after
            cur.execute("SELECT count(*) FROM canonical_v2_buildings "
                        "WHERE canonical_bld_id = ANY(%s) AND is_publishable",
                        (ids,))
            still_pub = cur.fetchone()[0]
            report["targets_still_publishable"] = still_pub
            qc_pass = (still_pub == 0
                       and before - after == report["rows_affected"])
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
            sidecar = ROOT / f"data/reports/fix2026q3/applied_junk_unpublish_{stamp}.jsonl"
            with sidecar.open("w", encoding="utf-8") as f:
                for cid in ids:
                    f.write(json.dumps({"canonical_bld_id": cid,
                                        "was_publishable": True,
                                        "reason_added": REASON}) + "\n")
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

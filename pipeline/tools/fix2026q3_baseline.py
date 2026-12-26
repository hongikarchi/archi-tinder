#!/usr/bin/env python3
"""fix2026q3 P0.3: baseline snapshot of live Neon state (READ-ONLY).

Writes data/reports/fix2026q3/baseline.json — the before-state every later
phase (gate report, post-verify) diffs against.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.canonical_v2_neon_loader import _connect  # noqa: E402
from tools.r4_axis_merge import R4_AXES  # noqa: E402

OUT = ROOT / "data/reports/fix2026q3/baseline.json"


def main() -> None:
    conn = _connect()
    cur = conn.cursor()
    b: dict = {"captured_at": datetime.now(timezone.utc).isoformat()}

    cur.execute("SELECT count(*), count(*) FILTER (WHERE is_publishable) "
                "FROM canonical_v2_buildings")
    b["buildings_total"], b["buildings_publishable"] = cur.fetchone()

    for axis in R4_AXES:
        cur.execute(f"SELECT count({axis}) FROM canonical_v2_buildings "
                    f"WHERE is_publishable")
        b[f"r4_nonnull_publishable_{axis}"] = cur.fetchone()[0]

    cur.execute("SELECT count(DISTINCT t) FROM canonical_v2_buildings, "
                "unnest(material_visual) AS t WHERE is_publishable")
    b["material_distinct_terms_publishable"] = cur.fetchone()[0]

    cur.execute("SELECT count(*), count(*) FILTER (WHERE is_recommendable) "
                "FROM canonical_v2_architects")
    b["architects_total"], b["architects_recommendable"] = cur.fetchone()

    for t in ("canonical_v2_tag_stats", "canonical_v2_tag_centroids",
              "canonical_v2_tag_vocabulary"):
        cur.execute(f"SELECT count(*) FROM {t}")
        b[f"rows_{t}"] = cur.fetchone()[0]

    cur.execute("SELECT DISTINCT corpus_version FROM canonical_v2_tag_stats")
    b["corpus_version"] = [r[0] for r in cur.fetchall()]

    conn.close()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(b, indent=2), encoding="utf-8")
    print(json.dumps(b, indent=2))


if __name__ == "__main__":
    main()

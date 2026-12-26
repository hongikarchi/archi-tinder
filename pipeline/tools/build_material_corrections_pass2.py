#!/usr/bin/env python3
"""fix2026q3 item 2 step 2D: build row-level material corrections from the
dual-judged M/E/N term verdicts. READ-ONLY vs Neon.

Reads:
  data/reports/fix2026q3/material_verdicts/chunk_*.json   (first-pass verdicts)
  data/reports/fix2026q3/material_verdicts_final.json     (post dual-judge
      overrides: {term: {cls, element?}} — takes precedence when present)
Writes:
  data/reports/fix2026q3/material_corrections_pass2.json  (apply tool input)

Rules:
  N term  -> removed from material_visual
  E term  -> removed from material_visual, its vocab element added to
             architectural_elements
  M term  -> kept
  'unspecified' is always kept (F3 placeholder), regardless of verdicts.
  Rows whose material_visual empties -> ['unspecified'] (stay publishable).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.vocab import ARCHITECTURAL_ELEMENT  # noqa: E402
from tools.canonical_v2_neon_loader import _connect  # noqa: E402

VDIR = ROOT / "data/reports/fix2026q3/material_verdicts"
FINAL = ROOT / "data/reports/fix2026q3/material_verdicts_final.json"
OUT = ROOT / "data/reports/fix2026q3/material_corrections_pass2.json"


def load_verdicts() -> dict[str, dict]:
    verdicts: dict[str, dict] = {}
    for path in sorted(VDIR.glob("chunk_*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for v in data["verdicts"]:
            verdicts[v["term"]] = v
    if FINAL.exists():
        for term, v in json.loads(FINAL.read_text(encoding="utf-8")).items():
            verdicts[term] = {"term": term, **v}
    # safety: the F3 placeholder must never be stripped
    verdicts["unspecified"] = {"term": "unspecified", "cls": "M"}
    bad_elem = [t for t, v in verdicts.items()
                if v["cls"] == "E"
                and v.get("element") not in ARCHITECTURAL_ELEMENT]
    for t in bad_elem:  # E without a valid vocab element degrades to N
        verdicts[t] = {"term": t, "cls": "N", "element": None,
                       "note": "invalid element -> treated as noise"}
    if bad_elem:
        print(f"WARN: {len(bad_elem)} E verdicts had invalid element -> N: "
              f"{bad_elem[:8]}")
    return verdicts


def main() -> None:
    verdicts = load_verdicts()
    strip = {t for t, v in verdicts.items() if v["cls"] in ("E", "N")}
    elem_of = {t: v["element"] for t, v in verdicts.items()
               if v["cls"] == "E" and v.get("element")}
    print(f"terms: {len(verdicts)} (strip {len(strip)}, "
          f"of which salvage-to-element {len(elem_of)})")

    conn = _connect()
    cur = conn.cursor()
    cur.execute("SELECT canonical_bld_id, material_visual, architectural_elements "
                "FROM canonical_v2_buildings "
                "WHERE material_visual && %s::text[]", (sorted(strip),))
    corrections = []
    n_unspec = 0
    for cid, old_mv, old_elements in cur.fetchall():
        new_mv = [t for t in old_mv if t not in strip]
        add_elem = sorted({elem_of[t] for t in old_mv if t in elem_of})
        if not new_mv:
            new_mv = ["unspecified"]
            n_unspec += 1
        if new_mv == old_mv and not add_elem:
            continue
        corrections.append({
            "canonical_bld_id": cid, "old_mv": old_mv, "new_mv": new_mv,
            "add_elem": add_elem, "old_elements": old_elements or [],
        })
    conn.close()
    corrections.sort(key=lambda r: r["canonical_bld_id"])
    OUT.write_text(json.dumps(corrections, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(f"rows: {len(corrections)} (emptied->unspecified {n_unspec}) -> {OUT}")


if __name__ == "__main__":
    main()

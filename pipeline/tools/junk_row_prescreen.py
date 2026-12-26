#!/usr/bin/env python3
"""fix2026q3 item 3: junk-row prescreen (READ-ONLY vs Neon).

Scores every publishable canonical_v2_buildings row for "might not be a
building" suspicion. Suspects go to an in-session LLM judge; this script never
decides anything by itself. Signals (union, each recorded):

  name_verb        reality_filter article/verb pattern on name
  name_event       reality_filter event/award keyword on name
  name_interview   reality_filter interview keyword on name
  product_lexicon  product/furniture/lighting design terms in name or description
  exhibition_lex   exhibition/curation terms in name or description
  meta_absent      no year AND no city AND T3 AND single-source
  source_category  source taxonomy contains product/exhibition-ish values

Output: data/reports/fix2026q3/junk_suspects.jsonl
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from canonical.reality_filter import (  # noqa: E402
    _ARTICLE_VERB_RE, _INTERVIEW_KEYWORDS_RE, _NON_BUILDING_KEYWORDS_RE,
)
from tools.canonical_v2_neon_loader import _connect  # noqa: E402

OUT = ROOT / "data/reports/fix2026q3/junk_suspects.jsonl"

PRODUCT_RE = re.compile(
    r"\b(lamp|pendant|luminaire|chandelier|sconce|chair|armchair|stool|sofa|"
    r"table lamp|vase|jewelry|jewellery|chocolate|tableware|cutlery|packaging|"
    r"perfume|fragrance|watch|handbag|footwear|sneaker|furniture collection|"
    r"lighting collection|product design|product line|carpet|rug collection|"
    r"door handle|faucet|tile collection|wallpaper|lighting object|"
    r"design object|light fixture)\b", re.IGNORECASE)

EXHIBITION_RE = re.compile(
    r"\b(biennale|biennial|triennale|exhibition design|art installation|"
    r"curatorial|curated by|venice architecture|documenta|art basel|"
    r"design week|salone del mobile|fuorisalone|expo pavilion theme|"
    r"scenography|stage design|set design|maison\s*&\s*objet)\b", re.IGNORECASE)

SOURCE_CAT_RE = re.compile(
    r"product|furniture|lamps?\b|lighting[-_ ]design|industrial[-_ ]design|"
    r"exhibition|installation|graphic|editorial|interview|award", re.IGNORECASE)


def main() -> None:
    conn = _connect()
    cur = conn.cursor()
    cur.execute(
        "SELECT canonical_bld_id, name, visual_description, project_year, "
        "location_city, confidence_tier, n_sources, source_categories, "
        "program, typology_primary, display_cover_url "
        "FROM canonical_v2_buildings WHERE is_publishable "
        "ORDER BY canonical_bld_id")
    n_rows, n_suspects = 0, 0
    counts: dict[str, int] = {}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8") as f:
        for (cid, name, desc, year, city, tier, n_sources, cats, program,
             typology, cover) in cur.fetchall():
            n_rows += 1
            name = name or ""
            desc = desc or ""
            cats_text = json.dumps(cats or {}, ensure_ascii=False)
            signals = []
            if _ARTICLE_VERB_RE.search(name):
                signals.append("name_verb")
            if _NON_BUILDING_KEYWORDS_RE.search(name):
                signals.append("name_event")
            if _INTERVIEW_KEYWORDS_RE.search(name):
                signals.append("name_interview")
            if PRODUCT_RE.search(name) or PRODUCT_RE.search(desc[:600]):
                signals.append("product_lexicon")
            if EXHIBITION_RE.search(name) or EXHIBITION_RE.search(desc[:600]):
                signals.append("exhibition_lex")
            if year is None and not city and tier == "T3" and n_sources == 1:
                signals.append("meta_absent")
            if SOURCE_CAT_RE.search(cats_text):
                signals.append("source_category")
            if not signals:
                continue
            n_suspects += 1
            for s in signals:
                counts[s] = counts.get(s, 0) + 1
            f.write(json.dumps({
                "canonical_bld_id": cid, "name": name, "signals": signals,
                "program": program, "typology_primary": typology,
                "project_year": year, "confidence_tier": tier,
                "n_sources": n_sources, "display_cover_url": cover,
                "visual_description": desc[:400],
            }, ensure_ascii=False) + "\n")
    conn.close()
    print(f"rows={n_rows} suspects={n_suspects} signals={counts} -> {OUT}")


if __name__ == "__main__":
    main()

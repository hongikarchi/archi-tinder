"""S4 cover selection: slot rules, the codex choice that is copied, and the independent checker."""
import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import vnext_s4_covers as s4  # noqa: E402
import vnext_s4_covers_validate as check  # noqa: E402

PHOTO = {"in_scope": True, "medium": "photograph", "spatial_context": "exterior", "framing_scale": "overall",
         "camera_angle": "eye_level", "project_state": "visibly_finished", "project_legibility": "high",
         "drawing_kind": "not_applicable"}


def image(idx, p=0.9, wh=(2000, 1500), **labels):
    """P gives every label of this image probability p."""
    lab = PHOTO | labels
    P = {h: {lab[h]: p} for h in ("medium", "spatial_context", "framing_scale", "camera_angle")}
    return {"canonical_bld_id": "bld_1", "img_idx": idx, "image_asset_id": f"a{idx}", "status": "ok", "labels": lab,
            "P": P, "orig_wh": list(wh), "sort_order": idx}


def cover(pick=None, tier=None, ranked=()):
    return {"canonical_bld_id": "bld_1", "default_cover_idx": pick, "default_tier": tier, "ranked_idx": list(ranked)}


def build(images, cov, codex=None):
    return {r["slot"]: r for r in s4.building_rows("bld_1", images, codex or {}, cov)}


def test_always_six_slots_and_empty_ones_ask_for_review():
    rows = build([image(1)], cover(1, 1, [1]))
    assert list(rows) == check.ORDER
    assert rows["interior"]["selected_img_idx"] is None and rows["interior"]["review_required"]
    assert not rows["exterior"]["review_required"]


def test_rendering_and_out_of_scope_never_fill_a_photo_slot():
    rows = build([image(1, medium="rendering"), image(2, in_scope=False)], cover(1, 4, [1]))
    assert all(rows[s]["selected_img_idx"] is None for s in s4.SLOTS)
    assert rows["default"]["selected_img_idx"] == 1 and rows["default"]["default_tier"] == 4


def test_ground_view_beats_a_better_scored_aerial_in_exterior():
    rows = build([image(1, p=0.99, camera_angle="aerial_oblique"), image(2, p=0.6)], cover())
    assert rows["exterior"]["selected_img_idx"] == 2 and rows["exterior"]["margin"] is None
    assert rows["aerial"]["selected_img_idx"] == 1


def test_codex_comparison_goes_before_the_score_but_not_for_details():
    rows = build([image(1, p=0.99), image(2, p=0.6)], cover(2, 1, [2]))
    assert (rows["exterior"]["selected_img_idx"], rows["exterior"]["decision_method"]) == (2, "comparative_vision")
    d = {"framing_scale": "element_detail"}
    rows = build([image(1, p=0.99, **d), image(2, p=0.6, **d)], cover(2, 2, [2]))
    assert (rows["detail"]["selected_img_idx"], rows["detail"]["decision_method"]) == (1, "deterministic")


def test_close_margin_only_when_the_first_two_are_close():
    assert build([image(1, p=0.99), image(2, p=0.985)], cover())["exterior"]["close_margin"]
    assert not build([image(1, p=0.99), image(2, p=0.6)], cover())["exterior"]["close_margin"]


def test_small_unreadable_or_unfinished_pictures_lose():
    for worse in ({"wh": (400, 300)}, {"project_legibility": "low"}, {"project_state": "construction_visible"}):
        assert build([image(1, **worse), image(2)], cover())["exterior"]["selected_img_idx"] == 2


def test_codex_label_replaces_the_local_one():
    rows = build([image(1)], cover(1, 3, [1]), {1: PHOTO | {"spatial_context": "interior"}})
    assert rows["exterior"]["selected_img_idx"] is None and rows["interior"]["selected_img_idx"] == 1
    assert rows["default"]["review_reasons"] == []


def test_default_is_copied_and_a_better_tier_left_out_is_flagged():
    rows = build([image(1), image(2, spatial_context="interior")], cover(2, 3, [2]))
    assert rows["default"]["selected_img_idx"] == 2 and rows["default"]["review_reasons"] == ["tier_downgrade"]
    assert build([image(1)], cover())["default"]["review_reasons"] == ["no_default"]


def test_failed_image_is_not_a_candidate_and_cannot_be_the_default():
    bad = image(1) | {"status": "failed"}
    assert build([bad, image(2)], cover())["exterior"]["n_eligible"] == 1
    with pytest.raises(ValueError):
        build([bad, image(2)], cover(1, 1, [1]))


def test_checker_accepts_the_builder_and_catches_changes():
    images = [image(1), image(2, p=0.6), image(3, medium="drawing")]
    cov = cover(1, 1, [1])
    rows = s4.building_rows("bld_1", images, {}, cov)
    assert check.check_building(rows, images, {}, cov) == []
    broken = copy.deepcopy(rows)
    broken[0].update(selected_img_idx=2, selected_image_asset_id="a2")
    assert "default_changed" in check.check_building(broken, images, {}, cov)
    broken = copy.deepcopy(rows)
    broken[1].update(selected_img_idx=3, selected_image_asset_id="a3")
    assert "not_first_candidate" in check.check_building(broken, images, {}, cov)
    broken = copy.deepcopy(rows)
    broken[3]["candidates"][0]["img_idx"] = 1
    assert "candidates" in check.check_building(broken, images, {}, cov)


def test_part_that_changed_since_the_checkpoint_is_refused(tmp_path):
    p = tmp_path / "preds.jsonl"
    p.write_text(json.dumps(image(1)) + "\n", encoding="utf-8")
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    assert s4.run_part((str(p), sha, ["bld_1"], {}, {"bld_1": cover(1, 1, [1])}))[0][0] == "bld_1"
    with pytest.raises(ValueError):
        s4.run_part((str(p), "0" * 64, ["bld_1"], {}, {"bld_1": cover(1, 1, [1])}))

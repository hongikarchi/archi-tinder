import json

import pytest

from tools import vnext_wp3_cover_v11_local as L

NA = "not_applicable"


def lab(**kw):
    r = {"in_scope": True, "reject_reason": "none", "medium": "photograph", "spatial_context": "exterior",
         "framing_scale": "overall", "camera_angle": "eye_level", "drawing_kind": NA,
         "project_state": "visibly_finished", "project_legibility": "high"}
    r.update(kw)
    return r


def view_na(**kw):
    return lab(spatial_context=NA, framing_scale=NA, camera_angle=NA, project_state=NA, **kw)


def test_tier_ladder():
    assert L.tier_v11(lab()) == (1, 0)
    assert L.tier_v11(lab(camera_angle="unknown")) == (1, 0)
    assert L.tier_v11(lab(camera_angle="aerial_oblique")) == (1, 1)
    assert L.tier_v11(lab(project_state="construction_visible")) == (1, 0)
    assert L.tier_v11(lab(framing_scale="site_context")) == (2, 0)
    assert L.tier_v11(lab(framing_scale="element_detail")) == (2, 0)
    assert L.tier_v11(lab(framing_scale="material_detail")) is None
    assert L.tier_v11(lab(spatial_context="interior")) == (3, 0)
    assert L.tier_v11(lab(spatial_context="threshold")) == (3, 0)
    assert L.tier_v11(lab(spatial_context="interior", framing_scale="element_detail")) is None
    assert L.tier_v11(lab(medium="rendering", drawing_kind="perspective", project_state=NA)) == (4, 0)
    assert L.tier_v11(lab(medium="rendering", spatial_context="interior", drawing_kind="perspective")) == (4, 1)
    assert L.tier_v11(lab(medium="rendering", framing_scale="element_detail")) is None
    assert L.tier_v11(view_na(medium="physical_model")) == (5, 0)
    assert L.tier_v11(view_na(medium="drawing", drawing_kind="axonometric")) == (6, 0)
    assert L.tier_v11(view_na(medium="drawing", drawing_kind="plan")) == (6, 1)
    assert L.tier_v11(view_na(medium="mixed")) is None
    assert L.tier_v11(lab(in_scope=False)) is None
    assert L.tier_v11(None) is None


def P(ext=0.9, ov=0.9):
    return {"scope": {"true": 1.0}, "medium": {"photograph": 1.0}, "spatial_context": {"exterior": ext},
            "framing_scale": {"overall": ov}, "project_state": {"visibly_finished": 1.0}}


def test_rank_order_tier_sub_score_idx():
    recs = [
        {"idx": 1, "labels": lab(spatial_context="interior"), "P": P()},
        {"idx": 2, "labels": lab(camera_angle="aerial_oblique"), "P": P(0.99, 0.99)},
        {"idx": 3, "labels": lab(), "P": P(0.5, 0.5)},
        {"idx": 4, "labels": lab(), "P": P(0.9, 0.9)},
        {"idx": 5, "labels": lab(in_scope=False), "P": {"scope": {"true": 0.1}}},
        {"idx": 6, "labels": lab(), "P": P(0.9, 0.9)},  # tie with 4 -> idx
        {"idx": 7, "labels": view_na(medium="drawing", drawing_kind="plan"), "P": {}},
    ]
    r = L.rank_building(recs)
    assert [x["idx"] for x in r] == [4, 6, 3, 2, 1, 7, 5]
    assert L.top_k(r, 3) == [4, 6, 3]
    assert r[-1]["tier"] is None


def gold_labels():
    # bld X: 10 interior overall, 11 interior detail, 12 drawing, 13 out of scope
    return [dict(lab(spatial_context="interior"), idx=10), dict(lab(spatial_context="interior",
            framing_scale="element_detail"), idx=11), dict(view_na(medium="drawing", drawing_kind="plan"), idx=12),
            dict(lab(in_scope=False), idx=13)]


def test_gold_building_groups():
    gb = L.gold_building("X", gold_labels(), {"acceptable_default_idx": []})
    assert gb["group"] == "ex_null" and gb["gold_best_tier"] == 3 and gb["target_idx"] == [10]
    gc = L.gold_building("Y", [dict(lab(), idx=1), dict(lab(framing_scale="site_context"), idx=2)],
                         {"acceptable_default_idx": [2, 1]})
    assert gc["group"] == "covered" and gc["target_idx"] == [1, 2] and gc["gold_best_tier"] == 1
    gn = L.gold_building("Z", [dict(lab(in_scope=False), idx=5)], {"acceptable_default_idx": []})
    assert gn["gold_best_tier"] is None and gn["target_idx"] == []


def test_score_pick_ex_null():
    gb = L.gold_building("X", gold_labels(), {"acceptable_default_idx": []})
    assert L.score_pick(10, gb) | {} == {"pick": 10, "correct": True, "critical": False, "pick_gold_tier": 3,
                                          "miss": None}
    assert L.score_pick(12, gb)["critical"]          # drawing (6) while interior (3) exists
    assert L.score_pick(11, gb)["critical"]          # untiered
    assert L.score_pick(13, gb)["critical"]          # out of scope
    s = L.score_pick(None, gb)
    assert not s["correct"] and not s["critical"] and s["miss"] == "null_when_tier_available"
    assert not L.score_pick(10, gb, {"verdict": {"10": "reject"}})["correct"]
    # judge corrects the tier of a pick
    assert not L.score_pick(12, gb, {"tier": {"12": 3}})["critical"]
    gn = L.gold_building("Z", [dict(lab(in_scope=False), idx=5)], {"acceptable_default_idx": []})
    assert L.score_pick(None, gn)["correct"]
    assert L.score_pick(5, gn)["critical"]


def test_score_pick_covered():
    labs = [dict(lab(), idx=1), dict(lab(framing_scale="site_context"), idx=2), dict(lab(), idx=3),
            dict(lab(spatial_context="interior"), idx=4)]
    gb = L.gold_building("Y", labs, {"acceptable_default_idx": [1, 2]})
    assert L.score_pick(2, gb)["correct"] and not L.score_pick(2, gb)["critical"]  # tier 2 but in set
    s3 = L.score_pick(3, gb)
    assert not s3["correct"] and not s3["critical"] and s3["miss"] == "not_acceptable"
    assert L.score_pick(3, gb, {"verdict": {3: "accept"}})["correct"]
    assert L.score_pick(4, gb)["critical"]
    assert not L.score_pick(1, gb, {"verdict": {1: "reject"}})["correct"]


def test_score_arm():
    labs = [dict(lab(), idx=1), dict(lab(spatial_context="interior"), idx=2)]
    gold = {"A": L.gold_building("A", labs, {"acceptable_default_idx": [1]}),
            "B": L.gold_building("B", [dict(lab(spatial_context="interior"), idx=9)], {"acceptable_default_idx": []})}
    recs = {"A": {"status": "ok", "ranked_idx": [2, 1]}, "B": {"status": "failed"}}
    s = L.score_arm(recs, gold)
    assert (s["top1"], s["top3"], s["critical"]) == (0, 1, 1)
    assert s["per_building"]["B"]["top1"]["miss"] == "null_when_tier_available"


def test_write_noclobber(tmp_path):
    p = tmp_path / "a.json"
    assert L.write_noclobber(p, "x") == "written"
    assert L.write_noclobber(p, "x") == "unchanged"
    with pytest.raises(SystemExit):
        L.write_noclobber(p, "y")
    assert json.loads(L.dumps({"a": 1})) == {"a": 1}

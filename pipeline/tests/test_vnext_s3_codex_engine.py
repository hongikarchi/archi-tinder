from tools import vnext_s3_codex_engine as ce

NA = "not_applicable"


def _photo(**kw):
    r = {"idx": 1, "in_scope": True, "reject_reason": "none", "medium": "photograph",
         "spatial_context": "exterior", "framing_scale": "overall", "camera_angle": "eye_level",
         "drawing_kind": NA, "project_state": "visibly_finished", "project_legibility": "high"}
    r.update(kw)
    return r


def test_valid_rows():
    assert ce.validate_row(_photo()) == []
    assert ce.validate_row(_photo(camera_angle="unknown")) == []
    assert ce.validate_row(_photo(medium="drawing", spatial_context=NA, framing_scale=NA, camera_angle=NA,
                                  drawing_kind="plan", project_state=NA)) == []
    assert ce.validate_row(_photo(medium="rendering", drawing_kind="perspective", project_state=NA)) == []
    assert ce.validate_row(_photo(in_scope=False, reject_reason="people_or_event", spatial_context=NA,
                                  framing_scale=NA, camera_angle=NA, project_state=NA,
                                  project_legibility="none")) == []


def test_invalid_rows():
    assert ce.validate_row(_photo(project_legibility="medium"))  # v1.4: medium not emitted
    assert ce.validate_row(_photo(drawing_kind="plan"))
    assert ce.validate_row(_photo(camera_angle=NA))
    assert ce.validate_row(_photo(spatial_context="interior", camera_angle="aerial_oblique"))
    assert ce.validate_row(_photo(in_scope=False, reject_reason="none"))
    assert ce.validate_row(_photo(in_scope=True, reject_reason="other"))
    assert ce.validate_row(_photo(medium="physical_model", drawing_kind=NA, project_state=NA))  # view axes set
    assert ce.validate_row({"idx": 1})


def test_cover_validation():
    assert ce.validate_cover({"ranked": [2, 1], "acceptable": [1, 2, 3]}, 3) == []
    assert ce.validate_cover({"ranked": [], "acceptable": []}, 3) == []
    assert ce.validate_cover({"ranked": [4], "acceptable": [4]}, 3)
    assert ce.validate_cover({"ranked": [1], "acceptable": [2]}, 3)


def test_derived_types():
    assert ce.derived_types(_photo()) == ["exterior_overall"]
    assert "aerial" in ce.derived_types(_photo(camera_angle="aerial_oblique"))


# ---------------------------------------------------------------- cover prompt v0.3 (COVERS v1.1 ladder)
import json as _json  # noqa: E402
import threading as _threading  # noqa: E402
from types import SimpleNamespace as _NS  # noqa: E402

import pytest as _pytest  # noqa: E402


def test_cover_v02_reproducible_and_v03_registered():
    sh = ce.frozen_shas()
    assert sh["prompt_cover"] == "1866fafe15b7d743cb2d156a036532f4efb231962c021e735b26a459c8264222"
    assert ce.cover_spec("0.2.0")["prompt"] is ce.PROMPT_COVER and not ce.cover_spec("0.2.0")["shuffle"]
    assert ce.cover_spec("0.3.0")["prompt_sha256"] == sh["prompt_cover_v03"]
    assert ce.LABEL_ENGINE_VERSION == "0.2.0" and ce.ENGINE_VERSION == "0.3.0"
    with _pytest.raises(ValueError):
        ce.cover_spec("9.9.9")


def test_cover_v03_validation():
    v = ce.validate_cover_v03
    assert v({"default_tier": "3", "ranked": [2], "acceptable": [1, 2]}, 3) == []
    assert v({"default_tier": "none", "ranked": [], "acceptable": []}, 3) == []
    assert v({"default_tier": "none", "ranked": [1], "acceptable": [1]}, 3) == ["cover_null_tier_with_picks"]
    assert v({"default_tier": "1", "ranked": [], "acceptable": []}, 3) == ["cover_tier_without_pick"]
    assert v({"default_tier": 1, "ranked": [1], "acceptable": [1]}, 3) == ["cover_tier_shape"]
    assert v({"default_tier": "7", "ranked": [1], "acceptable": [1]}, 3) == ["cover_tier_shape"]
    assert v({"default_tier": "2", "ranked": [4], "acceptable": [4]}, 3)
    assert v({"default_tier": "2", "ranked": [1, 2, 3, 1], "acceptable": [1, 2, 3]}, 3)


def test_shuffle_deterministic_and_subset_consistent():
    its = [{"idx": i} for i in range(20)]
    a = [x["idx"] for x in ce.shuffle_items("bld_1", its)]
    assert a == [x["idx"] for x in ce.shuffle_items("bld_1", list(reversed(its)))]
    assert sorted(a) == list(range(20)) and a != list(range(20))
    sub = [x["idx"] for x in ce.shuffle_items("bld_1", [its[i] for i in (3, 7, 11)])]
    assert sub == [i for i in a if i in (3, 7, 11)]
    assert a != [x["idx"] for x in ce.shuffle_items("bld_2", its)]
    assert ce.candidate_sha([3, 1, 2]) == ce.candidate_sha([1, 2, 3])


def _items(tmp_path, bld="bld_x", idxs=(10, 11, 12, 13)):
    from PIL import Image
    out = []
    for i in idxs:
        p = tmp_path / f"img_{i}.jpg"
        Image.new("RGB", (40, 30), (i, i, i)).save(p)
        out.append({"idx": i, "canonical_bld_id": bld, "stratum": "s", "image_asset_id": f"a{i}", "sort_order": i,
                    "image_path": str(p), "pixel_sha256": None})
    return out


def _args(tmp_path, **kw):
    a = dict(model="m", effort="low", est_tokens_per_image=100, est_overhead=100, cover_version="0.3.0",
             workers=1, token_cap=10 ** 9, max_tokens_per_image=1e9, max_retry_rate=1.0, min_calls_for_rate=10 ** 6,
             ledger=str(tmp_path / "ledger.json"))
    a.update(kw)
    return _NS(**a)


def _fake_codex(replies, seen):
    def run(prompt, schema, images, tmpdir, model, effort, ephemeral=True):
        seen.append({"prompt": prompt, "schema": schema, "n": len(images), "names": [p.name for p in images]})
        return {"rc": 0, "seconds": 0.1, "tokens": {"total": 1000, "input": 900, "output": 100},
                "text": replies.pop(0), "errors": [], "thread_id": None, "stderr_tail": ""}
    return run


def _ledger(tmp_path, cap=10 ** 9):
    return ce.Ledger(tmp_path / "ledger.json", cap, 1e9, 1.0, 10 ** 6)


def test_cover_building_v03_maps_shuffled_ids(tmp_path, monkeypatch):
    its = _items(tmp_path)
    order = [x["idx"] for x in ce.shuffle_items("bld_x", its)]
    seen = []
    reply = _json.dumps({"default_tier": "3", "ranked": [2, 1], "acceptable": [1, 2]})
    monkeypatch.setattr(ce, "run_codex", _fake_codex([reply], seen))
    with open(tmp_path / "calls.jsonl", "w", encoding="utf-8") as fh:
        rec = ce.cover_building("bld_x", its, _args(tmp_path), _ledger(tmp_path), fh, _threading.Lock())
    assert seen[0]["prompt"] == ce.PROMPT_COVER_V03 and seen[0]["schema"] == ce.SCHEMA_COVER_V03
    assert seen[0]["names"] == ["01.jpg", "02.jpg", "03.jpg", "04.jpg"]  # opaque ids
    assert rec["status"] == "ok" and rec["default_tier"] == 3 and rec["engine_version"] == "0.3.0"
    assert rec["ranked_idx"] == [order[1], order[0]] and rec["default_cover_idx"] == order[1]
    assert rec["sent_order_idx"] == order and rec["candidate_idx"] == [10, 11, 12, 13]
    assert not rec["review_required"]


def test_cover_building_v03_retry_then_failed_and_null(tmp_path, monkeypatch):
    its = _items(tmp_path)
    led = _ledger(tmp_path)
    bad = _json.dumps({"default_tier": "none", "ranked": [1], "acceptable": [1]})
    monkeypatch.setattr(ce, "run_codex", _fake_codex([bad, "not json"], []))
    with open(tmp_path / "calls.jsonl", "w", encoding="utf-8") as fh:
        rec = ce.cover_building("bld_x", its, _args(tmp_path), led, fh, _threading.Lock())
    assert rec["status"] == "failed" and rec["complete"] and len(rec["attempts"]) == 2
    null = _json.dumps({"default_tier": "none", "ranked": [], "acceptable": []})
    monkeypatch.setattr(ce, "run_codex", _fake_codex([null], []))
    with open(tmp_path / "calls.jsonl", "a", encoding="utf-8") as fh:
        rec = ce.cover_building("bld_x", its, _args(tmp_path), led, fh, _threading.Lock())
    assert rec["status"] == "ok" and rec["default_tier"] is None and rec["default_cover_idx"] is None
    assert rec["review_required"]


def test_cover_building_v02_unchanged_shape(tmp_path, monkeypatch):
    its = _items(tmp_path)
    seen = []
    monkeypatch.setattr(ce, "run_codex", _fake_codex([_json.dumps({"ranked": [3], "acceptable": [3, 4]})], seen))
    with open(tmp_path / "calls.jsonl", "w", encoding="utf-8") as fh:
        rec = ce.cover_building("bld_x", its, _args(tmp_path, cover_version="0.2.0"), _ledger(tmp_path), fh,
                                _threading.Lock())
    assert seen[0]["prompt"] == ce.PROMPT_COVER
    assert rec["ranked_idx"] == [12] and rec["acceptable_idx"] == [12, 13]  # idx order, no shuffle
    assert "default_tier" not in rec and "candidate_idx" not in rec and rec["engine_version"] == "0.2.0"


def test_cover_building_cap_stops_before_call(tmp_path, monkeypatch):
    its = _items(tmp_path)

    def boom(*a, **k):
        raise AssertionError("called")
    monkeypatch.setattr(ce, "run_codex", boom)
    led = _ledger(tmp_path, cap=499)  # est = 100 * 4 + 100 = 500 > cap
    with open(tmp_path / "calls.jsonl", "w", encoding="utf-8") as fh:
        rec = ce.cover_building("bld_x", its, _args(tmp_path), led, fh, _threading.Lock())
    assert rec["status"] == "not_run" and not rec["complete"] and led.stop_reason


def test_load_candidates_fail_closed(tmp_path):
    by = {"bld_x": _items(tmp_path)}
    p = tmp_path / "c.json"
    p.write_text(_json.dumps({"candidates": {"bld_x": [12, 10]}}), encoding="utf-8")
    assert [x["idx"] for x in ce.load_candidates(p, by)["bld_x"]] == [12, 10]
    for bad in ({"bld_x": [99]}, {"bld_x": []}, {"bld_x": [10, 10]}, {"bld_y": [10]}):
        p.write_text(_json.dumps(bad), encoding="utf-8")
        with _pytest.raises(SystemExit):
            ce.load_candidates(p, by)


def _write_inputs(tmp_path, its):
    man = {"buildings": [{"canonical_bld_id": "bld_x", "stratum": "s",
                          "images": [{"idx": it["idx"], "image_asset_id": it["image_asset_id"],
                                      "sort_order": it["sort_order"]} for it in its]}]}
    (tmp_path / "man.json").write_text(_json.dumps(man), encoding="utf-8")
    with open(tmp_path / "fl.jsonl", "w", encoding="utf-8") as fh:
        for it in its:
            fh.write(_json.dumps({"idx": it["idx"], "status": "ok", "image_path": it["image_path"]}) + "\n")


def test_cmd_cover_subset_resume_and_reuse(tmp_path, monkeypatch):
    its = _items(tmp_path)
    _write_inputs(tmp_path, its)
    monkeypatch.setattr(ce, "codex_version", lambda: "test")
    seen = []
    ok = _json.dumps({"default_tier": "1", "ranked": [1], "acceptable": [1]})
    monkeypatch.setattr(ce, "run_codex", _fake_codex([ok, ok], seen))
    (tmp_path / "cand.json").write_text(_json.dumps({"bld_x": [11, 13]}), encoding="utf-8")
    base = ["cover", "--manifest", str(tmp_path / "man.json"), "--fetch-log", str(tmp_path / "fl.jsonl"),
            "--ledger", str(tmp_path / "ledger.json"), "--token-cap", "1000000", "--workers", "1",
            "--min-calls-for-rate", "100"]
    assert ce.main(base + ["--out-dir", str(tmp_path / "a")]) == 0  # arm A: full gallery
    assert seen[-1]["n"] == 4
    cand = ["--candidates", str(tmp_path / "cand.json")]
    assert ce.main(base + ["--out-dir", str(tmp_path / "b")] + cand) == 0  # arm B: subset
    assert seen[-1]["n"] == 2 and len(seen) == 2
    rb = ce.read_jsonl(tmp_path / "b" / "cover.jsonl")[0]
    assert rb["candidate_idx"] == [11, 13] and rb["default_cover_idx"] in (11, 13)
    assert ce.main(base + ["--out-dir", str(tmp_path / "b")] + cand) == 0  # resume: no call
    assert len(seen) == 2 and len(ce.read_jsonl(tmp_path / "b" / "cover.jsonl")) == 1
    reuse = ["--reuse-from", str(tmp_path / "a" / "cover.jsonl")]
    assert ce.main(base + ["--out-dir", str(tmp_path / "c")] + reuse) == 0  # identical set: copied
    assert len(seen) == 2
    rc = ce.read_jsonl(tmp_path / "c" / "cover.jsonl")[0]
    assert rc["reused_from"].endswith("cover.jsonl") and rc["attempts"] == [] and rc["source_attempts"]
    with _pytest.raises(SystemExit):  # v0.2 refuses subset options
        ce.main(base + ["--out-dir", str(tmp_path / "d"), "--cover-version", "0.2.0"] + cand)
    led = _json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert led["total_tokens"] == 2000 and led["calls"] == 2

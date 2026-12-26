import pytest

from tools import vnext_s3_codex_engine as E
from tools import vnext_wp3_cover_v11_eval as V

PS = "p" * 64


def rec(bld, idx, status="ok", ranked=None, complete=True, version="0.3.0", prompt=PS):
    return {"canonical_bld_id": bld, "complete": complete, "status": status, "engine_version": version,
            "prompt_sha256": prompt, "candidate_sha256": E.candidate_sha(idx), "ranked_idx": ranked or [],
            "attempts": [{"attempt": 1, "tokens_total": 9000}]}


def test_latest_records_filters_request_and_takes_last():
    cands = {"b1": [1, 2, 3], "b2": [5, 6]}
    rows = [rec("b1", [1, 2, 3], ranked=[1]),
            rec("b1", [1, 2, 3], ranked=[2]),            # later -> wins
            rec("b1", [1, 2], ranked=[9]),               # other candidate set
            rec("b2", [5, 6], ranked=[5], complete=False),
            rec("b2", [5, 6], ranked=[6], version="0.2.0"),
            rec("b2", [5, 6], ranked=[6], prompt="q" * 64)]
    out = V.latest_records(rows, cands, PS)
    assert set(out) == {"b1"} and out["b1"]["ranked_idx"] == [2]


def test_merge_reuse_only_ok_identical_sets():
    a = {"b1": rec("b1", [1, 2], ranked=[1]), "b2": rec("b2", [3], status="failed")}
    b = {"b3": rec("b3", [4], ranked=[4])}
    out, applied = V.merge_reuse(b, a, ["b1", "b2", "b9"], {"b1": [1, 2], "b2": [3]}, {"b1": [2, 1], "b2": [3]})
    assert applied == ["b1"] and out["b1"]["attempts"] == [] and out["b1"]["ranked_idx"] == [1]
    assert "b2" not in out and "b3" in out
    with pytest.raises(SystemExit):
        V.merge_reuse({}, a, ["b1"], {"b1": [1, 2]}, {"b1": [1, 2, 3]})


def test_judges_from_maps_letters():
    q = {"queue": [{"canonical_bld_id": "b1", "letters": {"A": 7, "B": 3}}]}
    d = [{"canonical_bld_id": "b1", "best_tier_present": "2",
          "picks": {"A": {"verdict": "accept", "tier": "2"}, "B": {"verdict": "reject", "tier": "none"}}}]
    j, best = V.judges_from(q, d)
    assert j == {"b1": {"verdict": {7: "accept", 3: "reject"}, "tier": {7: 2, 3: None}}} and best == {"b1": "2"}
    with pytest.raises(SystemExit):
        V.judges_from(q, [{"canonical_bld_id": "b1", "picks": {"C": {"verdict": "accept"}}}])
    with pytest.raises(SystemExit):
        V.judges_from(q, [{"canonical_bld_id": "b2", "picks": {}}])
    with pytest.raises(SystemExit):
        V.judges_from(q, [{"canonical_bld_id": "b1", "picks": {"A": {"verdict": "maybe"}}}])


def test_ols_and_gate():
    f = V.ols([10, 20, 30], [7000, 9500, 12000])
    assert f["a"] == 4500.0 and f["b"] == 250.0 and f["r2"] == 1.0
    assert V.ols([5, 5], [1, 2]) is None
    g = {"armB_top1_min": 0.95, "armB_top3_min": 0.99, "armB_critical_max": 0}
    assert V.gate({"top1_rate": 0.95, "top3_rate": 0.99, "critical": 0}, g)
    assert not V.gate({"top1_rate": 0.97, "top3_rate": 1.0, "critical": 1}, g)
    assert not V.gate({"top1_rate": None, "top3_rate": None, "critical": 0}, g)

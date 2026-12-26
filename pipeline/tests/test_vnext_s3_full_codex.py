"""Synthetic tests for tools/vnext_s3_full_codex.py (mock codex, no network, no quota calls)."""
import hashlib
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from tools import vnext_s3_codex_engine as cx
from tools import vnext_s3_full_codex as C
from tools import vnext_s3_full_local as F

TAG = F.sha256_file(C.CODEX_ENGINE_PATH)[:16]


def sha(b):
    return hashlib.sha256(b).hexdigest()


def jpeg(seed, size=(40, 30)):
    im = Image.new("RGB", size, ((seed * 37) % 256, (seed * 91) % 256, (seed * 53) % 256))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=80)
    return b.getvalue()


# ---------------------------------------------------------------- fake local out dir (checkpointed parts)
class Local:
    def __init__(self, root: Path):
        self.out = root / "local"
        (self.out / "parts").mkdir(parents=True)
        self.part = 0
        self.by_sha = {}  # copy sha -> img_idx
        self.selected = 0

    def add_part(self, blds: dict, retry_pass=None, supersedes=None, seed=0, tag=TAG):
        """blds: {bld: {"n": images, "routed": [k], "cand": [k] (rank order), "fail": {k: (code, retryable)}}}"""
        self.part += 1
        p = self.part
        sfx = f".{retry_pass}" if retry_pass else ""
        preds, covers = [], []
        for b, s in blds.items():
            base = int(b.rsplit("_", 1)[1]) * 100
            fail = s.get("fail", {})
            ok_n = 0
            for k in range(s["n"]):
                i = base + k
                r = {"canonical_bld_id": b, "img_idx": i, "image_asset_id": f"a|{i}", "sort_order": k,
                     "stratum": "divisare", "sha": {"codex_engine": tag}}
                if k in fail:
                    r.update(status="failed", error_code=fail[k][0], retryable=fail[k][1], routed=None)
                    preds.append(r)
                    continue
                ok_n += 1
                cr = {"label": None, "cover": None}
                for kind, on, side in (("label", k in s.get("routed", []), 768), ("cover", k in s.get("cand", []), 512)):
                    if on:
                        data = jpeg(i * 7 + (1 if kind == "cover" else 0) + seed)
                        rp = f"codex_ready/{kind}/000/{b}_{i}{sfx}.jpg"
                        (self.out / rp).parent.mkdir(parents=True, exist_ok=True)
                        (self.out / rp).write_bytes(data)
                        self.by_sha[sha(data)] = i
                        cr[kind] = {"path": rp, "sha256": sha(data), "bytes": len(data), "sent_wh": [40, 30],
                                    "transform": cx.TRANSFORM_LABEL if kind == "label" else cx.TRANSFORM_COVER}
                r.update(status="ok", routed=k in s.get("routed", []), route_score=0.5, pixel_sha256="px" + str(i),
                         codex_ready=cr)
                preds.append(r)
            cand = [base + k for k in s.get("cand", [])]
            covers.append({"canonical_bld_id": b, "status": "ok" if ok_n else "no_images", "n_images": s["n"],
                           "n_images_ok": ok_n, "candidate_idx": cand, "best_tier": 1,
                           "candidate_sha256": cx.candidate_sha(cand) if cand else None,
                           "n100_s5_rule": {"local_confident": False}})
        files = {f"parts/preds_{p:06d}.jsonl": "".join(json.dumps(r) + "\n" for r in preds).encode(),
                 f"parts/covers_{p:06d}.jsonl": "".join(json.dumps(c) + "\n" for c in covers).encode()}
        for n, d in files.items():
            (self.out / n).write_bytes(d)
        line = {"part": p, "buildings": list(blds), "files": {n: sha(d) for n, d in files.items()}, "stats": {}}
        if retry_pass:
            line.update(retry_pass=retry_pass, supersedes=supersedes)
        with open(self.out / "checkpoint.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
        return p

    def set_state(self, selected, final):
        self.selected = selected
        (self.out / "run_manifest.json").write_text(json.dumps(
            {"selection": {"selected_buildings": selected}, "sha_tags": {"codex_engine": TAG}}), encoding="utf-8")
        ev = [{"event": "start"}] + ([{"event": "end", "stop_reason": None}] if final else [])
        (self.out / "runs.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ev), encoding="utf-8")


# ---------------------------------------------------------------- fake codex
class FakeCodex:
    def __init__(self, local: Local):
        self.local = local
        self.calls = []
        self.invalid = {}       # img_idx -> number of label attempts that return an invalid row
        self.error = None       # (errors list, stderr) returned with no text
        self.label_tokens = 1225
        self.cover_extra = 0

    def __call__(self, prompt, schema, images, tmpdir, model, effort, ephemeral=True):
        assert ephemeral and model == cx.DEFAULT_MODEL and effort == cx.DEFAULT_EFFORT
        assert [Path(p).name for p in images] == [f"{k:02d}.jpg" for k in range(1, len(images) + 1)]
        idx = [self.local.by_sha[sha(Path(p).read_bytes())] for p in images]  # sent bytes == the copies on disk
        stage = "label" if prompt is cx.PROMPT_LABEL else "cover"
        if stage == "cover":
            assert prompt is cx.PROMPT_COVER_V03 and schema is cx.SCHEMA_COVER_V03
        self.calls.append((stage, idx))
        if self.error:
            return {"rc": 1, "seconds": 0.1, "tokens": {"input": None, "cached_input": None, "output": None,
                                                         "reasoning_output": None, "total": None},
                    "text": None, "errors": self.error[0], "thread_id": None, "stderr_tail": self.error[1]}
        n = len(images)
        if stage == "label":
            rows = []
            for k, i in enumerate(idx, 1):
                r = {"idx": k, "in_scope": True, "reject_reason": "none", "medium": "photograph",
                     "spatial_context": "exterior", "framing_scale": "overall", "camera_angle": "eye_level",
                     "drawing_kind": "not_applicable", "project_state": "visibly_finished", "project_legibility": "high"}
                if self.invalid.get(i, 0) > 0:
                    self.invalid[i] -= 1
                    r["project_legibility"] = "medium"  # v1.4 invalid
                rows.append(r)
            text, tot = json.dumps({"rows": rows}), int(self.label_tokens * n)
        else:
            text, tot = json.dumps({"default_tier": "1", "ranked": [2 if n > 1 else 1], "acceptable": [1, 2][:n]}), \
                int(C.cover_expected(n)) + self.cover_extra
        return {"rc": 0, "seconds": 0.1, "tokens": {"input": tot - 10, "cached_input": 0, "output": 10,
                                                     "reasoning_output": 0, "total": tot},
                "text": text, "errors": [], "thread_id": "t", "stderr_tail": ""}


class Quota:
    def __init__(self, seq=None):
        self.seq = list(seq or [])
        self.n = 0

    def __call__(self):
        self.n += 1
        used, reset = self.seq.pop(0) if self.seq else (10.0, 2_000_000_000)
        return {"tokens": {"input": 100, "cached_input": 0, "output": 5, "reasoning_output": 0, "total": 105},
                "rate_limits": {"primary": {"used_percent": used, "window_minutes": 10080, "resets_at": reset},
                                "secondary": None, "rate_limit_reached_type": None}}


class Clock:
    def __init__(self, t=1_900_000_000.0):
        self.t = t
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


SPEC = {
    "bld_000001": {"n": 5, "routed": [0, 1, 2], "cand": [3, 1, 0, 4, 2]},
    "bld_000002": {"n": 4, "routed": [], "cand": [0, 1]},
    "bld_000003": {"n": 2, "fail": {0: ("http_404", False), 1: ("decode_error", False)}},  # 0 ok images
    "bld_000004": {"n": 12, "routed": list(range(9)), "cand": list(range(12))},
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    L = Local(tmp_path)
    L.add_part({k: SPEC[k] for k in ("bld_000001", "bld_000002")})
    L.add_part({k: SPEC[k] for k in ("bld_000003", "bld_000004")})
    L.set_state(4, final=True)
    fake = FakeCodex(L)
    monkeypatch.setattr(cx, "run_codex", fake)
    return L, fake, tmp_path / "codex"


def runner(L, out, **kw):
    clk = kw.pop("clock", None) or Clock()
    kw.setdefault("quota_probe", Quota())
    kw.setdefault("workers", 1)  # deterministic call order (test_workers_parallel covers workers=2)
    return C.CodexRunner(L.out, out, sleep=clk.sleep, clock=clk, log=lambda s: None, **kw)


def lines(out, stage):
    return list(C.iter_stage_lines(out / stage))


# ---------------------------------------------------------------- tests
def test_reader_matches_load_latest(env):
    L, _, _ = env
    L.add_part({"bld_000001": dict(SPEC["bld_000001"], routed=[0])}, retry_pass="retry1",
               supersedes={"bld_000001": 1}, seed=500)
    preds, covers, _ = F.load_latest(L.out, with_emb=False)
    v = C.LocalView(L.out, TAG)
    snap = v.snapshot()
    pr = v.projections(snap, [(b, snap["latest"][b]) for b in snap["order"]])
    assert snap["latest"] == F.latest_parts(L.out)
    assert snap["order"] == ["bld_000001", "bld_000002", "bld_000003", "bld_000004"]
    routed = sorted((r["canonical_bld_id"], r["img_idx"], r["codex_ready"]["label"]["sha256"]) for r in preds
                    if r["status"] == "ok" and r["routed"])
    mine = sorted((it["bld"], it["img_idx"], it["sha256"]) for p in pr.values() for it in p["routed"])
    assert routed == mine
    assert {c["canonical_bld_id"]: c["candidate_idx"] for c in covers} == \
        {b: [c["idx"] for c in p["cands"]] for (b, _), p in pr.items()}
    assert pr[("bld_000001", 3)]["retry_pass"] == "retry1"


def test_end_to_end_labels_covers_and_resume(env):
    L, fake, out = env
    r = runner(L, out)
    assert r.run() == 0
    lab_calls = [c for c in fake.calls if c[0] == "label"]
    cov_calls = [c for c in fake.calls if c[0] == "cover"]
    # routed images only, batches of 8 in building order (3 + 9 = 12 -> 8 + 4, tail flushed: local final)
    assert lab_calls == [("label", [100, 101, 102, 400, 401, 402, 403, 404]), ("label", [405, 406, 407, 408])]
    # one cover call per building with candidates, candidate subset in engine shuffle order; none for 0-ok gallery
    assert sorted(len(c[1]) for c in cov_calls) == [2, 5, 12]
    c1 = next(c[1] for c in cov_calls if len(c[1]) == 5)
    assert c1 == [it["idx"] for it in cx.shuffle_items("bld_000001", [{"idx": 100 + k} for k in (3, 1, 0, 4, 2)])]
    labels, covers = C.load_codex_latest(out, L.out)
    assert len(labels) == 12 and all(v["status"] == "ok" for v in labels.values())
    row = labels[("bld_000001", 100)]
    assert row["transform_version"] == cx.TRANSFORM_LABEL and row["prompt_sha256"] == cx.frozen_shas()["prompt_label"]
    assert row["contract_version"] == cx.CONTRACT_VERSION and row["engine_version"] == cx.LABEL_ENGINE_VERSION
    assert row["derived_semantic_types"] == ["exterior_overall"] and row["local_part"] == 1
    assert covers["bld_000003"]["status"] == "no_images" and covers["bld_000003"]["default_cover_idx"] is None
    assert covers["bld_000003"]["attempts"] == []
    cv1 = covers["bld_000001"]
    assert cv1["status"] == "ok" and cv1["default_tier"] == 1 and cv1["default_cover_idx"] == c1[1]
    assert cv1["candidate_sha256"] == cx.candidate_sha([100, 101, 102, 103, 104])
    assert cv1["local_candidate_rank_idx"] == [103, 101, 100, 104, 102] and cv1["sent_order_idx"] == c1
    assert cv1["transform_version"] == cx.TRANSFORM_COVER and cv1["engine_version"] == "0.3.0"
    done = [x for x in lines(out, "labels") if x["kind"] == "label_building_done"]
    assert sorted(x["canonical_bld_id"] for x in done) == ["bld_000001", "bld_000002", "bld_000003", "bld_000004"]
    # ledger + progress
    led = json.loads((out / "ledger.json").read_text(encoding="utf-8"))
    tot = led["total"]["tokens"]["total"]
    assert tot == sum(c["tokens"]["total"] for c in lines(out, "calls")) + 105  # + one quota probe
    assert sum(w["total"]["tokens"]["total"] for w in led["iso_weeks"].values()) == tot
    assert led["by_stage"]["label"]["images_sent"] == 12
    prog = json.loads((out / "progress.json").read_text(encoding="utf-8"))
    assert prog["label"]["buildings_done"] == 4 and prog["cover"]["buildings_done"] == 4 and prog["state"] == "done"
    assert prog["quota"]["weekly_used_percent"] == 10.0 and prog["quota"]["next_reset_utc"]
    # resume: nothing left -> 0 calls
    n = len(fake.calls)
    assert runner(L, out).run() == 0 and len(fake.calls) == n


def test_incomplete_batch_group_is_redone(env):
    L, fake, out = env
    assert runner(L, out).run() == 0
    # simulate a crash mid-write: drop the last 3 rows of the first label batch (torn group) and every later line
    p = sorted((out / "labels").glob("part-*.jsonl"))[0]
    rows = F.read_jsonl_tolerant(p)
    first_uid = next(r["batch_uid"] for r in rows if r["kind"] == "label" and r["batch_id"] != "reuse")
    keep = []
    for r in rows:
        keep.append(r)
        if r.get("batch_uid") == first_uid and sum(1 for k in keep if k.get("batch_uid") == first_uid) == 5:
            break
    p.write_text("".join(json.dumps(r) + "\n" for r in keep) + '{"torn', encoding="utf-8")
    labels, _ = C.load_codex_latest(out)
    assert labels == {}  # the 5 rows of an 8-row batch are not valid
    fake.calls.clear()
    assert runner(L, out, stages=("label",)).run() == 0
    assert [c for c in fake.calls if c[0] == "label"] == [
        ("label", [100, 101, 102, 400, 401, 402, 403, 404]), ("label", [405, 406, 407, 408])]
    labels, _ = C.load_codex_latest(out)
    assert len(labels) == 12


def test_retry_once_then_failed_row(env):
    L, fake, out = env
    fake.invalid = {101: 1, 402: 2}  # 101 fixed by attempt 2, 402 invalid twice
    assert runner(L, out, stages=("label",)).run() == 0
    lab = [c for c in fake.calls if c[0] == "label"]
    assert lab[1] == ("label", [101, 402])  # attempt 2 only on the invalid images of batch 1
    labels, _ = C.load_codex_latest(out)
    assert labels[("bld_000001", 101)]["status"] == "ok" and labels[("bld_000001", 101)]["attempt"] == 2
    f = labels[("bld_000004", 402)]
    assert f["status"] == "failed" and f["attempt"] == 2 and f["errors"] and f["raw"]["project_legibility"] == "medium"
    # --redo-failed re-sends only the failed image
    fake.calls.clear()
    assert runner(L, out, stages=("label",), redo_failed=True).run() == 0
    assert fake.calls == [("label", [402])]
    assert C.load_codex_latest(out)[0][("bld_000004", 402)]["status"] == "ok"


def test_copy_sha_mismatch_never_sent(env):
    L, fake, out = env
    (L.out / "codex_ready/label/000/bld_000001_101.jpg").write_bytes(jpeg(9999))
    (L.out / "codex_ready/cover/000/bld_000002_200.jpg").write_bytes(b"x")
    assert runner(L, out).run() == 0
    sent = [i for _, idx in fake.calls for i in idx]
    assert 101 not in [i for s, idx in fake.calls if s == "label" for i in idx]
    assert 200 not in sent and not any(s == "cover" and 201 in idx for s, idx in fake.calls)
    labels, covers = C.load_codex_latest(out)
    assert labels[("bld_000001", 101)]["status"] == "failed"
    assert labels[("bld_000001", 101)]["errors"] == ["copy_sha_mismatch"]
    assert covers["bld_000002"]["status"] == "failed" and covers["bld_000002"]["errors"] == ["copy_sha_mismatch:200"]


def test_supersession_redo_and_reuse(env):
    L, fake, out = env
    assert runner(L, out).run() == 0
    # local retry pass re-does bld_000001: image 100 identical copy, 101 new bytes, 102 no longer routed; candidates
    # change bytes for 103 -> cover is re-sent
    spec = dict(SPEC["bld_000001"], routed=[0, 1])
    L.add_part({"bld_000001": spec}, retry_pass="retry1", supersedes={"bld_000001": 1}, seed=0)
    # make 100 identical to the old copy, 101 different
    old = (L.out / "codex_ready/label/000/bld_000001_100.jpg").read_bytes()
    newp = L.out / "codex_ready/label/000/bld_000001_100.retry1.jpg"
    assert newp.read_bytes() == old
    d = jpeg(4242)
    (L.out / "codex_ready/label/000/bld_000001_101.retry1.jpg").write_bytes(d)
    L.by_sha[sha(d)] = 101
    (L.out / "codex_ready/cover/000/bld_000001_103.retry1.jpg").write_bytes(jpeg(4343))
    L.by_sha[sha(jpeg(4343))] = 103
    _fix_part(L, 3)
    fake.calls.clear()
    assert runner(L, out).run() == 0
    assert fake.calls[0] == ("label", [101])  # 100 reused (identical copy + request), 101 re-sent
    assert [c[0] for c in fake.calls] == ["label", "cover"]
    sup = [x for st in ("labels", "covers") for x in lines(out, st) if x["kind"] == "supersede"]
    assert sorted((x["stage"], x["canonical_bld_id"], x["local_part"], x["superseded_by_local_part"]) for x in sup) == \
        [("cover", "bld_000001", 1, 3), ("label", "bld_000001", 1, 3)]
    labels, covers = C.load_codex_latest(out)
    assert labels[("bld_000001", 100)]["local_part"] == 3 and labels[("bld_000001", 100)]["reused_from"]["local_part"] == 1
    assert labels[("bld_000001", 101)]["local_part"] == 3 and "reused_from" not in labels[("bld_000001", 101)]
    assert ("bld_000001", 102) not in labels  # superseded row dropped, no longer routed
    assert covers["bld_000001"]["local_part"] == 3
    # a cover with identical candidate copies is reused instead of re-sent
    L.add_part({"bld_000002": SPEC["bld_000002"]}, retry_pass="retry2", supersedes={"bld_000002": 1})
    fake.calls.clear()
    assert runner(L, out).run() == 0
    assert fake.calls == []
    assert C.load_codex_latest(out)[1]["bld_000002"]["reused_from"]["local_part"] == 1


def _fix_part(L, p):
    """re-record the copy SHAs of part p after the test edited copy files (keeps the checkpoint consistent)."""
    name = f"parts/preds_{p:06d}.jsonl"
    rows = [json.loads(x) for x in (L.out / name).read_text(encoding="utf-8").splitlines()]
    for r in rows:
        for c in (r.get("codex_ready") or {}).values():
            if c:
                c["sha256"] = sha((L.out / c["path"]).read_bytes())
    data = "".join(json.dumps(r) + "\n" for r in rows).encode()
    (L.out / name).write_bytes(data)
    ck = [json.loads(x) for x in (L.out / "checkpoint.jsonl").read_text(encoding="utf-8").splitlines()]
    for c in ck:
        if c["part"] == p:
            c["files"][name] = sha(data)
    (L.out / "checkpoint.jsonl").write_text("".join(json.dumps(c) + "\n" for c in ck), encoding="utf-8")


def test_quota_pause_until_reset_then_continue(env):
    L, fake, out = env
    clk = Clock()
    reset = clk.t + 3 * 3600
    q = Quota([(75.0, reset), (5.0, reset + 7 * 86400)])
    r = runner(L, out, clock=clk, quota_probe=q)
    assert r.run() == 0
    assert q.n == 2 and sum(clk.slept) >= 3 * 3600 + 300 and clk.t >= reset + 300
    assert len(fake.calls) == 5
    led = json.loads((out / "ledger.json").read_text(encoding="utf-8"))
    assert led["pauses"][0]["weekly_used_percent"] == 75.0
    ev = [json.loads(x)["event"] for x in (out / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert ev == ["start", "pause", "resume", "end"]


def test_quota_pause_limit_is_per_streak_not_cumulative(env):
    # two separate ~6-day weekly pauses (each < 8 d) must both be survived
    L, fake, out = env
    clk = Clock()
    r1, r2 = clk.t + 6 * 86400, clk.t + 13 * 86400
    q = Quota([(75.0, r1), (5.0, r2), (80.0, r2), (5.0, r2 + 7 * 86400)])
    r = runner(L, out, clock=clk, quota_probe=q, quota_every=2, workers=1)
    assert r.run() == 0
    assert r.hard_stop is None and r.pause_total_s > 8 * 86400


def test_quota_still_over_after_reset_backs_off(env):
    L, fake, out = env
    clk = Clock()
    past = clk.t - 10
    q = Quota([(80.0, past)] * 4 + [(5.0, clk.t + 7 * 86400)])
    assert runner(L, out, clock=clk, quota_probe=q).run() == 0
    assert q.n == 5 and sum(clk.slept) >= 300 + 600 + 1200 + 2400


def test_quota_probe_every_n_calls(env):
    L, fake, out = env
    q = Quota()
    assert runner(L, out, quota_every=2, workers=1, quota_probe=q).run() == 0
    assert q.n == 1 + len(fake.calls) // 2


def test_hard_stop_on_auth_error(env):
    L, fake, out = env
    fake.error = (["unexpected status 401 Unauthorized"], "")
    assert runner(L, out, workers=1).run() == 2
    prog = json.loads((out / "progress.json").read_text(encoding="utf-8"))
    assert prog["hard_stop"] and "auth_or_model_error" in prog["stop_reason"]
    assert len(fake.calls) == 1
    assert C.load_codex_latest(out)[0] == {}


def test_usage_limit_error_requeues_and_pauses(env, monkeypatch):
    L, fake, out = env
    clk = Clock()
    q = Quota([(10.0, clk.t + 7 * 86400), (100.0, clk.t + 3600), (3.0, clk.t + 8 * 86400)])
    orig = fake.__call__
    state = {"n": 0}

    def flaky(*a, **k):
        state["n"] += 1
        if state["n"] == 1:
            fake.calls.append(("x", []))
            return {"rc": 1, "seconds": 0.1, "tokens": {"input": None, "cached_input": None, "output": None,
                                                         "reasoning_output": None, "total": None}, "text": None,
                    "errors": ["You've hit your usage limit. Try again at 3pm."], "thread_id": None, "stderr_tail": ""}
        return orig(*a, **k)

    monkeypatch.setattr(cx, "run_codex", flaky)
    assert runner(L, out, clock=clk, quota_probe=q, workers=1).run() == 0
    assert q.n == 3 and clk.t >= 1_900_000_000 + 3600 + 300
    labels, covers = C.load_codex_latest(out)
    assert len(labels) == 12 and len(covers) == 4


def test_transient_oserror_requeues_job(env, monkeypatch):
    L, fake, out = env
    orig = fake.__call__
    state = {"n": 0}

    def flaky(*a, **k):
        state["n"] += 1
        if state["n"] in (1, 3):
            raise PermissionError(13, "access denied", None, 5, None)
        return orig(*a, **k)

    monkeypatch.setattr(cx, "run_codex", flaky)
    clk = Clock()
    assert runner(L, out, clock=clk, workers=1).run() == 0
    assert C.OS_ERROR_BACKOFF_S in clk.slept
    labels, covers = C.load_codex_latest(out)
    assert len(labels) == 12 and len(covers) == 4


def test_persistent_oserror_hard_stops(env, monkeypatch):
    L, fake, out = env

    def broken(*a, **k):
        raise PermissionError(13, "access denied", None, 5, None)

    monkeypatch.setattr(cx, "run_codex", broken)
    assert runner(L, out, workers=1).run() == 2
    prog = json.loads((out / "progress.json").read_text(encoding="utf-8"))
    assert prog["hard_stop"] and "after 3 retries" in prog["stop_reason"]


def test_retry_rate_guard(env):
    L, fake, out = env
    fake.invalid = {i: 2 for i in (100, 101, 102, 400, 401, 402, 403, 404, 405, 406, 407, 408)}
    g = C.Guards(max_retry_rate=0.10, retry_window=100, retry_min_calls=2)
    assert runner(L, out, guards=g, workers=1, stages=("label",)).run() == 2
    prog = json.loads((out / "progress.json").read_text(encoding="utf-8"))
    assert "retry_rate" in prog["stop_reason"]


def test_token_drift_guard(env):
    L, fake, out = env
    fake.label_tokens = 1700  # > 1225 * 1.3
    g = C.Guards(drift_min_calls=1)
    assert runner(L, out, guards=g, workers=1, stages=("label",)).run() == 2
    assert "token_drift label" in json.loads((out / "progress.json").read_text(encoding="utf-8"))["stop_reason"]
    assert len(fake.calls) == 1
    g2 = C.Guards(drift_min_calls=1)
    fake.label_tokens = 1500  # within 30 %
    assert runner(L, out, guards=g2, workers=1, stages=("label",)).run() == 0


def test_follow_waits_for_checkpoints_then_exits_when_final(tmp_path, monkeypatch):
    L = Local(tmp_path)
    L.add_part({"bld_000001": SPEC["bld_000001"]})
    L.set_state(2, final=False)
    fake = FakeCodex(L)
    monkeypatch.setattr(cx, "run_codex", fake)
    clk = Clock()
    polls = {"n": 0}

    def sleep(s):
        clk.sleep(s)
        polls["n"] += 1
        if polls["n"] == 2:  # local run checkpoints the 2nd building and ends
            L.add_part({"bld_000004": SPEC["bld_000004"]})
            L.set_state(2, final=True)

    r = C.CodexRunner(L.out, tmp_path / "codex", follow=True, poll_s=20, sleep=sleep, clock=clk, log=lambda s: None,
                      quota_probe=Quota(), workers=1)
    assert r.run() == 0
    lab = [c for c in fake.calls if c[0] == "label"]
    # first poll: 3 routed images held (partial batch, local not final); after the new part: 12 -> 8 + 4
    assert lab == [("label", [100, 101, 102, 400, 401, 402, 403, 404]), ("label", [405, 406, 407, 408])]
    assert fake.calls[0] == ("cover", fake.calls[0][1]) and len(fake.calls[0][1]) == 5
    prog = json.loads((tmp_path / "codex/progress.json").read_text(encoding="utf-8"))
    assert prog["state"] == "done" and prog["local"]["local_final"]


def test_defer_retryable_until_local_final(tmp_path, monkeypatch):
    L = Local(tmp_path)
    L.add_part({"bld_000001": dict(SPEC["bld_000001"], fail={4: ("network_error", True)}, cand=[3, 1, 0, 2]),
                "bld_000002": SPEC["bld_000002"]})
    L.set_state(3, final=False)
    fake = FakeCodex(L)
    monkeypatch.setattr(cx, "run_codex", fake)
    out = tmp_path / "codex"
    assert runner(L, out, flush_partial=True).run() == 0
    assert [len(c[1]) for c in fake.calls] == [2]  # only bld_000002's cover; bld_000001 deferred
    prog = json.loads((out / "progress.json").read_text(encoding="utf-8"))
    assert prog["deferred_retryable_buildings"] == 1 and prog["state"] == "idle"
    L.set_state(2, final=True)
    assert runner(L, out).run() == 0
    assert sorted(len(c[1]) for c in fake.calls) == [2, 3, 4]


def test_stop_file_and_single_instance(env):
    L, fake, out = env
    out.mkdir(parents=True)
    (out / "STOP").write_text("")
    assert runner(L, out).run() == 0 and fake.calls == []
    (out / "STOP").unlink()
    lk = C.InstanceLock(out)
    lk.acquire()
    try:
        with pytest.raises(C.AlreadyRunning):
            runner(L, out).run()
    finally:
        lk.release()
    assert runner(L, out).run() == 0 and fake.calls


def test_limit_buildings_smoke_then_continue(env):
    L, fake, out = env
    assert runner(L, out, limit_buildings=1).run() == 0
    assert [c[0] for c in fake.calls] == ["label", "cover"] and fake.calls[0][1] == [100, 101, 102]
    fake.calls.clear()
    assert runner(L, out).run() == 0
    assert [c for c in fake.calls if c[0] == "label"] == [("label", [400, 401, 402, 403, 404, 405, 406, 407]),
                                                         ("label", [408])]
    assert len(C.load_codex_latest(out)[0]) == 12


def test_workers_parallel(env):
    L, fake, out = env
    assert runner(L, out, workers=2).run() == 0
    assert sorted(i for s, idx in fake.calls if s == "label" for i in idx) == \
        [100, 101, 102] + list(range(400, 409))
    labels, covers = C.load_codex_latest(out)
    assert len(labels) == 12 and len(covers) == 4


def test_engine_tag_mismatch_hard_stop(tmp_path, monkeypatch):
    L = Local(tmp_path)
    L.add_part({"bld_000001": SPEC["bld_000001"]}, tag="deadbeefdeadbeef")
    L.set_state(1, final=True)
    fake = FakeCodex(L)
    monkeypatch.setattr(cx, "run_codex", fake)
    assert runner(L, tmp_path / "codex").run() == 2 and fake.calls == []


def test_quota_decision_and_classify():
    now = 1_900_000_000
    rec = {"rate_limits": {"primary": {"used_percent": 30, "window_minutes": 300, "resets_at": now + 100},
                           "secondary": {"used_percent": 71, "window_minutes": 10080, "resets_at": now + 5000}}}
    d = C.quota_decision(rec, 70, now)
    assert d["weekly_used_percent"] == 71 and d["pause_until"] == now + 5000 + 300
    rec["rate_limits"]["secondary"]["used_percent"] = 20
    assert C.quota_decision(rec, 70, now)["pause_until"] is None
    rec["rate_limits"]["primary"]["used_percent"] = 100
    assert C.quota_decision(rec, 70, now)["pause_until"] == now + 100 + 300
    assert C.quota_decision({"rate_limits": None}, 70, now) is None
    assert C.classify_failure({"text": None, "errors": ["model_not_found: gpt-x"]}) == "auth_model"
    assert C.classify_failure({"text": None, "errors": [], "stderr_tail": "Your access token could not be refreshed"}) \
        == "auth_model"
    assert C.classify_failure({"text": None, "errors": ["usage limit reached"]}) == "usage_limit"
    assert C.classify_failure({"text": None, "errors": ["stream disconnected"]}) is None
    assert C.classify_failure({"text": "{}", "errors": ["401"]}) is None


def test_local_part_sha_mismatch_is_clean_hard_stop(env):
    L, fake, out = env
    p = L.out / "parts/preds_000002.jsonl"
    p.write_bytes(p.read_bytes() + b"\n")
    assert runner(L, out).run() == 2
    ev = [json.loads(x) for x in (out / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert ev[-1]["event"] == "end" and "checkpoint SHA" in ev[-1]["stop_reason"]


def test_out_dir_inside_local_refused(env):
    L, _, _ = env
    with pytest.raises(SystemExit):
        C.main(["--local-out", str(L.out), "--out", str(L.out / "codex")])

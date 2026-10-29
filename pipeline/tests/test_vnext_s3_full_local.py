"""Synthetic tests for tools/vnext_s3_full_local.py (no network, no GPU, no model files)."""
import hashlib
import io
import json
import threading
import time
import urllib.error
from collections import Counter
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from tools import vnext_s3_codex_engine as cx
from tools import vnext_s3_full_local as F
from tools import vnext_wp3_cover_v11_local as cv


# ---------------------------------------------------------------- synthetic images
def jpeg(w, h, color, mode="RGB", q=90):
    im = Image.new(mode, (w, h), color)
    # some texture so JPEG/thumbnail paths are not trivial
    px = im.load()
    for x in range(0, w, max(1, w // 16)):
        for y in range(0, h, max(1, h // 16)):
            px[x, y] = (0, 0, 0) if mode == "RGB" else 0
    b = io.BytesIO()
    im.save(b, "JPEG", quality=q)
    return b.getvalue()


def png_rgba(w, h):
    im = Image.new("RGBA", (w, h), (10, 200, 30, 128))
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


# ---------------------------------------------------------------- fakes
class FakeRL:
    def __init__(self):
        self.n = 0

    def wait(self):
        self.n += 1


class FakeEmbedder:
    def __init__(self):
        self.batches = []

    def load_resized(self, b):
        with Image.open(io.BytesIO(b)) as im:
            return np.asarray(im.convert("RGB").resize((8, 8)), dtype=np.uint8)

    def embed(self, arrs):
        self.batches.append(len(arrs))
        m = np.stack([a.reshape(-1, 3).mean(0) for a in arrs]).astype(np.float32) + 1.0
        m = np.hstack([m, np.ones((len(arrs), 1), np.float32)])
        return m / np.linalg.norm(m, axis=1, keepdims=True)


def _p(top, keys, conf):
    rest = (1 - conf) / (len(keys) - 1)
    return {k: (conf if k == top else rest) for k in keys}


class FakePredictor:
    """Colour -> labels: red = photo exterior overall (confident), blue = interior photo with a low medium margin
    (routed), green = drawing (confident)."""

    def predict(self, E):
        out = []
        for e in E:
            r, g, b = e[:3]
            kind = "red" if r >= max(g, b) else ("green" if g >= b else "blue")
            med = {"red": "photograph", "blue": "photograph", "green": "drawing"}[kind]
            mconf = 0.55 if kind == "blue" else 0.99
            out.append({
                "scope": {"true": 0.999, "false": 0.001},
                "reject_reason": _p("people_or_event", ["people_or_event", "text_or_logo_only"], 0.6),
                "medium": _p(med, ["photograph", "drawing", "rendering"], mconf),
                "spatial_context": _p("exterior" if kind == "red" else "interior", ["exterior", "interior"], 0.95),
                "framing_scale": _p("overall", ["overall", "element_detail"], 0.9),
                "camera_angle": _p("eye_level", ["eye_level", "elevated", "aerial_oblique"], 0.9),
                "drawing_kind": _p("plan", ["plan", "section"], 0.8),
                "project_state": _p("visibly_finished", ["visibly_finished", "construction_visible"], 0.97),
                "project_legibility": _p("high", ["high", "low"], 0.9)})
        return out


COLORS = {"red": (220, 20, 20), "green": (20, 200, 20), "blue": (20, 20, 220)}


def make_input(tmp: Path, spec: dict) -> tuple[Path, dict]:
    """spec {bld: [color | 'http_404' | 'http_410' | 'decode' | 'net']} -> input jsonl + {fetch_url: payload}."""
    rows, payload = [], {}
    for bld, items in spec.items():
        for k, c in enumerate(items):
            host = "images.architizer.com" if bld.endswith("1") else "images.divisare.com"
            url = f"https://{host}/x/{bld}/{k}.jpg" + ("?w=10" if host.startswith("images.arch") else "")
            rows.append({"canonical_bld_id": bld, "image_asset_id": f"a|{bld}|{k}", "sort_order": k, "url": url,
                         "provenance": {"representative_pixel_sha256": "ab" * 32}})
            furl = F.ps.fetch_url(F.stratum_of(url), url)
            if c in COLORS:
                payload[furl] = jpeg(1500 if k % 2 else 600, 900, COLORS[c])
            else:
                payload[furl] = c
    p = tmp / "in.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return p, payload


def fake_getter(payload):
    def get(furl):
        v = payload[furl]
        if v in ("http_404", "http_410"):
            raise urllib.error.HTTPError(furl, int(v[-3:]), "x", {}, None)
        if v == "net":
            raise TimeoutError("timed out")
        if v == "decode":
            return b"not an image", 200, "image/jpeg"
        return v, 200, "image/jpeg"
    return get


def runner(out, inp, sel=None, **kw):
    blds = F.load_buildings(inp)
    sel = sel if sel is not None else list(blds)
    args = dict(embedder=FakeEmbedder(), predictor=FakePredictor(), cam_t=0.6, batch=4, getter=kw.pop("getter"),
                rate_interval=0.0, fetch_workers=3, min_free_bytes=0, part_max_images=kw.pop("part_max_images", 6),
                config_sha256="cfgsha", sha_tags={"config": "cfgsha"}, sleep=lambda s: None, log=lambda s: None)
    args.update(kw)
    return F.Runner(out, blds, sel, **args)


def outputs(out):
    return F.read_outputs(out)


SPEC = {"bld_000001": ["red", "blue", "http_404", "green"],
        "bld_000002": ["red"] * 14 + ["blue", "decode"],
        "bld_000003": ["http_410"],
        "bld_001004": ["green", "blue", "net", "red", "red"],
        "bld_000005": ["blue", "blue", "red"]}


# ---------------------------------------------------------------- fetch / normalise
def test_normalise_equals_holdout_fetch_tool(tmp_path, monkeypatch):
    from tools import vnext_wp3_n100_fetch as nf
    cases = [jpeg(800, 600, (200, 10, 10)), jpeg(2000, 1200, (10, 10, 200)), jpeg(700, 1300, 128, mode="L"),
             png_rgba(1100, 500), png_rgba(300, 200)]
    monkeypatch.setattr(nf, "IMG_DIR", tmp_path)
    monkeypatch.setattr(nf, "ROOT", tmp_path)
    for k, data in enumerate(cases):
        class Resp(io.BytesIO):
            status = 200
            headers = {"Content-Type": "image/jpeg"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(nf.urllib.request, "urlopen", lambda req, timeout=60, d=data: Resp(d))
        row = nf.fetch_one({"idx": k, "canonical_bld_id": "b", "stratum": "divisare", "image_asset_id": "a",
                            "url": "https://images.divisare.com/a.jpg", "sort_order": 0}, FakeRL())
        assert row["status"] == "ok"
        nm = F.normalise(data)
        assert nm["saved"] == (tmp_path / Path(row["image_path"]).name).read_bytes()
        assert nm["transform"] == row["transform"] and nm["wh"] == [row["w"], row["h"]]
        assert hashlib.sha256(nm["saved"]).hexdigest() == row["saved_sha256"]
        # idempotent: the saved file of an earlier fetch normalises to itself (offline mode relies on this)
        assert F.normalise(nm["saved"])["saved"] == nm["saved"]


def test_fetch_retries_and_terminal_failures():
    calls = []

    def seq(*outcomes):
        it = iter(outcomes)

        def get(furl):
            calls.append(furl)
            o = next(it)
            if isinstance(o, int):
                raise urllib.error.HTTPError(furl, o, "x", {}, None)
            if o == "net":
                raise ConnectionResetError("reset")
            return o, 200, "image/jpeg"
        return get

    sleeps = []
    rl = FakeRL()
    r = F.fetch_with_retries("u", rl, seq(503, "net", b"ok"), sleeps.append)
    assert r["status"] == "ok" and r["attempts"] == 3 and len(r["prior_attempts"]) == 2 and rl.n == 3
    assert sleeps == list(F.BACKOFF_S)
    for code in (404, 410, 403):
        r = F.fetch_with_retries("u", FakeRL(), seq(code), sleeps.append)
        assert r["status"] == "failed" and r["error_code"] == f"http_{code}" and r["attempts"] == 1
        assert r["retryable"] is False
    r = F.fetch_with_retries("u", FakeRL(), seq("net", "net", "net"), sleeps.append)
    assert r["status"] == "failed" and r["error_code"] == "network_error" and r["attempts"] == F.MAX_ATTEMPTS
    sleeps.clear()
    r = F.fetch_with_retries("u", FakeRL(), seq(429, b"x"), sleeps.append)
    assert r["status"] == "ok" and sleeps == [F.BACKOFF_429_S]


def test_fetch_url_profile():
    assert F.stratum_of("https://images.architizer.com/a/b.jpg?width=1680&quality=60") == "architizer"
    assert F.stratum_of("https://images.divisare.com//images/f_auto/x.jpg") == "divisare"
    u = F.ps.fetch_url("architizer", "https://images.architizer.com/a/b.jpg?width=1680&quality=60")
    assert u.endswith("?width=1024&height=1024&fit=max&quality=85&format=jpg")
    d = "https://images.divisare.com//images/f_auto,q_auto,w_auto/v1/p/1/a.jpg"
    assert F.ps.fetch_url("divisare", d) == d


def test_codex_copy_is_engine_prep_images(tmp_path):
    src = F.normalise(jpeg(2000, 1300, (90, 140, 10)))["saved"]
    (tmp_path / "s.jpg").write_bytes(src)
    for side in (cx.LABEL_MAX_SIDE, cx.COVER_MAX_SIDE):
        d = tmp_path / f"o{side}"
        d.mkdir()
        exp = cx.prep_images([str(tmp_path / "s.jpg")], side, d)[0]
        got = F.codex_copy(src, side, tmp_path / "tmp")
        assert got["bytes"] == exp["path"].read_bytes() and got["sent_wh"] == exp["sent_wh"]
        assert max(got["sent_wh"]) == side
    assert list((tmp_path / "tmp").iterdir()) == []  # temp copy deleted


def test_phash():
    a = Image.open(io.BytesIO(jpeg(900, 600, (200, 30, 30))))
    b = a.resize((450, 300))
    c = Image.open(io.BytesIO(png_rgba(900, 600))).convert("RGB")
    ha, hb, hc = F.phash64(a), F.phash64(b), F.phash64(c)
    assert len(ha) == 16 and ha == F.phash64(a)
    ham = lambda x, y: bin(int(x, 16) ^ int(y, 16)).count("1")  # noqa: E731
    assert ham(ha, hb) <= 6 and ham(ha, hc) > ham(ha, hb)


# ---------------------------------------------------------------- selection / pure logic
def test_selection_order_and_limit():
    blds = [f"bld_{i:06d}" for i in range(50)]
    s = F.select_buildings(blds, None, True, None)
    assert s == sorted(blds, key=lambda b: hashlib.sha256(("vnext-s3-full-v1|" + b).encode()).hexdigest())
    assert F.select_buildings(blds, None, True, 7) == s[:7]
    assert F.select_buildings(blds, None, False, 3) == blds[:3]
    assert F.select_buildings(blds, ["bld_000009", "bld_000002"], False, None) == ["bld_000009", "bld_000002"]
    with pytest.raises(SystemExit):
        F.select_buildings(blds, ["nope"], False, None)
    assert F.shard_of("bld_012345") == "012" and F.shard_of("bld_000001") == "000"


def test_route_threshold_and_prediction():
    P = FakePredictor().predict(np.array([[0.9, 0.1, 0.1, 0.2], [0.1, 0.1, 0.9, 0.2]], np.float32))
    a, b = (F.image_prediction(p, 0.6, F.T_ROUTE) for p in P)
    assert a["labels"]["medium"] == "photograph" and a["labels"]["spatial_context"] == "exterior"
    assert a["routed"] is False and a["tier_v11"] == [1, 0]
    assert b["routed"] is True and b["route_score"] < F.T_ROUTE
    sc = {"scope": {"margin": 0.9347}, "medium": {"margin": 1.0}}
    assert F.route_score(sc) == 0.9347 and not (F.route_score(sc) < F.T_ROUTE)


def test_building_cover_topk():
    def row(i, tier_lab):
        P = FakePredictor().predict(np.array([tier_lab], np.float32))[0]
        return {"img_idx": i, **F.image_prediction(P, 0.6, F.T_ROUTE)}
    red, blue = [0.9, 0.1, 0.1, 0.2], [0.1, 0.1, 0.9, 0.2]
    rows = [row(i, red if i % 3 == 0 else blue) for i in range(20)]
    c = F.building_cover("b", rows, 21, 12, 0.9, 0.02)
    exp = cv.top_k(cv.rank_building([{"idx": r["img_idx"], "labels": r["labels"], "P": r["P"]} for r in rows]), 12)
    assert c["candidate_idx"] == exp and len(exp) == 12 and c["best_tier"] == 1
    assert set(exp[:7]) == {i for i in range(20) if i % 3 == 0}
    small = F.building_cover("b", rows[:5], 5, 12, 0.9, 0.02)
    assert sorted(small["candidate_idx"]) == list(range(5)) and small["all_images_are_candidates"]
    assert F.building_cover("b", [], 3, 12, 0.9, 0.02)["status"] == "no_images"


# ---------------------------------------------------------------- end to end
def test_end_to_end(tmp_path):
    inp, payload = make_input(tmp_path, SPEC)
    out = tmp_path / "out"
    r = runner(out, inp, getter=fake_getter(payload))
    prog = r.run()
    preds, covers, emb = outputs(out)
    n_img = sum(len(v) for v in SPEC.values())
    assert len(preds) == n_img and len({p["img_idx"] for p in preds}) == n_img
    assert sorted(p["img_idx"] for p in preds) == list(range(n_img))
    assert len(covers) == len(SPEC)
    byc = Counter_codes(preds)
    assert byc == {"http_404": 1, "http_410": 1, "decode_error": 1, "network_error": 1}
    ok = [p for p in preds if p["status"] == "ok"]
    assert set(emb) == {p["img_idx"] for p in ok}
    assert all(emb[p["img_idx"]].dtype == np.float16 for p in ok)
    assert all(np.isclose(np.linalg.norm(emb[p["img_idx"]].astype(np.float32)), 1.0, atol=1e-2) for p in ok)
    # routed images (blue) and only them have label copies; candidates have cover copies
    for p in ok:
        assert (p["codex_ready"]["label"] is not None) == p["routed"]
        assert (p["codex_ready"]["cover"] is not None) == p["cover_candidate"]
        for k, c in p["codex_ready"].items():
            if c:
                b = (out / c["path"]).read_bytes()
                assert hashlib.sha256(b).hexdigest() == c["sha256"] and len(b) == c["bytes"]
                assert max(Image.open(io.BytesIO(b)).size) <= (768 if k == "label" else 512)
        assert p["bytes_kept"] == sum(c["bytes"] for c in p["codex_ready"].values() if c)
        assert len(p["phash"]) == 16 and len(p["pixel_sha256"]) == 64 and len(p["fetched_sha256"]) == 64
    assert any(p["routed"] for p in ok) and not all(p["routed"] for p in ok)
    cb = {c["canonical_bld_id"]: c for c in covers}
    assert cb["bld_000002"]["n_candidates"] == 12 and cb["bld_000003"]["status"] == "no_images"
    assert cb["bld_000001"]["all_images_are_candidates"]
    # architizer rows used the architizer query profile
    assert all(p["fetch_url"].endswith("format=jpg") for p in preds if p["stratum"] == "architizer")
    # no originals anywhere: only codex-ready jpgs + part files
    jpgs = list(out.rglob("*.jpg"))
    assert all("codex_ready" in str(j) for j in jpgs)
    assert not (out / "tmp").exists() or list((out / "tmp").iterdir()) == []
    assert prog["totals"]["images"] == n_img and prog["final"]
    assert prog["bytes_kept"]["codex_per_ok_image"] > 0
    # GPU batches are exactly `batch` except the last
    assert all(b == 4 for b in r.embedder.batches[:-1])


def Counter_codes(preds):
    from collections import Counter
    return dict(Counter(p["error_code"] for p in preds if p["status"] != "ok"))


def canon(preds):
    keep = []
    for p in preds:
        q = {k: v for k, v in p.items() if k not in ("emb", "fetch")}
        keep.append(json.dumps(q, sort_keys=True))
    return sorted(keep)


def test_resume_after_crash_no_duplicates(tmp_path):
    inp, payload = make_input(tmp_path, SPEC)
    ref = tmp_path / "ref"
    runner(ref, inp, getter=fake_getter(payload)).run()
    out = tmp_path / "out"
    with pytest.raises(RuntimeError):
        runner(out, inp, getter=fake_getter(payload), part_max_images=1, fail_after_buildings=3).run()
    lines = F.read_jsonl_tolerant(out / "checkpoint.jsonl")
    assert 1 <= len(lines) < len(SPEC)
    # simulate a torn checkpoint tail + an orphan part file from a kill
    with open(out / "checkpoint.jsonl", "a", encoding="utf-8") as fh:
        fh.write('{"part": 99, "buil')
    (out / "parts" / "preds_000099.jsonl").write_text("junk\n", encoding="utf-8")
    r2 = runner(out, inp, getter=fake_getter(payload), part_max_images=1)
    r2.run()
    assert not (out / "parts" / "preds_000099.jsonl").exists()
    preds, covers, _ = outputs(out)
    rp, rc, _ = outputs(ref)
    assert canon(preds) == canon(rp)
    assert sorted(json.dumps(c, sort_keys=True) for c in covers) == sorted(json.dumps(c, sort_keys=True) for c in rc)
    # a third run does nothing
    r3 = runner(out, inp, getter=lambda u: (_ for _ in ()).throw(AssertionError("no fetch expected")))
    r3.run()
    assert len(outputs(out)[0]) == len(preds)


def test_resume_refuses_config_change_and_tampering(tmp_path):
    inp, payload = make_input(tmp_path, {"bld_000002": ["red", "blue"]})
    out = tmp_path / "out"
    runner(out, inp, getter=fake_getter(payload)).run()
    with pytest.raises(SystemExit):
        runner(out, inp, getter=fake_getter(payload), config_sha256="other").run()
    p = next((out / "parts").glob("preds_*.jsonl"))
    p.write_text(p.read_text(encoding="utf-8") + "\n{}", encoding="utf-8")
    with pytest.raises(SystemExit):
        runner(out, inp, getter=fake_getter(payload)).run()


def test_disk_guard_stops_cleanly(tmp_path):
    inp, payload = make_input(tmp_path, SPEC)
    out = tmp_path / "out"
    calls = [0]

    def free(_p):
        calls[0] += 1
        return 10 ** 12 if calls[0] <= 2 else 0
    r = runner(out, inp, getter=fake_getter(payload), min_free_bytes=50 << 30, disk_free=free)
    prog = r.run()
    assert r.stop_reason == "disk_guard" and prog["stop_reason"] == "disk_guard"
    preds, covers, _ = outputs(out)
    done = {c["canonical_bld_id"] for c in covers}
    assert 1 <= len(done) < len(SPEC)
    assert {p["canonical_bld_id"] for p in preds} == done  # whole buildings only
    # restart with space continues the rest
    runner(out, inp, getter=fake_getter(payload)).run()
    assert {c["canonical_bld_id"] for c in outputs(out)[1]} == set(SPEC)


def test_stop_file(tmp_path):
    inp, payload = make_input(tmp_path, SPEC)
    out = tmp_path / "out"
    out.mkdir()
    (out / "STOP").write_text("")
    r = runner(out, inp, getter=fake_getter(payload))
    r.run()
    assert r.stop_reason == "stop_file" and outputs(out)[1] == []


def test_offline_mode_and_compare(tmp_path):
    spec = {"bld_000002": ["red", "blue", "green"], "bld_000005": ["red", "red"]}
    inp, payload = make_input(tmp_path, spec)
    blds = F.load_buildings(inp)
    log, k = [], 0
    for b, items in blds.items():
        for (idx, asset, so, url, _) in items:
            furl = F.ps.fetch_url(F.stratum_of(url), url)
            saved = F.normalise(payload[furl])["saved"]
            p = tmp_path / f"img{k}.jpg"
            p.write_bytes(saved)
            log.append({"idx": k, "canonical_bld_id": b, "image_asset_id": asset, "status": "ok",
                        "image_path": str(p), "fetched_sha256": "f" * 64, "saved_sha256": hashlib.sha256(saved).hexdigest()})
            k += 1
    (tmp_path / "log.jsonl").write_text("".join(json.dumps(r) + "\n" for r in log), encoding="utf-8")
    off = F.offline_map_from_fetch_log(tmp_path / "log.jsonl")
    out_off, out_net = tmp_path / "off", tmp_path / "net"
    runner(out_off, inp, getter=lambda u: (_ for _ in ()).throw(AssertionError("network used")), offline=off).run()
    runner(out_net, inp, getter=fake_getter(payload)).run()
    po, pn = outputs(out_off)[0], outputs(out_net)[0]
    for a, b in zip(sorted(po, key=lambda r: r["img_idx"]), sorted(pn, key=lambda r: r["img_idx"])):
        assert a["pixel_sha256"] == b["pixel_sha256"] and a["labels"] == b["labels"]
        assert a["codex_ready"] == b["codex_ready"]
    # compare_preds against a reference built from the same rows (identity) and a perturbed one
    kmap = {(r["canonical_bld_id"], r["image_asset_id"]): r["idx"] for r in log}
    ref = []
    for r in po:
        ref.append({"idx": kmap[(r["canonical_bld_id"], r["image_asset_id"])], "status": "ok", "labels": dict(r["labels"]),
                    "P": r["P"], "route_score": r["route_score"], "routed_T_primary": r["routed"],
                    "pixel_sha256": r["pixel_sha256"]})
    c = F.compare_preds(po, ref, kmap)
    assert c["label_mismatch_images"] == 0 and c["max_abs_prob_diff"] == 0 and not c["routed_mismatch"]
    ref[0]["labels"]["medium"] = "rendering"
    c = F.compare_preds(po, ref, kmap)
    assert c["label_mismatch_images"] == 1 and c["label_mismatch_by_field"] == {"medium": 1}


def test_load_buildings_rejects_non_contiguous(tmp_path):
    p = tmp_path / "x.jsonl"
    rows = [{"canonical_bld_id": b, "image_asset_id": f"a{i}", "sort_order": i, "url": "https://images.divisare.com/a"}
            for i, b in enumerate(["b1", "b2", "b1"])]
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    with pytest.raises(SystemExit):
        F.load_buildings(p)


# ---------------------------------------------------------------- hardening (2026-10-29)
def outage_getter(payload, start, length):
    """Requests number start .. start+length-1 (global order, incl. breaker probes) fail with a network error."""
    st, lock, base = {"n": 0}, threading.Lock(), fake_getter(payload)

    def get(furl):
        with lock:
            st["n"] += 1
            n = st["n"]
        if start <= n < start + length:
            raise ConnectionResetError("outage")
        return base(furl)
    get.state = st
    return get


def rows_by_bld(preds):
    out = {}
    for p in preds:
        out.setdefault(p["canonical_bld_id"], []).append(p)
    return out


def no_fetch(u):
    raise AssertionError("no fetch expected")


def test_breaker_unit_trip_recover_and_give_up():
    logs = []
    calls = {"n": 0}

    def flaky(url):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise ConnectionResetError("down")
        return b"x", 200, "image/jpeg"
    br = F.CircuitBreaker(threshold=3, getter=flaky, sleep=lambda s: None, log=logs.append, backoff=(1.0,),
                          max_outage_s=100)
    br.record("u_ok", "ok")
    br.record("u1", "fail")
    br.record("u2", "response")  # a 404 answer resets the run of failures
    assert br.consecutive == 0 and not br.tripped
    for _ in range(3):
        br.record("u1", "fail")
    assert br.generation == 1
    assert br.wait_healthy() is True  # 2 failed probes of u_ok, then recovered
    o = br.state()["outages"][0]
    assert o["recovered_at"] and o["probes"] == 3 and not o["gave_up"] and br.consecutive == 0

    def down(u):
        raise TimeoutError("down")
    dead = F.CircuitBreaker(threshold=2, getter=down, sleep=lambda s: None, log=logs.append, backoff=(1.0,),
                            max_outage_s=3)
    dead.record("a", "ok")
    dead.record("a", "fail")
    dead.record("a", "fail")
    assert dead.wait_healthy() is False and dead.dead and dead.state()["outages"][0]["gave_up"]
    r = F.fetch_with_retries("a", FakeRL(), lambda u: (b"x", 200, "x"), lambda s: None, breaker=dead)
    assert r["status"] == "failed" and r["error_code"] == "breaker_abort" and r["retryable"] is True
    # a stop request while paused aborts the waiters
    stop = {"v": False}
    st = F.CircuitBreaker(threshold=1, getter=down, sleep=lambda s: time.sleep(0.01), log=logs.append,
                          backoff=(1.0,), max_outage_s=1e9, stop_check=lambda: stop["v"])
    st.record("a", "fail")
    stop["v"] = True
    assert st.wait_healthy() is False


def test_outage_requeued_outputs_equal_healthy_run(tmp_path):
    inp, payload = make_input(tmp_path, SPEC)
    ref = tmp_path / "ref"
    runner(ref, inp, getter=fake_getter(payload)).run()
    rp, rc, _ = outputs(ref)
    # the same outage without a breaker (old behaviour): outage failures get checkpointed as failed rows
    nob = tmp_path / "nobreaker"
    runner(nob, inp, getter=outage_getter(payload, 8, 40), breaker_threshold=0).run()
    assert sum(p.get("error_code") == "network_error" for p in outputs(nob)[0]) > 1
    # with the breaker: paused, probed, re-queued -> identical outputs to the healthy run
    out = tmp_path / "out"
    r = runner(out, inp, getter=outage_getter(payload, 8, 40), breaker_threshold=5, breaker_backoff=(0.0,))
    prog = r.run()
    preds, covers, _ = outputs(out)
    assert canon(preds) == canon(rp)
    assert sorted(json.dumps(c, sort_keys=True) for c in covers) == sorted(json.dumps(c, sort_keys=True) for c in rc)
    st = r.breaker.state()
    assert st["trips"] >= 1 and all(o["recovered_at"] for o in st["outages"]) and not st["dead"]
    assert prog["breaker"]["trips"] == st["trips"] and r.stop_reason is None


def test_outage_give_up_does_not_checkpoint_outage_failures(tmp_path):
    inp, payload = make_input(tmp_path, SPEC)
    ref = tmp_path / "ref"
    runner(ref, inp, getter=fake_getter(payload)).run()
    rp = rows_by_bld(outputs(ref)[0])
    out = tmp_path / "out"
    r = runner(out, inp, getter=outage_getter(payload, 8, 10 ** 9), breaker_threshold=5, breaker_backoff=(1.0,),
               breaker_max_outage_s=3.0, part_max_images=1)
    prog = r.run()
    assert r.stop_reason == "network_outage" and prog["stop_reason"] == "network_outage"
    assert r.breaker.dead and r.n_dropped >= 1
    preds, covers, _ = outputs(out)
    got = rows_by_bld(preds)
    assert len(got) < len(SPEC)
    assert all(p.get("error_code") != "breaker_abort" for p in preds)
    for b, rows in got.items():  # every checkpointed building is exactly its healthy result
        assert canon(rows) == canon(rp[b])
    # resume after the outage: the dropped buildings are redone, final outputs == healthy run
    runner(out, inp, getter=fake_getter(payload)).run()
    assert canon(outputs(out)[0]) == canon(outputs(ref)[0])


def test_torn_first_checkpoint_line(tmp_path):
    inp, payload = make_input(tmp_path, SPEC)
    ref = tmp_path / "ref"
    runner(ref, inp, getter=fake_getter(payload)).run()
    out = tmp_path / "out"
    runner(out, inp, getter=fake_getter(payload), part_max_images=1).run()
    ck = out / "checkpoint.jsonl"
    first = ck.read_text(encoding="utf-8").splitlines()[0]
    ck.write_text(first[:40], encoding="utf-8")  # killed while appending the FIRST line: only a torn line on disk
    assert F.read_jsonl_tolerant(ck) == []
    runner(out, inp, getter=fake_getter(payload), part_max_images=1, fsync_copies=True).run()
    lines = F.read_jsonl_tolerant(ck)
    raw = [x for x in ck.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(raw) == len(lines) >= 2 and lines[0]["part"] == 1  # torn line gone, appends start on a fresh line
    assert canon(outputs(out)[0]) == canon(outputs(ref)[0])
    runner(out, inp, getter=no_fetch).run()  # next resume is clean (no JSONDecodeError, nothing to do)
    # a complete last line that lost its newline is repaired before the next append
    out2 = tmp_path / "out2"
    sel = list(F.load_buildings(inp))
    runner(out2, inp, sel=sel[:2], getter=fake_getter(payload)).run()
    ck2 = out2 / "checkpoint.jsonl"
    ck2.write_text(ck2.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")
    runner(out2, inp, getter=fake_getter(payload)).run()
    assert canon(outputs(out2)[0]) == canon(outputs(ref)[0])
    runner(out2, inp, getter=no_fetch).run()


def test_building_stats_equal_checkpoint_stats(tmp_path):
    inp, payload = make_input(tmp_path, SPEC)
    out = tmp_path / "out"
    runner(out, inp, getter=fake_getter(payload), part_max_images=1).run()
    preds = rows_by_bld(outputs(out)[0])
    for L in F.read_jsonl_tolerant(out / "checkpoint.jsonl"):
        s = Counter()
        for b in L["buildings"]:
            s.update(F.building_stats(preds[b]))
        exp = {k: v for k, v in L["stats"].items() if k not in ("preds_bytes", "emb_bytes")}
        assert {k: v for k, v in s.items() if v or k in exp} == exp


def test_retry_failed_supersedes_and_latest_loader(tmp_path):
    spec = dict(SPEC)
    spec["bld_000005"] = ["blue", "net", "red"]
    spec["bld_000006"] = ["red", "http_503"]
    inp, payload = make_input(tmp_path, spec)

    def getter503(p):
        base = fake_getter(p)

        def g(u):
            if p[u] == "http_503":
                raise urllib.error.HTTPError(u, 503, "x", {}, None)
            return base(u)
        return g
    out = tmp_path / "out"
    runner(out, inp, getter=getter503(payload)).run()
    before_preds, _, _ = outputs(out)
    n_img = sum(len(v) for v in spec.values())
    assert len(before_preds) == n_img
    sel, sup = F.retry_selection(out)
    # retryable only: network (bld_001004, bld_000005) + 5xx (bld_000006); never 404 / 410 / decode
    assert sorted(sel) == ["bld_000005", "bld_000006", "bld_001004"]
    assert sorted(F.retry_selection(out, {"http_503"})[0]) == ["bld_000006"]
    red = jpeg(600, 900, COLORS["red"])
    healed = {u: (red if isinstance(v, str) and v in ("net", "http_503") else v) for u, v in payload.items()}
    ref = tmp_path / "ref"
    runner(ref, inp, getter=fake_getter(healed)).run()
    old_rows = rows_by_bld(before_preds)
    r = runner(out, inp, sel=sel, getter=fake_getter(healed), retry_tag="retryT", superseded=sup)
    prog = r.run()
    preds, covers, emb = F.load_latest(out)
    rp, rc, _ = outputs(ref)
    assert len(preds) == n_img and len({p["img_idx"] for p in preds}) == n_img and len(covers) == len(spec)
    assert not any(p.get("error_code") in ("network_error", "http_503") for p in preds)
    strip = ("emb", "fetch", "codex_ready", "retry_of_part")

    def key(rows):
        return sorted(json.dumps({k: v for k, v in p.items() if k not in strip}, sort_keys=True) for p in rows)
    assert key(preds) == key(rp)
    refm = {p["img_idx"]: p for p in rp}
    for p in preds:
        if p["canonical_bld_id"] in sel:
            assert p["retry_of_part"] == sup[p["canonical_bld_id"]]["part"]
            for k, c in (p.get("codex_ready") or {}).items():
                if c:
                    assert c["path"].endswith(".retryT.jpg")
                    assert c["sha256"] == refm[p["img_idx"]]["codex_ready"][k]["sha256"]
                    assert hashlib.sha256((out / c["path"]).read_bytes()).hexdigest() == c["sha256"]
        else:
            assert "retry_of_part" not in p and p == next(q for q in old_rows[p["canonical_bld_id"]]
                                                          if q["img_idx"] == p["img_idx"])
    assert set(emb) == {p["img_idx"] for p in preds if p["status"] == "ok"}
    # superseded records stay on disk untouched (old copies still match their old rows)
    raw = []
    for L in F.read_jsonl_tolerant(out / "checkpoint.jsonl"):
        raw += F.read_jsonl_tolerant(out / f"parts/preds_{L['part']:06d}.jsonl")
    assert len(raw) == n_img + sum(len(old_rows[b]) for b in sel)
    for b in sel:
        for p in old_rows[b]:
            for c in (p.get("codex_ready") or {}).values():
                if c:
                    assert hashlib.sha256((out / c["path"]).read_bytes()).hexdigest() == c["sha256"]
    # logical totals (superseded stats subtracted) == the healed run's totals
    ref_tot = Counter()
    for L in F.read_jsonl_tolerant(ref / "checkpoint.jsonl"):
        ref_tot.update(L["stats"])
    for k in ("buildings", "images", "ok", "failed", "routed", "label_copies", "cover_copies", "label_bytes",
              "cover_bytes"):
        assert prog["totals"][k] == ref_tot[k], k
    lines = F.read_jsonl_tolerant(out / "checkpoint.jsonl")
    assert all(set(L["supersedes"]) == set(L["buildings"]) for L in lines if L.get("retry_pass"))
    # a normal resume accepts the superseding parts and does nothing; a second retry pass finds nothing
    runner(out, inp, getter=no_fetch).run()
    assert F.retry_selection(out) == ([], {})
    assert F.read_outputs is F.load_latest


def test_resume_rejects_retry_line_without_base(tmp_path):
    inp, payload = make_input(tmp_path, {"bld_000002": ["red"]})
    out = tmp_path / "out"
    runner(out, inp, getter=fake_getter(payload)).run()
    ck = out / "checkpoint.jsonl"
    L = F.read_jsonl_tolerant(ck)[0]
    bad = dict(L, part=2, retry_pass="retryX", buildings=["bld_999999"], supersedes={"bld_999999": 1}, files={})
    with open(ck, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(bad) + "\n")
    with pytest.raises(SystemExit):
        runner(out, inp, getter=fake_getter(payload)).run()


def test_retry_runner_requires_superseded(tmp_path):
    inp, payload = make_input(tmp_path, {"bld_000002": ["red"]})
    with pytest.raises(ValueError):
        runner(tmp_path / "o", inp, getter=fake_getter(payload), retry_tag="r", superseded={})


def test_live_run_check(tmp_path):
    out = tmp_path / "o"
    out.mkdir()
    assert F.live_run_check(out) is None
    (out / "runs.jsonl").write_text(json.dumps({"event": "start"}) + "\n", encoding="utf-8")
    assert "another run may be live" in F.live_run_check(out)
    assert F.live_run_check(out, now=time.time() + F.LIVE_WINDOW_S + 5) is None  # stale (hard kill long ago)
    with open(out / "runs.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event": "end"}) + "\n")
    assert F.live_run_check(out) is None
    inp, payload = make_input(tmp_path, {"bld_000002": ["red"]})
    runner(out, inp, getter=fake_getter(payload)).run()  # a Runner writes a heartbeat while it runs
    hb = json.loads((out / "heartbeat.json").read_text(encoding="utf-8"))
    assert hb["pid"] > 0 and hb["breaker"]["trips"] == 0

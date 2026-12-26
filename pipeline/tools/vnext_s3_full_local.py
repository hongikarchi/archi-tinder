#!/usr/bin/env python3
"""vNext S3 full local half: fetch -> SigLIP-2 -> frozen probe v1 -> routing + covers v1.1 rank, ALL buildings.

Input (read-only): data/canonical/vnext_s6_lite_building_images_v1.jsonl (one row per building image, serving
`url`; rows are contiguous per building and sorted by sort_order). Image key `img_idx` = 0-based row number of
the image in that file (stable for a given input SHA, recorded in the run manifest).

Per building (streaming, building granularity):
  fetch    every image with the validated WP3 profile `vnext-wp3-fetch-v1` (tools/vnext_wp3_pool_sample.fetch_url:
           Architizer query -> ?width=1024&height=1024&fit=max&quality=85&format=jpg, Divisare as-is; same UA/Accept
           headers, timeout 60 s), one global rate limiter (0.25 s between request starts => <= 4 rps), retryable
           failures (5xx / 429 / network) retried with backoff up to MAX_ATTEMPTS, 4xx (404/410...) terminal; every
           failure is an explicit row. Normalisation == the holdout fetch tools (verbatim when the source is an RGB
           JPEG <= 1024, else RGB + LANCZOS thumbnail 1024 + JPEG q92) but IN MEMORY: originals never touch disk.
  hashes   fetched_sha256 (raw response bytes) + pixel_sha256 (normalised JPEG bytes == `saved_sha256` of the earlier
           fetch logs / `pixel_sha256` of local_pred.jsonl) + phash (64-bit DCT pHash of the normalised image).
  embed    google/siglip2-so400m-patch14-384 via the unchanged tools/vnext_s3_local_engine functions (squash resize
           384 bilinear, fp16 forward, L2), GPU batches of exactly 32 in stream order (== tools/vnext_wp3_n100_local.py).
  probe    frozen probe v1 `hybrid_emb_zs2` (pickle SHA from the N100 pre-registration, fail-closed), zs2 logits from
           exp_v2 text embeddings + config v2, tools/vnext_wp3_probe_v1.cascade with scope mode `scope` and the pickle's
           camera abstention t (0.6) == tools/vnext_wp3_n100_local.py.
  route    routed = min(scope margin, medium margin) < 0.9347 (pre-registered T_primary).
  covers   COVERS v1.1 local tier rank (tools/vnext_wp3_cover_v11_local.rank_building) -> top-12 candidates
           (galleries <= 12: all ok images); the N100 s5 local-confidence rule is reported alongside.
  keep     ONLY codex-ready copies made by the codex engine's own transform (tools/vnext_s3_codex_engine.prep_images:
           label = max768 JPEG q80 for routed images, cover = max512 JPEG q80 for the cover candidates), so the stored
           bytes are exactly what `codex exec` would be sent. The engine reads a file, so the normalised JPEG is
           written to a private temp dir that is deleted right after the call.

Outputs (--out-dir, default data/s3_full_v1/, gitignored):
  parts/preds_<part>.jsonl     per-image rows (labels, P, margins, routed, SHAs, fetch status, codex-ready paths)
  parts/covers_<part>.jsonl    per-building cover rank rows
  emb/emb_<part>.npy (+ .index.json)  fp16 L2-normalised embeddings, row order = ok rows of the part
  codex_ready/{label,cover}/<shard>/<bld>_<img_idx>.jpg
  checkpoint.jsonl             one line per durable part (buildings + file SHAs); the resume source of truth
  run_manifest.json, runs.jsonl, progress.json
Resume: a building is done iff it is in a checkpointed part. Part files are written tmp+fsync+os.replace before the
checkpoint line; un-checkpointed part files (crash) are deleted on restart and their buildings redone, so rows are
never duplicated. A STOP file in the out dir or Ctrl+C stops cleanly (in-flight buildings finish and are flushed).
Disk guard: no new building starts when free space on the out-dir drive < --min-free-gb (default 50).

Hardening (2026-10-29; per-image outputs of healthy fetches, config SHA and part formats unchanged, fields additive):
  * circuit breaker: --breaker-threshold (20) consecutive retryable request failures across all workers pause every
    fetch; a known-good URL is probed with backoff (5 s .. 300 s) for up to --breaker-max-hours (12 h). Outage-related
    final failures are re-fetched after recovery (rows get fetch.breaker_requeues); if the breaker gives up, buildings
    caught in the outage are NOT checkpointed (redone next run) and the run stops cleanly (stop_reason network_outage,
    exit 3).
  * --retry-failed --out-dir D: every checkpointed building whose latest record has a retryable failed row is
    re-fetched + recomputed as a whole into new parts; their checkpoint lines carry retry_pass / supersedes /
    superseded_stats and copies get a `.<retry_pass>` file suffix (old copies stay valid for the old records).
    Readers MUST use load_latest() (latest record per building). Non-retryable failures (404/410/4xx/decode) are never
    retried. Resume-safe: an interrupted pass is simply run again.
  * torn FIRST checkpoint line / last line without newline is cleaned on resume; --fsync-copies; runs.jsonl and the
    manifest record the invocation (fetch workers, tool SHA, argv); heartbeat.json + a live-run check refuse a second
    concurrent invocation on the same out dir (--skip-live-check after a hard kill).

Consistency mode (--consistency-n100): the 100 WP3 N100 holdout buildings in manifest order, images read offline
from data/smoke_vnext/wp3_n100_v1/images via its fetch_log (no network), then compared with the frozen
local_pred.jsonl / emb.npy / covers v1.1 local_tier_rank.jsonl, and every codex-ready copy is checked byte-for-byte
against cx.prep_images run on the original N100 image file (+ sent_bytes of the logged codex calls).

No codex / LLM / vision-API calls, no Neon/R2. Run in the vision venv (torch, transformers, scikit-learn).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as fwait
from pathlib import Path
from urllib.parse import urlsplit

os.environ.setdefault("HF_HUB_OFFLINE", "1")

import numpy as np  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import vnext_wp3_pool_sample as ps  # noqa: E402  (fetch_url / RateLimiter / UA / profile constants, unchanged)
from tools import vnext_s3_codex_engine as cx  # noqa: E402  (prep_images = codex transform, unchanged)
from tools import vnext_wp3_cover_v11_local as cv  # noqa: E402  (COVERS v1.1 tier rank, unchanged)
from tools import vnext_wp3_n100_cover_calib as cc  # noqa: E402  (s5 cover score + N100 confidence rule)
from tools import vnext_wp3_probe_v1 as pv  # noqa: E402  (features / proba / cascade / tier, unchanged)

VERSION = "vnext-s3-full-local-v1"
INPUT = ROOT / "data/canonical/vnext_s6_lite_building_images_v1.jsonl"
DEFAULT_OUT = ROOT / "data/s3_full_v1"
N100 = ROOT / "data/smoke_vnext/wp3_n100_v1"
PREREG = N100 / "preregistration.json"
PREREG_SHA = N100 / "preregistration.sha256"
HOLDOUT_MANIFEST = ROOT / "data/smoke_vnext/wp3_pool_v1/holdout_n100_manifest.json"
COVER_V11 = ROOT / "data/smoke_vnext/wp3_cover_v11_v1"
EXP2 = ROOT / "data/smoke_vnext/wp3_n10_v1/exp_v2"
CFG1 = ROOT / "tools/vnext_s3_local_engine_config_v1.json"
LOCAL_ENGINE = ROOT / "tools/vnext_s3_local_engine.py"
CODEX_ENGINE = ROOT / "tools/vnext_s3_codex_engine.py"
ORDER_SALT = "vnext-s3-full-v1|"
T_ROUTE = 0.9347
K_COVER = cv.K_PREREG  # 12
BATCH = 32
MIN_FREE_GB = 50
FETCH_WORKERS = 6
MAX_ATTEMPTS = 3
BACKOFF_S = (2.0, 8.0)
BACKOFF_429_S = 30.0
PART_MAX_IMAGES = 2048
PART_MAX_SECONDS = 600.0
# outage circuit breaker (hardening 2026-10-29; does not change any per-image output of a healthy fetch)
BREAKER_THRESHOLD = 20  # consecutive retryable request failures (network / 5xx / 429) across all workers -> trip
BREAKER_BACKOFF_S = (5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0)  # probe backoff while tripped (then 300 s)
BREAKER_MAX_OUTAGE_H = 12.0  # give up (clean stop, stop_reason network_outage) after this much probing
BREAKER_MAX_REQUEUES = 5  # per image: outage-related retryable failures re-fetched after recovery at most this often
LIVE_WINDOW_S = 900  # another invocation is presumed live if it touched the out dir this recently without an end event
ACCEPT = "image/jpeg,image/png,image/webp,image/*;q=0.8,*/*;q=0.5"
PHASH_VERSION = "phash-dct64-v1 (L, 32x32 LANCZOS, unnormalised 2D DCT-II, top-left 8x8 > median; imagehash.phash algorithm)"
NORMALISE = "vnext-wp3-fetch-v1 normalisation: verbatim RGB JPEG <= 1024 else RGB(white bg) + LANCZOS thumbnail 1024 + JPEG q92"


# ====================================================================== small helpers
def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def rel(p: Path) -> str:
    try:
        return str(Path(p).resolve().relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(p).replace("\\", "/")


def now_s() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def dumps(o) -> str:
    return json.dumps(o, ensure_ascii=False, sort_keys=True)


def atomic_write_bytes(p: Path, data: bytes, fsync: bool = False) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".tmp{os.getpid()}_{threading.get_ident()}")
    with open(tmp, "wb") as fh:
        fh.write(data)
        if fsync:
            fh.flush()
            os.fsync(fh.fileno())
    os.replace(tmp, p)


def atomic_write_json(p: Path, obj, fsync: bool = False) -> None:
    atomic_write_bytes(p, json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8"), fsync=fsync)


def atomic_write_text(p: Path, text: str, fsync: bool = True) -> None:
    """Text-mode (platform newline) atomic write: same line endings as the text-mode checkpoint appends."""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".tmp{os.getpid()}_{threading.get_ident()}")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        if fsync:
            fh.flush()
            os.fsync(fh.fileno())
    os.replace(tmp, p)


def read_jsonl_tolerant(p: Path) -> list[dict]:
    """JSONL rows; a torn (unparseable) LAST line from a crash is ignored, any other bad line is an error."""
    if not p.exists():
        return []
    lines = p.read_text(encoding="utf-8").splitlines()
    out = []
    for k, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            if k == len(lines) - 1:
                break
            raise
    return out


def shard_of(bld: str) -> str:
    tail = bld.rsplit("_", 1)[-1]
    return f"{int(tail) // 1000:03d}" if tail.isdigit() else "x" + sha256_bytes(bld.encode())[:3]


def order_key(bld: str) -> str:
    return sha256_bytes((ORDER_SALT + bld).encode())


def stratum_of(url: str) -> str:
    return ps.HOSTS.get(urlsplit(url).hostname or "", "unknown")


# ====================================================================== input / selection
def load_buildings(path: Path) -> dict[str, list[tuple]]:
    """{bld: [(img_idx, image_asset_id, sort_order, url, s2_representative_pixel_sha256), ...]} in file order."""
    out: dict[str, list[tuple]] = {}
    last = None
    with open(path, encoding="utf-8") as fh:
        n = -1
        for line in fh:
            if not line.strip():
                continue
            n += 1
            r = json.loads(line)
            b = r["canonical_bld_id"]
            if b != last and b in out:
                raise SystemExit(f"input rows of {b} are not contiguous (row {n})")
            last = b
            prov = r.get("provenance") or {}
            out.setdefault(b, []).append((n, r["image_asset_id"], r["sort_order"], r["url"],
                                          prov.get("representative_pixel_sha256")))
    return out


def read_buildings_file(p: Path) -> list[str]:
    txt = Path(p).read_text(encoding="utf-8")
    if Path(p).suffix.lower() == ".json":
        obj = json.loads(txt)
        if isinstance(obj, dict):
            obj = obj.get("buildings", obj.get("canonical_bld_ids", []))
        return [x["canonical_bld_id"] if isinstance(x, dict) else str(x) for x in obj]
    return [x.strip() for x in txt.splitlines() if x.strip() and not x.startswith("#")]


def select_buildings(all_blds: list[str], buildings_file: list[str] | None, seed_order: bool,
                     limit: int | None) -> list[str]:
    """Selection = (buildings-file order, or input order) -> optional deterministic shuffle -> first N.
    Depends only on the arguments, never on progress, so a restart continues the same selection."""
    if buildings_file is not None:
        known = set(all_blds)
        missing = [b for b in buildings_file if b not in known]
        if missing:
            raise SystemExit(f"{len(missing)} buildings-file ids not in the input, e.g. {missing[:3]}")
        if len(set(buildings_file)) != len(buildings_file):
            raise SystemExit("duplicate ids in buildings-file")
        sel = list(buildings_file)
    else:
        sel = list(all_blds)
    if seed_order:
        sel.sort(key=order_key)
    if limit is not None:
        sel = sel[:limit]
    return sel


# ====================================================================== fetch + normalise (in memory)
def _err(e: BaseException) -> str:
    """repr without memory addresses (deterministic rows across reruns)."""
    import re
    return re.sub(r" at 0x[0-9a-fA-F]+", "", repr(e))[:300]


def http_get(furl: str):
    req = urllib.request.Request(furl, headers={"User-Agent": ps.UA, "Accept": ACCEPT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read(), resp.status, resp.headers.get("Content-Type")


class CircuitBreaker:
    """Global outage guard shared by every fetch worker.

    `record` is called after every request: a retryable failure (network / 5xx / 429) increments one consecutive
    counter across all workers, any other response (ok, 404, ...) resets it. At `threshold` consecutive failures the
    breaker trips: `wait_healthy` (called before every request) blocks all workers, and one probe thread re-requests
    a known-good URL (`probe_url`, else the last URL that fetched ok, else the URL that tripped it) with backoff until
    it answers (recovered: workers continue) or `max_outage_s` of probing has passed (dead: workers abort, the run
    stops cleanly). `outage_related(g0)` decides whether a final retryable failure belongs to an outage (the breaker
    tripped since g0, or one probe of the known-good URL fails); such images are re-fetched after recovery instead
    of being checkpointed as failed. A healthy fetch never waits and its row is unchanged."""

    def __init__(self, threshold: int = BREAKER_THRESHOLD, getter=None, rl=None, sleep=time.sleep, log=print,
                 backoff=BREAKER_BACKOFF_S, max_outage_s: float = BREAKER_MAX_OUTAGE_H * 3600,
                 probe_url: str | None = None, stop_check=None):
        self.threshold, self.getter, self.rl, self.sleep, self.log = threshold, getter or http_get, rl, sleep, log
        self.backoff, self.max_outage_s = tuple(backoff), float(max_outage_s)
        self.probe_url, self.last_ok_url, self.trip_url = probe_url, None, None
        self.stop_check = stop_check or (lambda: False)
        self.lock = threading.Lock()
        self.healthy = threading.Event()
        self.healthy.set()
        self.consecutive = 0
        self.generation = 0
        self.tripped = False
        self.dead = False
        self.outages: list[dict] = []
        self.n_requeued = 0
        self.n_probes = 0

    def record(self, furl: str, outcome: str) -> None:
        """outcome: 'ok' (data), 'response' (non-retryable HTTP answer), 'fail' (retryable failure)."""
        with self.lock:
            if outcome != "fail":
                self.consecutive = 0
                if outcome == "ok":
                    self.last_ok_url = furl
                return
            self.consecutive += 1
            if self.consecutive >= self.threshold and not self.tripped and not self.dead:
                self.tripped = True
                self.generation += 1
                self.trip_url = furl
                self.healthy.clear()
                o = {"tripped_at": now_s(), "consecutive_failures": self.consecutive, "probes": 0,
                     "recovered_at": None, "waited_s": 0.0, "gave_up": False}
                self.outages.append(o)
                threading.Thread(target=self._probe_loop, args=(o,), daemon=True, name="breaker-probe").start()

    def target(self) -> str | None:
        return self.probe_url or self.last_ok_url or self.trip_url

    def probe(self) -> bool:
        """One request to the known-good URL (through the global rate limiter); True = the network answers."""
        url = self.target()
        if url is None:
            return False
        if self.rl is not None:
            self.rl.wait()
        self.n_probes += 1
        try:
            self.getter(url)
            return True
        except urllib.error.HTTPError as e:
            try:
                e.close()
            except Exception:  # noqa: BLE001
                pass
            return not (e.code >= 500 or e.code == 429)
        except Exception:  # noqa: BLE001
            return False

    def _probe_loop(self, o: dict) -> None:
        self.log(f"[{now_s()}] circuit breaker TRIPPED after {o['consecutive_failures']} consecutive retryable "
                 f"failures - all fetching paused, probing {self.target()}")
        waited, k = 0.0, 0
        while True:
            if self.stop_check():
                return  # stop requested while paused: waiters abort on their own, the run ends
            b = self.backoff[min(k, len(self.backoff) - 1)]
            if waited + b > self.max_outage_s:
                with self.lock:
                    self.dead = True
                    o.update(gave_up=True, waited_s=waited, probes=k)
                    self.healthy.set()  # release waiters; they see `dead` and abort
                self.log(f"[{now_s()}] circuit breaker: no recovery after {waited / 3600:.2f} h - giving up (clean stop)")
                return
            self.sleep(b)
            waited += b
            k += 1
            ok = self.probe()
            with self.lock:
                o.update(probes=k, waited_s=waited)
                if ok:
                    self.tripped = False
                    self.consecutive = 0
                    o["recovered_at"] = now_s()
                    self.healthy.set()
            if ok:
                self.log(f"[{now_s()}] circuit breaker recovered after {waited:.0f} s ({k} probes) - fetching resumes")
                return

    def wait_healthy(self) -> bool:
        """Block while tripped. False = abort (breaker gave up, or a stop was requested during the outage)."""
        while True:
            if self.dead:
                return False
            if self.healthy.is_set():
                return True
            if self.stop_check():
                return False
            self.healthy.wait(1.0)

    def outage_related(self, g0: int) -> bool:
        if self.generation != g0 or self.tripped or self.dead:
            return True
        if self.target() is None:
            return False
        ok = self.probe()
        self.record(self.target(), "response" if ok else "fail")
        return not ok

    def state(self) -> dict:
        with self.lock:
            return {"threshold": self.threshold, "tripped": self.tripped, "dead": self.dead,
                    "consecutive": self.consecutive, "trips": self.generation, "requeued_images": self.n_requeued,
                    "probes": self.n_probes, "outages": [dict(o) for o in self.outages]}


def fetch_with_retries(furl: str, rl, getter=http_get, sleep=time.sleep, max_attempts: int = MAX_ATTEMPTS,
                       breaker: CircuitBreaker | None = None) -> dict:
    """-> {status ok, data, http_status, content_type, requested_at, attempts, prior_attempts} or a failed dict.
    With a breaker: every request first waits while the breaker is tripped (error_code breaker_abort if it gives up
    or a stop is requested meanwhile) and reports its outcome to it. Rows of healthy fetches are unchanged."""
    prior = []
    for a in range(1, max_attempts + 1):
        if breaker is not None and not breaker.wait_healthy():
            return {"status": "failed", "error_code": "breaker_abort", "retryable": True, "requested_at": now_s(),
                    "attempts": a - 1, "prior_attempts": prior}
        rl.wait()
        t = now_s()
        try:
            data, st, ct = getter(furl)
            if breaker is not None:
                breaker.record(furl, "ok")
            return {"status": "ok", "data": data, "http_status": st, "content_type": ct, "requested_at": t,
                    "attempts": a, "prior_attempts": prior}
        except urllib.error.HTTPError as e:
            rec = {"error_code": f"http_{e.code}", "http_status": e.code,
                   "retryable": e.code >= 500 or e.code == 429, "requested_at": t}
            try:
                e.close()
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:  # network / timeout
            rec = {"error_code": "network_error", "error": _err(e), "retryable": True, "requested_at": t}
        if breaker is not None:
            breaker.record(furl, "fail" if rec["retryable"] else "response")
        if not rec["retryable"] or a == max_attempts:
            return {"status": "failed", **rec, "attempts": a, "prior_attempts": prior}
        prior.append(rec)
        wait = BACKOFF_S[min(a - 1, len(BACKOFF_S) - 1)]
        if rec.get("http_status") == 429:
            wait = max(wait, BACKOFF_429_S)
        sleep(wait)
    raise AssertionError("unreachable")


def normalise(data: bytes) -> dict:
    """In-memory replica of the holdout fetch tools' saved-file transform (vnext_wp3_n100_fetch.fetch_one)."""
    from PIL import Image
    img = Image.open(io.BytesIO(data))
    fmt = img.format
    img.load()
    ow, oh = img.size
    orig_mode = img.mode
    if img.mode != "RGB":
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGBA")
            bg = Image.new("RGB", img.size, (255, 255, 255))
            bg.paste(img, mask=img.split()[-1])
            img = bg
        else:
            img = img.convert("RGB")
    if max(img.size) > ps.MAX_SIDE:
        img.thumbnail((ps.MAX_SIDE, ps.MAX_SIDE), Image.Resampling.LANCZOS)
    if fmt == "JPEG" and max(ow, oh) <= ps.MAX_SIDE and orig_mode == "RGB":
        saved, transform = data, "verbatim_jpeg"
    else:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=92)
        saved, transform = buf.getvalue(), "pil_convert_rgb_thumbnail1024_q92"
    return {"saved": saved, "transform": transform, "source_format": fmt, "orig_wh": [ow, oh],
            "wh": list(img.size)}


_DCT32 = None


def phash64(img) -> str:
    """64-bit perceptual hash (imagehash.phash algorithm, hash_size 8, highfreq_factor 4) as 16 hex chars."""
    global _DCT32
    from PIL import Image
    if _DCT32 is None:
        n = np.arange(32)
        _DCT32 = 2.0 * np.cos(np.pi * np.outer(n, 2 * n + 1) / 64.0)  # C[k, n], scipy dct type II (unnormalised)
    g = np.asarray(img.convert("L").resize((32, 32), Image.Resampling.LANCZOS), dtype=np.float64)
    d = (_DCT32 @ g @ _DCT32.T)[:8, :8]
    bits = (d > np.median(d)).flatten()
    v = 0
    for bit in bits:
        v = (v << 1) | int(bit)
    return f"{v:016x}"


def codex_copy(saved: bytes, max_side: int, tmp_root: Path) -> dict:
    """Bytes the codex engine would send for this image (cx.prep_images on a private temp copy, deleted at once)."""
    tmp_root.mkdir(parents=True, exist_ok=True)
    d = Path(tempfile.mkdtemp(prefix="cx_", dir=tmp_root))
    try:
        src = d / "src.jpg"
        src.write_bytes(saved)
        out = d / "out"
        out.mkdir()
        p = cx.prep_images([str(src)], max_side, out)[0]
        b = p["path"].read_bytes()
        return {"bytes": b, "src_wh": p["src_wh"], "sent_wh": p["sent_wh"]}
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ====================================================================== per-image record logic (pure)
def route_score(sc: dict) -> float:
    return round(min(sc["scope"]["margin"], sc["medium"]["margin"]), 6)


def image_prediction(P: dict, cam_t: float, t_route: float) -> dict:
    """Frozen probe outputs of one image == tools/vnext_wp3_n100_local.py rows (+ COVERS v1.1 tier)."""
    lab, sc, _ = pv.cascade(P, cam_t, "scope")
    rs = route_score(sc)
    Pr = {h: {k: round(v, 6) for k, v in P[h].items()} for h in pv.HEADS}
    t11 = cv.tier_v11(lab)
    return {"labels": lab, "scores": sc, "route_score": rs, "routed": bool(rs < t_route),
            "cover_scores": {k: round(v, 6) for k, v in cc.cover_scores(P).items()},
            "tier": pv.tier(lab), "tier_v11": list(t11) if t11 else None, "P": Pr}


def building_cover(bld: str, ok_rows: list[dict], n_images: int, k: int, A: float, M: float) -> dict:
    """COVERS v1.1 local tier rank + top-k candidates (all when gallery <= k) + N100 s5 confidence rule."""
    recs = [{"idx": r["img_idx"], "labels": r["labels"], "P": r["P"]} for r in ok_rows]
    ranked = cv.rank_building(recs)
    cand = cv.top_k(ranked, k)
    rk = cc.rank_building([{"idx": r["img_idx"], "labels": r["labels"], "cover_scores": r["cover_scores"]}
                           for r in ok_rows], "s5")
    return {"canonical_bld_id": bld, "status": "ok" if ok_rows else "no_images", "n_images": n_images,
            "n_images_ok": len(ok_rows), "best_tier": ranked[0]["tier"] if ranked else None,
            "ranked": ranked, "candidate_idx": cand, "n_candidates": len(cand),
            "all_images_are_candidates": len(ok_rows) <= k,
            "candidate_sha256": cx.candidate_sha(cand) if cand else None,
            "n100_s5_rule": {"default_idx": rk["default_idx"], "top3_idx": rk["top3_idx"], "c1": rk["c1"],
                             "margin": rk["margin"], "n_eligible": rk["n_eligible"],
                             "local_confident": bool(cc.is_confident(rk, A, M))}}


# ====================================================================== model wrappers (lazy heavy imports)
class SiglipEmbedder:
    def __init__(self, cfg_path: Path = CFG1, device: str = "cuda"):
        import torch
        from tools import vnext_s3_local_engine as eng
        self.torch, self.eng, self.device = torch, eng, device
        self.cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
        self.model_id, self.proc, self.model, self.errors = eng.load_model(self.cfg, device, torch.float16)
        self.logit_scale = float(self.model.logit_scale.detach().exp())
        self.logit_bias = float(self.model.logit_bias.detach())

    def load_resized(self, b: bytes) -> np.ndarray:
        return self.eng.load_resized(io.BytesIO(b))

    def embed(self, arrs: list[np.ndarray]) -> np.ndarray:
        pvv = self.eng.to_pixel_values(arrs, self.cfg, self.device, self.torch.float16)
        return self.eng.image_features(self.model, pvv).cpu().numpy().astype(np.float32)

    def info(self) -> dict:
        snap = None
        try:
            from huggingface_hub import scan_cache_dir
            for repo in scan_cache_dir().repos:
                if repo.repo_id == self.model_id:
                    snap = sorted(r.commit_hash for r in repo.revisions)
        except Exception:  # noqa: BLE001
            pass
        return {"model": self.model_id, "model_snapshot": snap, "model_load_errors": self.errors,
                "logit_scale": self.logit_scale, "logit_bias": self.logit_bias,
                "gpu": self.torch.cuda.get_device_name(0) if self.device == "cuda" else self.device,
                "torch": self.torch.__version__}


class ProbePredictor:
    def __init__(self, pickle_path: Path):
        import pickle
        with open(pickle_path, "rb") as fh:
            PK = pickle.load(fh)
        assert PK["variant"] == "hybrid_emb_zs2" and PK["scope_mode"] == "scope", "unexpected probe pickle"
        self.cam_t, self.models = PK["cam_t"], PK["models"]
        eidx = json.loads((EXP2 / "emb_index.json").read_text(encoding="utf-8"))
        self.scale, self.bias = eidx["logit_scale"], eidx["logit_bias"]
        ti = json.loads((EXP2 / "text_index.json").read_text(encoding="utf-8"))
        Tm = np.load(EXP2 / "text_emb.npy")
        self.phrase = {p: Tm[k] for k, p in enumerate(ti["phrases"])}
        self.cfg2 = json.loads(pv.CFG2.read_text(encoding="utf-8"))

    def predict(self, E: np.ndarray) -> list[dict]:
        F = pv.build_features(E, self.phrase, self.cfg2, self.scale, self.bias)
        X = F["hybrid_emb_zs2"]
        PE = {h: pv.proba(self.models[h], X) for h in pv.HEADS}
        return [{h: PE[h][n] for h in pv.HEADS} for n in range(len(E))]


# ====================================================================== offline image source
def offline_map_from_fetch_log(log: Path) -> dict:
    """{(bld, image_asset_id): fetch-log row} - the local-files mode (no network)."""
    out = {}
    for r in read_jsonl_tolerant(log):
        out[(r["canonical_bld_id"], r["image_asset_id"])] = r  # last row wins (== tools' read_log)
    return out


# ====================================================================== runner
class StopRun(Exception):
    pass


class Runner:
    def __init__(self, out_dir: Path, buildings: dict[str, list[tuple]], selection: list[str], *, embedder, predictor,
                 cam_t: float, t_route: float = T_ROUTE, k_cover: int = K_COVER, cover_A: float = 0.9,
                 cover_M: float = 0.02, batch: int = BATCH, getter=http_get, rate_interval: float = ps.MIN_INTERVAL,
                 offline: dict | None = None, fetch_workers: int = FETCH_WORKERS, min_free_bytes: int = MIN_FREE_GB << 30,
                 disk_free=None, part_max_images: int = PART_MAX_IMAGES, part_max_seconds: float = PART_MAX_SECONDS,
                 sha_tags: dict | None = None, config_sha256: str = "", sleep=time.sleep, log=print,
                 fail_after_buildings: int | None = None, breaker_threshold: int | None = BREAKER_THRESHOLD,
                 breaker_backoff=BREAKER_BACKOFF_S, breaker_max_outage_s: float = BREAKER_MAX_OUTAGE_H * 3600,
                 probe_url: str | None = None, fsync_copies: bool = False, retry_tag: str | None = None,
                 superseded: dict | None = None):
        self.out = Path(out_dir)
        self.buildings, self.selection = buildings, selection
        self.embedder, self.predictor = embedder, predictor
        self.cam_t, self.t_route, self.k_cover, self.A, self.M = cam_t, t_route, k_cover, cover_A, cover_M
        self.batch, self.getter, self.offline = batch, getter, offline
        self.rl = ps.RateLimiter(rate_interval)
        self.fetch_workers, self.min_free = fetch_workers, min_free_bytes
        self.disk_free = disk_free or (lambda p: shutil.disk_usage(p).free)
        self.part_max_images, self.part_max_seconds = part_max_images, part_max_seconds
        self.sha_tags = sha_tags or {}
        self.config_sha = config_sha256
        self.sleep, self.log = sleep, log
        self.fail_after = fail_after_buildings  # test hook: raise after N finalised buildings (crash simulation)
        self.parts, self.emb_dir = self.out / "parts", self.out / "emb"
        self.cx_dir, self.tmp = self.out / "codex_ready", self.out / "tmp"
        self.ckpt = self.out / "checkpoint.jsonl"
        self.stop = threading.Event()
        self.stop_reason = None
        self.error = None
        self.q: queue.Queue = queue.Queue(maxsize=8)
        self._reset_buffer()
        self.n_final = 0
        self.ckpt_lines: list[dict] = []
        self.inv = Counter()  # this-invocation counters
        self.t_start = time.monotonic()
        self.fsync_copies = fsync_copies
        # --retry-failed pass: whole buildings re-done into new parts whose checkpoint lines supersede the old records
        self.retry_tag = retry_tag
        self.superseded = superseded or {}
        if retry_tag is not None and set(selection) - set(self.superseded):
            raise ValueError("retry pass: every selected building needs its superseded record")
        self.n_dropped = 0
        self.breaker = None
        if offline is None and breaker_threshold:
            self.breaker = CircuitBreaker(breaker_threshold, getter, self.rl, sleep, log, breaker_backoff,
                                          breaker_max_outage_s, probe_url, stop_check=self._stop_requested)
        self._hb_t = 0.0

    def _stop_requested(self) -> bool:
        return self.stop.is_set() or (self.out / "STOP").exists()

    # ---------------------------------------------------------------- resume
    def resume_state(self) -> tuple[set, int, list[dict]]:
        for d in (self.parts, self.emb_dir, self.cx_dir, self.tmp):
            d.mkdir(parents=True, exist_ok=True)
        lines = read_jsonl_tolerant(self.ckpt)
        done, last = set(), 0
        for L in lines:
            if self.config_sha and L.get("config_sha256") != self.config_sha:
                raise SystemExit(f"checkpoint part {L['part']} was made with config {L.get('config_sha256')} "
                                 f"!= {self.config_sha}: refuse to mix (use a new --out-dir)")
            for name, s in L["files"].items():
                p = self.out / name
                if not p.exists() or sha256_file(p) != s:
                    raise SystemExit(f"checkpointed file missing or changed: {name}")
            blds = set(L["buildings"])
            if L.get("retry_pass") is not None:
                # a --retry-failed part re-does buildings that are already checkpointed and supersedes their records
                if set(L.get("supersedes") or {}) != blds or not blds <= done:
                    raise SystemExit(f"retry part {L['part']} supersedes buildings that are not checkpointed earlier")
            else:
                dup = done & blds
                if dup:
                    raise SystemExit(f"buildings checkpointed twice: {sorted(dup)[:3]}")
            done |= blds
            last = max(last, L["part"])
        # torn checkpoint line (also the FIRST / only line) or a last line without its newline: rewrite the checkpoint
        # with the valid lines only, so the next append starts on a fresh line; then drop the newer (orphan) parts
        raw = self.ckpt.read_text(encoding="utf-8") if self.ckpt.exists() else ""
        if len(lines) != sum(1 for x in raw.splitlines() if x.strip()) or (raw and not raw.endswith("\n")):
            atomic_write_text(self.ckpt, "".join(dumps(L) + "\n" for L in lines), fsync=True)
            self.log(f"resume: checkpoint rewritten with its {len(lines)} valid line(s) (torn line dropped)")
        removed = 0
        for d in (self.parts, self.emb_dir):
            for p in d.iterdir():
                stem = p.name.split(".")[0]
                num = stem.rsplit("_", 1)[-1]
                if ".tmp" in p.name or (num.isdigit() and int(num) > last):
                    p.unlink()
                    removed += 1
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True, exist_ok=True)
        if removed:
            self.log(f"resume: removed {removed} un-checkpointed part file(s)")
        return done, last, lines

    # ---------------------------------------------------------------- producer side
    def fetch(self, furl: str) -> dict:
        """fetch_with_retries + outage re-queue: a final retryable failure that belongs to an outage (see
        CircuitBreaker.outage_related) is fetched again once the network is back, up to BREAKER_MAX_REQUEUES times."""
        br = self.breaker
        if br is None:
            return fetch_with_retries(furl, self.rl, self.getter, self.sleep)
        requeued = []
        while True:
            g0 = br.generation
            fr = fetch_with_retries(furl, self.rl, self.getter, self.sleep, breaker=br)
            if fr["status"] == "ok" or not fr.get("retryable") or fr["error_code"] == "breaker_abort":
                break
            if len(requeued) >= BREAKER_MAX_REQUEUES or not br.outage_related(g0):
                break
            requeued.append({k: fr.get(k) for k in ("error_code", "http_status", "requested_at", "attempts")})
            with br.lock:
                br.n_requeued += 1
        if requeued:
            fr["breaker_requeues"] = requeued
        return fr

    def process_image(self, bld: str, it: tuple) -> dict:
        img_idx, asset, so, url, rep = it
        st = stratum_of(url)
        furl = ps.fetch_url(st, url)
        row = {"img_idx": img_idx, "canonical_bld_id": bld, "image_asset_id": asset, "sort_order": so,
               "stratum": st, "url": url, "fetch_url": furl, "fetch_profile": ps.FETCH_PROFILE,
               "s2_representative_pixel_sha256": rep}
        if self.offline is not None:
            lr = self.offline.get((bld, asset))
            if not lr or lr.get("status") != "ok":
                row.update(status="failed", error_code=(lr or {}).get("error_code", "offline_missing"),
                           http_status=(lr or {}).get("http_status"), retryable=False,
                           fetch={"source": "offline", "attempts": 0})
                return row
            data = (ROOT / lr["image_path"]).read_bytes()
            row["fetch"] = {"source": "offline", "fetch_log_image_path": lr["image_path"],
                            "offline_file_sha256": sha256_bytes(data), "http_status": lr.get("http_status"),
                            "content_type": lr.get("content_type"), "attempts": 0}
            row["fetched_sha256"] = lr.get("fetched_sha256")
            row["bytes"] = lr.get("bytes")
        else:
            fr = self.fetch(furl)
            f = {"source": "network", "attempts": fr["attempts"], "requested_at": fr["requested_at"],
                 "http_status": fr.get("http_status")}
            if fr["prior_attempts"]:
                f["prior_attempts"] = fr["prior_attempts"]
            if fr.get("breaker_requeues"):
                f["breaker_requeues"] = fr["breaker_requeues"]
            row["fetch"] = f
            if fr["status"] != "ok":
                row.update(status="failed", error_code=fr["error_code"], http_status=fr.get("http_status"),
                           retryable=fr["retryable"])
                if fr.get("error"):
                    row["error"] = fr["error"]
                return row
            data = fr["data"]
            f["content_type"] = fr["content_type"]
            row["fetched_sha256"] = sha256_bytes(data)
            row["bytes"] = len(data)
        try:
            from PIL import Image
            nm = normalise(data)
            saved = nm.pop("saved")
            row.update(nm)
            row["pixel_sha256"] = sha256_bytes(saved)
            row["saved_bytes"] = len(saved)
            with Image.open(io.BytesIO(saved)) as im:
                row["phash"] = phash64(im.convert("RGB"))
            arr = self.embedder.load_resized(saved)
        except Exception as e:  # noqa: BLE001  (== holdout tools: any decode failure is an explicit row)
            row.update(status="failed", error_code="decode_error", error=_err(e), retryable=False)
            return row
        row["status"] = "ok"
        row["_saved"], row["_arr"] = saved, arr
        return row

    def disk_ok(self) -> bool:
        return self.disk_free(self.out) >= self.min_free

    def producer(self, todo: list[str]):
        ex = ThreadPoolExecutor(max_workers=self.fetch_workers, thread_name_prefix="fetch")
        window = max(16, 3 * self.fetch_workers)
        inflight: deque = deque()
        try:
            it = iter(todo)
            exhausted = False
            while True:
                while inflight and all(f.done() for f in inflight[0][1]):
                    b, futs = inflight.popleft()
                    rows = [f.result() for f in futs]
                    if any(r.get("error_code") == "breaker_abort" for r in rows):
                        # aborted during an outage (breaker gave up / stop while paused): never checkpoint it,
                        # the building stays un-done and is redone by the next invocation
                        self.n_dropped += 1
                        self.log(f"outage: building {b} not finished (breaker abort) - left for the next run")
                        continue
                    self.q.put((b, rows))
                if not exhausted:
                    if self.stop.is_set():
                        exhausted = True
                    elif (self.out / "STOP").exists():
                        self.stop_reason = self.stop_reason or "stop_file"
                        exhausted = True
                    elif self.breaker is not None and self.breaker.dead:
                        self.stop_reason = self.stop_reason or "network_outage"
                        exhausted = True
                    elif not self.disk_ok():
                        self.stop_reason = self.stop_reason or "disk_guard"
                        self.log(f"disk guard: free {self.disk_free(self.out) / 2**30:.1f} GB < "
                                 f"{self.min_free / 2**30:.0f} GB - no new buildings")
                        exhausted = True
                pending = sum(1 for _, fs in inflight for f in fs if not f.done())
                if not exhausted and pending < window:
                    b = next(it, None)
                    if b is None:
                        exhausted = True
                        continue
                    inflight.append((b, [ex.submit(self.process_image, b, x) for x in self.buildings[b]]))
                    continue
                if exhausted and not inflight:
                    break
                if inflight:
                    fwait(inflight[0][1], timeout=0.5)
        except BaseException as e:  # noqa: BLE001
            self.error = self.error or e
            self.stop.set()
        finally:
            ex.shutdown(wait=True, cancel_futures=True)
            self.q.put(None)

    # ---------------------------------------------------------------- consumer side
    def _reset_buffer(self):
        self.buf_preds, self.buf_covers, self.buf_emb, self.buf_blds = [], [], [], []
        self.buf_stats = Counter()
        self.buf_t0 = time.monotonic()

    def write_copy(self, kind: str, bld: str, img_idx: int, saved: bytes) -> dict:
        max_side = cx.LABEL_MAX_SIDE if kind == "label" else cx.COVER_MAX_SIDE
        c = codex_copy(saved, max_side, self.tmp)
        # a retry pass never overwrites the copies the superseded record points to (own file name per pass)
        tag = f".{self.retry_tag}" if self.retry_tag else ""
        relp = f"codex_ready/{kind}/{shard_of(bld)}/{bld}_{img_idx}{tag}.jpg"
        atomic_write_bytes(self.out / relp, c["bytes"], fsync=self.fsync_copies)
        return {"path": relp, "sha256": sha256_bytes(c["bytes"]), "bytes": len(c["bytes"]), "sent_wh": c["sent_wh"],
                "transform": cx.TRANSFORM_LABEL if kind == "label" else cx.TRANSFORM_COVER}

    def finalize(self, bld: str, rows: list[dict], embs: dict[int, np.ndarray]):
        ok = [r for r in rows if r["status"] == "ok"]
        if ok:
            E = np.stack([embs[r["img_idx"]] for r in ok]).astype(np.float32)
            Ps = self.predictor.predict(E)
            for r, P in zip(ok, Ps):
                r.update(image_prediction(P, self.cam_t, self.t_route))
                r["engine"] = "vnext_wp3_probe_v1/hybrid_emb_zs2"
                r["contract_version"] = cx.CONTRACT_VERSION
        cover = building_cover(bld, ok, len(rows), self.k_cover, self.A, self.M)
        cover["sha"] = self.sha_tags
        cand = set(cover["candidate_idx"])
        for r in rows:
            r["sha"] = self.sha_tags
            if r["status"] != "ok":
                r["routed"] = None
                continue
            saved = r.pop("_saved")
            r.pop("_arr", None)
            ccr = {"label": None, "cover": None}
            if r["routed"]:
                ccr["label"] = self.write_copy("label", bld, r["img_idx"], saved)
            if r["img_idx"] in cand:
                ccr["cover"] = self.write_copy("cover", bld, r["img_idx"], saved)
            r["codex_ready"] = ccr
            r["bytes_kept"] = sum(v["bytes"] for v in ccr.values() if v)
            r["cover_candidate"] = r["img_idx"] in cand
            r["_emb"] = embs[r["img_idx"]]
        if self.retry_tag is not None:
            prev = self.superseded[bld]["part"]
            cover["retry_of_part"] = prev
            for r in rows:
                r["retry_of_part"] = prev
        rows.sort(key=lambda r: r["img_idx"])
        self.buf_blds.append(bld)
        self.buf_covers.append(cover)
        for r in rows:
            self.buf_preds.append(r)
        s = self.buf_stats
        s["buildings"] += 1
        s["images"] += len(rows)
        s["ok"] += len(ok)
        s["failed"] += len(rows) - len(ok)
        for r in rows:
            if r["status"] != "ok":
                s["fail:" + str(r.get("error_code"))] += 1
            else:
                s["routed"] += int(r["routed"])
                for k in ("label", "cover"):
                    if r["codex_ready"][k]:
                        s[f"{k}_copies"] += 1
                        s[f"{k}_bytes"] += r["codex_ready"][k]["bytes"]
        self.n_final += 1
        if self.fail_after is not None and self.n_final >= self.fail_after:
            raise RuntimeError("simulated crash (test hook)")

    def flush(self, part: int):
        if not self.buf_blds:
            return part
        part += 1
        emb_rows, emb_idx = [], []
        for r in self.buf_preds:
            if r["status"] == "ok":
                r["emb"] = {"part": part, "row": len(emb_rows)}
                emb_rows.append(r.pop("_emb"))
                emb_idx.append(r["img_idx"])
            else:
                r["emb"] = None
        dim = int(emb_rows[0].shape[0]) if emb_rows else 0
        E16 = np.stack(emb_rows).astype(np.float16) if emb_rows else np.zeros((0, dim), np.float16)
        bio = io.BytesIO()
        np.save(bio, E16)
        files = {
            f"parts/preds_{part:06d}.jsonl": "".join(dumps(r) + "\n" for r in self.buf_preds).encode("utf-8"),
            f"parts/covers_{part:06d}.jsonl": "".join(dumps(c) + "\n" for c in self.buf_covers).encode("utf-8"),
            f"emb/emb_{part:06d}.npy": bio.getvalue(),
            f"emb/emb_{part:06d}.index.json": json.dumps({"part": part, "dtype": "float16", "dim": dim,
                                                         "l2_normalised": True, "rows": len(emb_idx),
                                                         "img_idx": emb_idx}).encode("utf-8"),
        }
        shas = {}
        for name, data in files.items():
            atomic_write_bytes(self.out / name, data, fsync=True)
            shas[name] = sha256_bytes(data)
        st = dict(self.buf_stats)
        st["preds_bytes"] = len(files[f"parts/preds_{part:06d}.jsonl"])
        st["emb_bytes"] = len(files[f"emb/emb_{part:06d}.npy"])
        line = {"part": part, "ts": now_s(), "config_sha256": self.config_sha, "buildings": self.buf_blds,
                "stats": st, "files": shas}
        if self.retry_tag is not None:  # additive fields; readers take the latest record per building
            sup = Counter()
            for b in self.buf_blds:
                sup.update(self.superseded[b]["stats"])
            line.update(retry_pass=self.retry_tag, supersedes={b: self.superseded[b]["part"] for b in self.buf_blds},
                        superseded_stats=dict(sup))
        with open(self.ckpt, "a", encoding="utf-8") as fh:
            fh.write(dumps(line) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self.ckpt_lines.append(line)
        self.inv.update({k: v for k, v in self.buf_stats.items()})
        self._reset_buffer()
        self.write_progress()
        return part

    def totals(self) -> Counter:
        """Logical totals (latest record per building): retry parts subtract the stats of what they supersede.
        preds_bytes / emb_bytes stay physical (superseded part files remain on disk)."""
        t = Counter()
        for L in self.ckpt_lines:
            t.update(L["stats"])
            if L.get("superseded_stats"):
                t.subtract(L["superseded_stats"])
        return t

    def write_progress(self, final: bool = False):
        t = self.totals()
        el = time.monotonic() - self.t_start
        rate_img = self.inv["images"] / el if el > 0 else 0.0
        done_sel = sum(1 for b in self.selection if b in self.done_all())
        left_imgs = sum(len(self.buildings[b]) for b in self.selection if b not in self.done_all())
        kept = t["label_bytes"] + t["cover_bytes"]
        free = self.disk_free(self.out)
        prog = {"version": VERSION, "ts": now_s(), "final": final, "stop_reason": self.stop_reason,
                "selection_buildings": len(self.selection), "selection_buildings_done": done_sel,
                "selection_images_left": left_imgs, "checkpointed_parts": len(self.ckpt_lines),
                "totals": dict(t), "this_invocation": {**dict(self.inv), "elapsed_s": round(el, 1),
                                                       "images_per_s": round(rate_img, 3)},
                "eta_h_at_current_rate": round(left_imgs / rate_img / 3600, 2) if rate_img > 0 else None,
                "bytes_kept": {"codex_label": t["label_bytes"], "codex_cover": t["cover_bytes"],
                               "emb": t["emb_bytes"], "preds": t["preds_bytes"],
                               "codex_per_ok_image": round(kept / t["ok"], 1) if t["ok"] else None,
                               "all_per_ok_image": round((kept + t["emb_bytes"] + t["preds_bytes"]) / t["ok"], 1)
                               if t["ok"] else None},
                "free_gb": round(free / 2 ** 30, 2), "min_free_gb": round(self.min_free / 2 ** 30, 2),
                "breaker": self.breaker.state() if self.breaker is not None else None,
                "dropped_buildings_outage": self.n_dropped, "retry_pass": self.retry_tag, "pid": os.getpid()}
        atomic_write_json(self.out / "progress.json", prog)
        return prog

    def heartbeat(self, force: bool = False) -> None:
        """Liveness marker (another invocation refuses to start on this out dir while it is fresh)."""
        if force or time.monotonic() - self._hb_t >= 60:
            self._hb_t = time.monotonic()
            try:
                atomic_write_json(self.out / "heartbeat.json", {
                    "ts": now_s(), "epoch": time.time(), "pid": os.getpid(), "retry_pass": self.retry_tag,
                    "breaker": self.breaker.state() if self.breaker is not None else None})
            except OSError:
                pass

    def done_all(self) -> set:
        if getattr(self, "_done_cache_n", -1) != len(self.ckpt_lines):
            self._done_cache = {b for L in self.ckpt_lines for b in L["buildings"]
                                if self.retry_tag is None or L.get("retry_pass") == self.retry_tag}
            self._done_cache_n = len(self.ckpt_lines)
        return self._done_cache

    def run(self) -> dict:
        done, part, self.ckpt_lines = self.resume_state()
        if self.retry_tag is not None:
            missing = [b for b in self.selection if b not in done]
            if missing:
                raise SystemExit(f"retry pass: {len(missing)} selected buildings are not checkpointed, e.g. {missing[:3]}")
            todo = list(self.selection)  # whole buildings re-done, written to new parts that supersede the old
            self.log(f"retry pass {self.retry_tag}: {len(todo)} buildings "
                     f"({sum(len(self.buildings[b]) for b in todo)} images) re-fetched and recomputed")
        else:
            todo = [b for b in self.selection if b not in done]
            self.log(f"selection {len(self.selection)} buildings; done {len(self.selection) - len(todo)}; "
                     f"to do {len(todo)} ({sum(len(self.buildings[b]) for b in todo)} images)")
        self.heartbeat(force=True)
        prod = threading.Thread(target=self.producer, args=(todo,), daemon=True, name="producer")
        prod.start()
        open_blds: deque = deque()  # [bld, rows, remaining_ok, embs]
        pending: list = []  # (state, img_idx, arr)

        def run_batch(items):
            E = self.embedder.embed([a for _, _, a in items])
            for (state, idx, _), e in zip(items, E):
                state[3][idx] = e
                state[2] -= 1

        def finalize_ready():
            while open_blds and open_blds[0][2] == 0:
                b, rows, _, embs = open_blds.popleft()
                self.finalize(b, rows, embs)

        def maybe_flush(force=False):
            nonlocal part
            if self.buf_blds and (force or len(self.buf_preds) >= self.part_max_images
                                  or time.monotonic() - self.buf_t0 >= self.part_max_seconds):
                part = self.flush(part)

        last_log = time.monotonic()
        old_handler = None
        if threading.current_thread() is threading.main_thread():
            import signal

            def on_sigint(_sig, _frm):
                if self.stop.is_set() and self.stop_reason == "keyboard_interrupt":
                    raise KeyboardInterrupt  # second Ctrl+C: hard stop (un-checkpointed buildings are redone)
                self.stop_reason = "keyboard_interrupt"
                self.stop.set()
                self.log("Ctrl+C: finishing in-flight buildings, then flush + exit (Ctrl+C again = hard stop)")
            old_handler = signal.signal(signal.SIGINT, on_sigint)
        try:
            while True:
                try:
                    item = self.q.get(timeout=1.0)
                except queue.Empty:
                    if not prod.is_alive() and self.q.empty():
                        break
                    self.heartbeat()
                    maybe_flush()  # time-based flush also while idle (e.g. paused by the breaker)
                    continue
                self.heartbeat()
                if item is None:
                    break
                b, rows = item
                state = [b, rows, 0, {}]
                for r in rows:
                    if r["status"] == "ok":
                        state[2] += 1
                        pending.append((state, r["img_idx"], r.pop("_arr")))
                open_blds.append(state)
                while len(pending) >= self.batch:
                    run_batch(pending[:self.batch])
                    pending = pending[self.batch:]
                finalize_ready()
                maybe_flush()
                if time.monotonic() - last_log > 60:
                    last_log = time.monotonic()
                    t = self.totals() + self.buf_stats
                    self.log(f"[{now_s()}] buildings {t['buildings']} images {t['images']} ok {t['ok']} "
                             f"failed {t['failed']} routed {t['routed']} parts {len(self.ckpt_lines)}")
            if self.error is None:
                if pending:
                    run_batch(pending)
                    pending = []
                finalize_ready()
                maybe_flush(force=True)
        except BaseException as e:
            self.error = self.error or e
            self.stop.set()
            raise
        finally:
            if old_handler is not None:
                import signal
                signal.signal(signal.SIGINT, old_handler)
            self.stop.set()
            while prod.is_alive():
                try:
                    self.q.get(timeout=0.2)
                except queue.Empty:
                    pass
            shutil.rmtree(self.tmp, ignore_errors=True)
        if self.error is not None:
            raise self.error
        prog = self.write_progress(final=True)
        return prog


# ====================================================================== consistency check (N100)
def n100_idx_map() -> tuple[list[str], dict]:
    man = json.loads(HOLDOUT_MANIFEST.read_text(encoding="utf-8"))
    order, m, idx = [], {}, 0
    for b in man["buildings"]:
        order.append(b["canonical_bld_id"])
        for im in b["images"]:
            m[(b["canonical_bld_id"], im["image_asset_id"])] = idx
            idx += 1
    return order, m


def latest_parts(out: Path) -> dict[str, int]:
    """{bld: part of its LATEST checkpointed record} (a --retry-failed part supersedes earlier records)."""
    latest: dict[str, int] = {}
    for L in read_jsonl_tolerant(Path(out) / "checkpoint.jsonl"):
        for b in L["buildings"]:
            latest[b] = L["part"]
    return latest


def load_latest(out: Path, with_emb: bool = True) -> tuple[list[dict], list[dict], dict]:
    """THE reader for downstream tools: (pred rows, cover rows, {img_idx: fp16 emb}) of checkpointed parts only,
    taking the latest record per building (superseded rows of a retried building are skipped). Rows come in
    checkpoint order. Un-checkpointed part files (a crash / a live run's next part) are never read."""
    out = Path(out)
    lines = read_jsonl_tolerant(out / "checkpoint.jsonl")
    latest: dict[str, int] = {}
    for L in lines:
        for b in L["buildings"]:
            latest[b] = L["part"]
    preds, covers, emb = [], [], {}
    for L in lines:
        p = L["part"]
        keep = {b for b in L["buildings"] if latest[b] == p}
        if not keep:
            continue
        pr = [r for r in read_jsonl_tolerant(out / f"parts/preds_{p:06d}.jsonl") if r["canonical_bld_id"] in keep]
        preds += pr
        covers += [c for c in read_jsonl_tolerant(out / f"parts/covers_{p:06d}.jsonl") if c["canonical_bld_id"] in keep]
        if with_emb:
            want = {r["img_idx"] for r in pr if r.get("emb")}
            E = np.load(out / f"emb/emb_{p:06d}.npy")
            ix = json.loads((out / f"emb/emb_{p:06d}.index.json").read_text(encoding="utf-8"))
            for k, i in enumerate(ix["img_idx"]):
                if i in want:
                    emb[i] = E[k]
    return preds, covers, emb


read_outputs = load_latest  # backwards-compatible name


def building_stats(rows: list[dict]) -> dict:
    """Checkpoint-stats contribution of one building's rows (== Runner.finalize's counters)."""
    s = Counter()
    s["buildings"] += 1
    s["images"] += len(rows)
    ok = [r for r in rows if r["status"] == "ok"]
    s["ok"] += len(ok)
    s["failed"] += len(rows) - len(ok)
    for r in rows:
        if r["status"] != "ok":
            s["fail:" + str(r.get("error_code"))] += 1
        else:
            s["routed"] += int(r["routed"])
            for k in ("label", "cover"):
                c = (r.get("codex_ready") or {}).get(k)
                if c:
                    s[f"{k}_copies"] += 1
                    s[f"{k}_bytes"] += c["bytes"]
    return dict(s)


def retry_selection(out: Path, codes: set | None = None) -> tuple[list[str], dict]:
    """Buildings whose LATEST record has a failed row with retryable=true (optionally only these error codes).
    Non-retryable failures (404 / 410 / other 4xx, decode errors incl. oversized images) are never selected.
    -> (buildings in checkpoint order, {bld: {"part": latest part, "stats": building_stats(old rows)}})."""
    preds, _, _ = load_latest(out, with_emb=False)
    by: dict[str, list[dict]] = {}
    for r in preds:
        by.setdefault(r["canonical_bld_id"], []).append(r)
    latest = latest_parts(out)
    sel, sup = [], {}
    for b, rows in by.items():
        if any(r["status"] != "ok" and r.get("retryable") is True and (codes is None or r.get("error_code") in codes)
               for r in rows):
            sel.append(b)
            sup[b] = {"part": latest[b], "stats": building_stats(rows)}
    return sel, sup


def live_run_check(out: Path, window_s: float = LIVE_WINDOW_S, now: float | None = None) -> str | None:
    """Reason string when another invocation looks live on this out dir (it touched heartbeat / progress /
    checkpoint / runs.jsonl within window_s and runs.jsonl has no `end` after its last `start`), else None."""
    out = Path(out)
    now = time.time() if now is None else now
    runs = read_jsonl_tolerant(out / "runs.jsonl")
    if not runs or runs[-1].get("event") == "end":
        return None
    recent = []
    for n in ("heartbeat.json", "progress.json", "checkpoint.jsonl", "runs.jsonl"):
        p = out / n
        if p.exists() and now - p.stat().st_mtime < window_s:
            recent.append(f"{n} {now - p.stat().st_mtime:.0f}s ago")
    if not recent:
        return None
    return (f"another run may be live on {rel(out)} (last runs.jsonl event is '{runs[-1].get('event')}' without an "
            f"end; recently modified: {', '.join(recent)})")


def compare_preds(mine: list[dict], ref: list[dict], key_to_ref_idx: dict) -> dict:
    """Label / routing / probability agreement of the full-run rows vs a frozen local_pred.jsonl."""
    refm = {r["idx"]: r for r in ref}
    fields = list(pv.FIELDS)
    mism, field_mm, n, max_dp, max_drs, route_mm, px_mm, missing = [], Counter(), 0, 0.0, 0.0, [], [], []
    for r in mine:
        ri = key_to_ref_idx.get((r["canonical_bld_id"], r["image_asset_id"]))
        rr = refm.get(ri)
        if rr is None:
            missing.append(r["img_idx"])
            continue
        if r["status"] != "ok" or rr["status"] != "ok":
            if r["status"] != rr["status"]:
                mism.append({"ref_idx": ri, "status": [r["status"], rr["status"]]})
            continue
        n += 1
        diff = [f for f in fields if r["labels"][f] != rr["labels"][f]]
        for f in diff:
            field_mm[f] += 1
        if diff:
            mism.append({"ref_idx": ri, "img_idx": r["img_idx"], "fields": {f: [r["labels"][f], rr["labels"][f]]
                                                                             for f in diff}})
        for h in pv.HEADS:
            for k, v in rr["P"][h].items():
                max_dp = max(max_dp, abs(r["P"][h].get(k, 0.0) - v))
        max_drs = max(max_drs, abs(r["route_score"] - rr["route_score"]))
        if r["routed"] != rr["routed_T_primary"]:
            route_mm.append({"ref_idx": ri, "mine": r["route_score"], "ref": rr["route_score"]})
        if r.get("pixel_sha256") != rr.get("pixel_sha256"):
            px_mm.append(ri)
    return {"n_compared_ok": n, "label_mismatch_images": len([m for m in mism if "fields" in m]),
            "label_mismatch_by_field": dict(field_mm), "status_mismatch": [m for m in mism if "status" in m],
            "mismatches": mism[:50], "max_abs_prob_diff": max_dp, "max_abs_route_score_diff": max_drs,
            "routed_mismatch": route_mm, "pixel_sha_mismatch": px_mm, "rows_without_reference": missing,
            "reference_rows": len(ref), "rows": len(mine)}


def consistency_report(out: Path) -> dict:
    order, kmap = n100_idx_map()
    preds, covers, emb = read_outputs(out)
    ref = read_jsonl_tolerant(N100 / "local_pred.jsonl")
    rep = {"version": VERSION + "-consistency-n100", "out_dir": rel(out), "ts": now_s(),
           "reference": {rel(N100 / "local_pred.jsonl"): sha256_file(N100 / "local_pred.jsonl")}}
    rep["labels"] = compare_preds(preds, ref, kmap)
    # embeddings vs frozen N100 emb.npy (float32) - mine are stored fp16
    Eref = np.load(N100 / "emb.npy")
    eix = json.loads((N100 / "emb_index.json").read_text(encoding="utf-8"))
    pos = {row["idx"]: k for k, row in enumerate(eix["rows"])}
    dmax, cmin, ne = 0.0, 1.0, 0
    for r in preds:
        if r["status"] != "ok":
            continue
        ri = kmap[(r["canonical_bld_id"], r["image_asset_id"])]
        a = emb[r["img_idx"]].astype(np.float32)
        b = Eref[pos[ri]]
        dmax = max(dmax, float(np.abs(a - b).max()))
        cmin = min(cmin, float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b))))
        ne += 1
    rep["embeddings"] = {"n": ne, "stored_dtype": "float16", "max_abs_diff_vs_n100_emb_f32": dmax,
                         "min_cosine_vs_n100_emb": cmin,
                         "note": "fp16 storage quantisation alone gives max abs diff ~1e-4..5e-4"}
    # covers v1.1 local tier rank vs the frozen rank file (idx mapped)
    idx_of = {r["img_idx"]: kmap[(r["canonical_bld_id"], r["image_asset_id"])] for r in preds}
    frozen = {r["canonical_bld_id"]: r for r in read_jsonl_tolerant(COVER_V11 / "local_tier_rank.jsonl")}
    c_eq, c_rank_eq, c_mm = 0, 0, []
    for c in covers:
        fr = frozen.get(c["canonical_bld_id"])
        if fr is None:
            continue
        mine_c = [idx_of[i] for i in c["candidate_idx"]]
        mine_rank = [(idx_of[x["idx"]], x["tier"], x["sub"]) for x in c["ranked"]]
        ref_rank = [(x["idx"], x["tier"], x["sub"]) for x in fr["ranked"]]
        if mine_c == fr["top_k_prereg"]:
            c_eq += 1
        else:
            c_mm.append({"bld": c["canonical_bld_id"], "mine": mine_c, "ref": fr["top_k_prereg"]})
        c_rank_eq += mine_rank == ref_rank
    rep["covers"] = {"buildings": len(covers), "with_frozen_rank": sum(c["canonical_bld_id"] in frozen for c in covers),
                     "top12_candidates_equal": c_eq, "full_rank_order_equal": c_rank_eq, "mismatches": c_mm[:20]}
    # codex-ready copies: byte identity vs cx.prep_images on the ORIGINAL N100 image files (+ logged sent_bytes)
    flog = {r["idx"]: r for r in read_jsonl_tolerant(N100 / "fetch_log.jsonl")}
    sent = {"label": {}, "cover": {}}
    for r in read_jsonl_tolerant(N100 / "codex/calls.jsonl"):
        if r.get("stage") == "label":
            for s in r.get("sent", []):
                sent["label"].setdefault(s["idx"], set()).add(s["sent_bytes"])
    for arm in ("codex_arm_a", "codex_arm_b"):
        for r in read_jsonl_tolerant(COVER_V11 / arm / "calls.jsonl"):
            if r.get("stage") == "cover":
                for s in r.get("sent", []):
                    sent["cover"].setdefault(s["idx"], set()).add(s["sent_bytes"])
    res = {}
    for kind, max_side in (("label", cx.LABEL_MAX_SIDE), ("cover", cx.COVER_MAX_SIDE)):
        n = same = size_cmp = size_eq = 0
        bad = []
        tmp = Path(tempfile.mkdtemp(prefix="s3f_chk_"))
        try:
            for r in preds:
                c = (r.get("codex_ready") or {}).get(kind)
                if not c:
                    continue
                n += 1
                ri = idx_of[r["img_idx"]]
                d = tmp / f"{ri}"
                d.mkdir()
                p = cx.prep_images([flog[ri]["image_path"]], max_side, d)[0]
                exp = p["path"].read_bytes()
                got = (out / c["path"]).read_bytes()
                if exp == got and sha256_bytes(got) == c["sha256"]:
                    same += 1
                else:
                    bad.append(ri)
                if ri in sent[kind]:
                    size_cmp += 1
                    size_eq += len(got) in sent[kind][ri]
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        res[kind] = {"copies": n, "byte_identical_to_engine_prep_images_on_n100_file": same, "not_identical": bad,
                     "with_logged_codex_call": size_cmp, "size_equal_to_logged_sent_bytes": size_eq}
    rep["codex_ready"] = res
    rep["routed"] = sum(1 for r in preds if r.get("routed"))
    rep["pass"] = (rep["labels"]["label_mismatch_images"] == 0 and not rep["labels"]["routed_mismatch"]
                   and not rep["labels"]["pixel_sha_mismatch"] and c_eq == len(covers)
                   and all(v["copies"] == v["byte_identical_to_engine_prep_images_on_n100_file"] for v in res.values()))
    return rep


# ====================================================================== main
def frozen_inputs() -> tuple[dict, dict]:
    """Fail-closed: preregistration + every frozen engine input must match its recorded SHA."""
    rec = PREREG_SHA.read_text(encoding="utf-8").split()[0]
    assert sha256_file(PREREG) == rec, "preregistration SHA drift"
    pre = json.loads(PREREG.read_text(encoding="utf-8"))
    E = pre["engine"]
    assert sha256_file(ROOT / E["pickle"]) == E["pickle_sha256"], "probe pickle SHA drift"
    shas = {rel(PREREG): rec}
    for k, v in E["frozen_inputs_sha256"].items():
        assert sha256_file(ROOT / k) == v, f"frozen input SHA drift: {k}"
        shas[k] = v
    assert abs(pre["label_routing"]["T_primary"] - T_ROUTE) < 1e-12, "routing threshold differs from pre-registration"
    for p in (LOCAL_ENGINE, CODEX_ENGINE, ROOT / "tools/vnext_wp3_probe_v1.py", ROOT / "tools/vnext_wp3_cover_v11_local.py",
              ROOT / "tools/vnext_wp3_n100_cover_calib.py", ROOT / "tools/vnext_wp3_pool_sample.py", Path(__file__)):
        shas[rel(p)] = sha256_file(p)
    return pre, shas


def run_config(pre: dict, shas: dict, cam_t: float) -> dict:
    """Everything that determines the per-image outputs (NOT the building selection)."""
    return {"version": VERSION, "fetch_profile": ps.FETCH_PROFILE, "fetch_query_architizer": ps.ATZ_QUERY,
            "normalise": NORMALISE, "max_side": ps.MAX_SIDE, "phash": PHASH_VERSION,
            "embedding": pre["engine"]["embedding"], "probe": "hybrid_emb_zs2 scope_mode scope",
            "probe_pickle_sha256": pre["engine"]["pickle_sha256"], "cam_t": cam_t, "T_route": T_ROUTE,
            "route_rule": "min(scope margin, medium margin) < T_route", "batch": BATCH, "k_cover": K_COVER,
            "cover_rank": "tools/vnext_wp3_cover_v11_local.rank_building (COVERS v1.1)",
            "cover_A_M": [pre["cover_rule"]["A_top1_min"], pre["cover_rule"]["M_margin_min"]],
            "codex_transforms": [cx.TRANSFORM_LABEL, cx.TRANSFORM_COVER], "codex_engine_version": cx.ENGINE_VERSION,
            "code_sha256": {k: v for k, v in shas.items() if k.startswith("tools/") and k.endswith(".py")},
            "frozen_inputs_sha256": {k: v for k, v in shas.items() if not k.endswith(".py")}}


def parity_check(embedder) -> dict:
    """Re-embed 32 frozen exp_v2 images and compare with exp_v2/emb.npy (== the N100 tool's parity check)."""
    eidx = json.loads((EXP2 / "emb_index.json").read_text(encoding="utf-8"))
    paths = [ROOT / r["image_path"] for r in eidx["rows"][:32]]
    if not all(p.exists() for p in paths):
        return {"skipped": "exp_v2 images missing"}
    Eref = np.load(EXP2 / "emb.npy")[:32]
    Ee = embedder.embed([embedder.load_resized(p.read_bytes()) for p in paths])
    return {"n": 32, "max_abs_diff": float(np.abs(Ee - Eref).max()), "min_cosine": float((Ee * Eref).sum(1).min())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--input", default=str(INPUT))
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--limit-buildings", type=int, default=None)
    ap.add_argument("--buildings-file", default=None, help="txt (one id per line) or json (list / {buildings:[...]})")
    ap.add_argument("--seed-order", action="store_true", help="order buildings by sha256('vnext-s3-full-v1|'+bld)")
    ap.add_argument("--offline-fetch-log", default=None,
                    help="local-files mode: read images from this fetch log's image_path (no network)")
    ap.add_argument("--consistency-n100", action="store_true",
                    help="N100 holdout buildings, offline N100 images, then compare with the frozen local outputs")
    ap.add_argument("--min-free-gb", type=float, default=MIN_FREE_GB)
    ap.add_argument("--part-max-images", type=int, default=PART_MAX_IMAGES)
    ap.add_argument("--fetch-workers", type=int, default=FETCH_WORKERS)
    ap.add_argument("--dry-run", action="store_true", help="selection + estimates only (no model, no fetch)")
    ap.add_argument("--retry-failed", action="store_true",
                    help="re-fetch + recompute every checkpointed building whose latest record has a retryable "
                         "failed row; written as new parts that supersede the old records (needs --out-dir)")
    ap.add_argument("--retry-codes", default=None,
                    help="comma list restricting --retry-failed to these error codes (still retryable rows only)")
    ap.add_argument("--breaker-threshold", type=int, default=BREAKER_THRESHOLD,
                    help="consecutive retryable request failures that pause all fetching (0 = no breaker)")
    ap.add_argument("--breaker-max-hours", type=float, default=BREAKER_MAX_OUTAGE_H,
                    help="probe a known-good URL this long before a clean stop (stop_reason network_outage)")
    ap.add_argument("--probe-url", default=None, help="known-good fetch URL for the breaker (default: last ok URL)")
    ap.add_argument("--fsync-copies", action="store_true", help="fsync every codex-ready copy before it is kept")
    ap.add_argument("--skip-live-check", action="store_true",
                    help="start even if another invocation looks live on --out-dir (only after a hard kill)")
    a = ap.parse_args(argv)
    if a.retry_failed and (a.consistency_n100 or a.buildings_file or a.limit_buildings or a.seed_order
                           or a.offline_fetch_log or not a.out_dir):
        ap.error("--retry-failed takes --out-dir (+ fetch options) only; it selects from the checkpoint")

    if a.consistency_n100:
        a.buildings_file = a.buildings_file or str(HOLDOUT_MANIFEST)
        a.offline_fetch_log = a.offline_fetch_log or str(N100 / "fetch_log.jsonl")
        a.out_dir = a.out_dir or str(DEFAULT_OUT / "consistency_n100")
    out = Path(a.out_dir or DEFAULT_OUT)
    if not out.is_absolute():
        out = ROOT / out
    inp = Path(a.input)
    t0 = time.perf_counter()
    blds = load_buildings(inp)
    n_rows = sum(len(v) for v in blds.values())
    retry_tag, superseded, retry_codes = None, None, None
    if a.retry_failed:
        if not (out / "checkpoint.jsonl").exists():
            raise SystemExit(f"--retry-failed: no checkpoint in {rel(out)}")
        retry_codes = {c.strip() for c in a.retry_codes.split(",") if c.strip()} if a.retry_codes else None
        sel, superseded = retry_selection(out, retry_codes)
        unknown = [b for b in sel if b not in blds]
        if unknown:
            raise SystemExit(f"--retry-failed: {len(unknown)} buildings not in the input, e.g. {unknown[:3]}")
        retry_tag = "retry" + time.strftime("%Y%m%d%H%M%S")
        n_fail = Counter()
        for v in superseded.values():
            n_fail.update({k: c for k, c in v["stats"].items() if k.startswith("fail:")})
        print(f"retry-failed selection: {len(sel)} buildings; failed rows in them by code: {dict(n_fail)}", flush=True)
    else:
        bf = read_buildings_file(Path(a.buildings_file)) if a.buildings_file else None
        sel = select_buildings(list(blds), bf, a.seed_order, a.limit_buildings)
    n_sel_img = sum(len(blds[b]) for b in sel)
    print(f"input {n_rows} images / {len(blds)} buildings ({time.perf_counter() - t0:.1f}s); "
          f"selected {len(sel)} buildings / {n_sel_img} images", flush=True)
    if a.dry_run:
        print(json.dumps({"selected_buildings": len(sel), "selected_images": n_sel_img,
                          "fetch_hours_at_4rps": round(n_sel_img / 4 / 3600, 2), "first": sel[:5]}))
        return 0
    if a.retry_failed and not sel:
        print("retry-failed: nothing to retry", flush=True)
        return 0
    live = live_run_check(out)
    if live and not a.skip_live_check:
        raise SystemExit(f"refusing to start: {live}. Wait until it ends (or {LIVE_WINDOW_S // 60} min after a "
                         f"hard kill), or pass --skip-live-check if you are sure no other process uses this dir.")
    pre, shas = frozen_inputs()
    inp_sha = sha256_file(inp)
    shas[rel(inp)] = inp_sha
    offline = None
    if a.offline_fetch_log:
        olog = Path(a.offline_fetch_log)
        offline = offline_map_from_fetch_log(olog)
        shas[rel(olog)] = sha256_file(olog)
    predictor = ProbePredictor(ROOT / pre["engine"]["pickle"])
    assert abs(predictor.cam_t - pre["engine"]["cam_t"]) < 1e-12
    own = rel(Path(__file__))  # this file's SHA is recorded per invocation, not part of the resume-compat config
    cfg = run_config(pre, {k: v for k, v in shas.items() if k not in (rel(inp), own) and "fetch_log" not in k},
                     predictor.cam_t)
    cfg["input"] = {"path": rel(inp), "sha256": inp_sha, "rows": n_rows, "buildings": len(blds)}
    cfg_sha = sha256_bytes(dumps(cfg).encode())
    print("loading SigLIP-2 ...", flush=True)
    embedder = SiglipEmbedder()
    parity = parity_check(embedder)
    print(f"parity vs exp_v2 emb: {parity}", flush=True)
    assert parity.get("skipped") or parity["min_cosine"] > 0.999, "embedding parity failure"
    minfo = embedder.info()
    assert abs(minfo["logit_scale"] - predictor.scale) < 1e-3 and abs(minfo["logit_bias"] - predictor.bias) < 1e-3
    out.mkdir(parents=True, exist_ok=True)
    tags = {"local_engine": shas[rel(LOCAL_ENGINE)][:16], "probe": pre["engine"]["pickle_sha256"][:16],
            "config": cfg_sha[:16], "codex_engine": shas[rel(CODEX_ENGINE)][:16]}
    if a.retry_failed:
        sel_doc = {"retry_failed": True, "retry_pass": retry_tag, "retry_codes": sorted(retry_codes) if retry_codes
                   else None, "selected_buildings": len(sel), "selected_images": n_sel_img,
                   "selection_sha256": sha256_bytes("\n".join(sel).encode()),
                   "superseded_parts": dict(Counter(v["part"] for v in superseded.values()))}
    else:
        sel_doc = {"buildings_file": rel(Path(a.buildings_file)) if a.buildings_file else None,
                   "buildings_file_sha256": sha256_file(Path(a.buildings_file)) if a.buildings_file else None,
                   "seed_order": a.seed_order, "order_salt": ORDER_SALT, "limit_buildings": a.limit_buildings,
                   "selected_buildings": len(sel), "selected_images": n_sel_img,
                   "selection_sha256": sha256_bytes("\n".join(sel).encode()),
                   "offline_fetch_log": rel(Path(a.offline_fetch_log)) if a.offline_fetch_log else None}
    # invocation-only settings (do not change per-image outputs; not part of the resume-compat config)
    inv_doc = {"mode": "retry_failed" if a.retry_failed else ("consistency_n100" if a.consistency_n100 else "run"),
               "fetch_workers": a.fetch_workers, "min_free_gb": a.min_free_gb, "part_max_images": a.part_max_images,
               "breaker_threshold": a.breaker_threshold if not offline else None,
               "breaker_max_hours": a.breaker_max_hours, "probe_url": a.probe_url, "fsync_copies": a.fsync_copies,
               "tool_sha256": shas[own], "pid": os.getpid(),
               "argv": list(argv) if argv is not None else sys.argv[1:]}
    old_man = {}
    if (out / "run_manifest.json").exists():
        try:
            old_man = json.loads((out / "run_manifest.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            old_man = {}
    if a.retry_failed:
        if old_man.get("config_sha256") not in (None, cfg_sha):
            raise SystemExit(f"--retry-failed: run manifest config {old_man.get('config_sha256')} != {cfg_sha}")
        man = old_man or {"version": VERSION, "config": cfg, "config_sha256": cfg_sha, "sha_tags": tags}
        man.setdefault("retry_passes", []).append({"retry_pass": retry_tag, "started_at": now_s(),
                                                   "selection": sel_doc, "invocation": inv_doc})
        (out / "retry_passes").mkdir(parents=True, exist_ok=True)
        atomic_write_json(out / "retry_passes" / f"{retry_tag}.json",
                          {"retry_pass": retry_tag, "selection": sel_doc, "buildings": sel,
                           "superseded": superseded})
    else:
        man = {"version": VERSION, "tool": own, "tool_sha256": shas[own], "config": cfg, "config_sha256": cfg_sha,
               "sha_tags": tags, "selection": sel_doc, "model": minfo, "parity_vs_exp_v2_emb": parity,
               "started_at": now_s(), "invocation": inv_doc,
               "outputs": {"preds": "parts/preds_<part>.jsonl", "covers": "parts/covers_<part>.jsonl",
                           "emb": "emb/emb_<part>.npy + emb_<part>.index.json (float16, L2)",
                           "codex_ready": "codex_ready/{label,cover}/<shard>/<bld>_<img_idx>[.<retry_pass>].jpg",
                           "checkpoint": "checkpoint.jsonl", "progress": "progress.json",
                           "reader": "tools/vnext_s3_full_local.load_latest (latest record per building)"}}
        if old_man.get("retry_passes"):
            man["retry_passes"] = old_man["retry_passes"]
    atomic_write_json(out / "run_manifest.json", man)
    with open(out / "runs.jsonl", "a", encoding="utf-8") as fh:
        fh.write(dumps({"event": "start", "ts": now_s(), "config_sha256": cfg_sha, "tool_sha256": shas[own],
                        "selection": sel_doc, "invocation": inv_doc}) + "\n")
    runner = Runner(out, blds, sel, embedder=embedder, predictor=predictor, cam_t=predictor.cam_t,
                    cover_A=pre["cover_rule"]["A_top1_min"], cover_M=pre["cover_rule"]["M_margin_min"],
                    offline=offline, fetch_workers=a.fetch_workers, min_free_bytes=int(a.min_free_gb * 2 ** 30),
                    part_max_images=a.part_max_images, sha_tags=tags, config_sha256=cfg_sha,
                    log=lambda s: print(s, flush=True), breaker_threshold=a.breaker_threshold,
                    breaker_max_outage_s=a.breaker_max_hours * 3600, probe_url=a.probe_url,
                    fsync_copies=a.fsync_copies, retry_tag=retry_tag, superseded=superseded)
    t1 = time.perf_counter()
    prog = runner.run()
    wall = time.perf_counter() - t1
    end_doc = {"wall_s": round(wall, 1), "stop_reason": runner.stop_reason, "progress": prog}
    if a.retry_failed:
        man["retry_passes"][-1].update(finished_at=now_s(), last_invocation=end_doc)
    else:
        man["finished_at"] = now_s()
        man["last_invocation"] = end_doc
    atomic_write_json(out / "run_manifest.json", man)
    with open(out / "runs.jsonl", "a", encoding="utf-8") as fh:
        fh.write(dumps({"event": "end", "ts": now_s(), "wall_s": round(wall, 1), "stop_reason": runner.stop_reason,
                        "this_invocation": prog["this_invocation"], "retry_pass": retry_tag,
                        "breaker": prog["breaker"], "dropped_buildings_outage": runner.n_dropped}) + "\n")
    print(json.dumps({"stop_reason": runner.stop_reason, "totals": prog["totals"], "bytes_kept": prog["bytes_kept"],
                      "wall_s": round(wall, 1)}), flush=True)
    if runner.stop_reason == "network_outage":
        return 3
    if a.consistency_n100:
        rep = consistency_report(out)
        atomic_write_json(out / "consistency_report.json", rep)
        print(json.dumps({k: rep[k] for k in ("pass", "routed")}), flush=True)
        print(json.dumps({"labels": {k: rep["labels"][k] for k in (
            "n_compared_ok", "label_mismatch_images", "label_mismatch_by_field", "max_abs_prob_diff",
            "max_abs_route_score_diff", "routed_mismatch", "pixel_sha_mismatch")},
            "embeddings": rep["embeddings"], "covers": {k: rep["covers"][k] for k in (
                "buildings", "top12_candidates_equal", "full_rank_order_equal")},
            "codex_ready": rep["codex_ready"]}, indent=1), flush=True)
        return 0 if rep["pass"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

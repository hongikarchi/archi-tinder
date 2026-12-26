#!/usr/bin/env python3
"""vNext S3 full codex half: compact labels (routed images) + covers v1.1 (top-12 candidates), ALL buildings.

Reads the local half (tools/vnext_s3_full_local.py, --local-out, default data/s3_full_v1/full) read-only, and only
its CHECKPOINTED buildings, latest record per building (== vnext_s3_full_local.load_latest; done here incrementally
per part window so a 700k-image run is never held in memory - parity with load_latest is a unit test). Never writes
to the local out dir, never touches its STOP file.

Approved plan (user, 2026-10-29): labels only for routed images (T=0.9347), covers v1.1 via the top-12 local
candidates for EVERY building (no local-confident skip), weekly quota stop line 70 %.

Engine conventions (tools/vnext_s3_codex_engine.py, imported and UNCHANGED - its file SHA is part of the local run's
resume config): model gpt-6.1-sol, effort low, minimal read-only ephemeral harness (cx.run_codex), label prompt
0.2.0 / contract v1.4 in batches of 8, cover prompt 0.3.0 (COVERS v1.1 ladder) with the candidate subset in the
engine's deterministic shuffle order, attempt 2 only on invalid output, then an explicit `failed` row.
"Prepared-file entry point" (label_prepared / cover_prepared below): the codex-ready copies on disk were made by
cx.prep_images (byte identity checked in the local N100 consistency run), so they are sent as-is: each file is read,
its SHA-256 verified against the local row, the verified bytes are written under the engine's opaque names
(`01.jpg`, ...) into a per-call empty temp dir (deleted after the call) and that is what `codex exec` receives.
Nothing is refetched or re-encoded; rows record transform_version (cx.TRANSFORM_LABEL / cx.TRANSFORM_COVER).

Outputs (--out, default data/s3_full_v1/codex; append-only, one new part file per invocation):
  labels/part-NNNNNN.jsonl  kind=label rows (one per routed image; a batch is valid only when all of its batch_n rows
                            with the same batch_uid are present), kind=label_building_done (building-level resume
                            marker), kind=supersede (local record replaced by a --retry-failed pass)
  covers/part-NNNNNN.jsonl  kind=cover rows (one per building; galleries with 0 ok images -> explicit NULL row,
                            status no_images, no call), kind=supersede
  calls/part-NNNNNN.jsonl   one line per codex call (tokens, seconds, rc, errors, raw text on error)
  ledger.json               cumulative + per-ISO-week + per-quota-window token totals, pauses, runs
  progress.json             buildings done per stage, tokens, ETA, quota used, next reset, guards
  quota_probes.jsonl        engine `quota` probe records;  runs.jsonl  start / pause / end events
  STOP                      create to stop cleanly (in-flight calls finish and are written)
Downstream reader: load_codex_latest(out[, local_out]).

Supersession: when the local latest record of a building moves to a newer part (retry pass), a supersede marker is
written for the old (building, local_part) in both stages and the building is redone. A label image / cover whose
codex-ready copy bytes (SHA) and request are identical to an earlier ok call is copied (reused_from) instead of a new
call (--no-reuse disables). Buildings whose latest local record still has retryable failed rows are deferred until
the local run is final (they are what a --retry-failed pass would redo).

Pacing / guards: quota probe (engine `quota`) at start and every --quota-every calls; weekly used >= --weekly-stop-pct
(or any window exhausted / usage-limit error) -> drain in-flight, pause until reset + 5 min, continue automatically.
Hard stop (exit 2) on auth/model error, retry rate > 10 % over the last 100 calls, tokens drifting > 30 % above the
N100 measurements (label 1,225/img, cover 4,494.5 + 270.66 n), consecutive calls without usage, token cap.
--follow polls for newly checkpointed buildings and exits when the local run is final and everything is done.
No Neon/R2, no network except `codex exec`.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
from collections import Counter, defaultdict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor
from concurrent.futures import wait as fwait
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from tools import vnext_s3_codex_engine as cx  # noqa: E402  (unchanged engine: prompts, schemas, run_codex, validators)
from tools import vnext_s3_full_local as fl  # noqa: E402  (checkpoint reader helpers, atomic writes)

VERSION = "vnext-s3-full-codex-v1"
DEFAULT_LOCAL = ROOT / "data/s3_full_v1/full"
DEFAULT_OUT = ROOT / "data/s3_full_v1/codex"
CODEX_ENGINE_PATH = ROOT / "tools/vnext_s3_codex_engine.py"
COVER_VERSION = "0.3.0"
LABEL_TPI_N100 = 1225.0
COVER_A, COVER_B = 4494.5, 270.66
PART_MAX_LINES = 50000
OS_ERROR_RETRIES = 3  # per job; then hard stop
OS_ERROR_BACKOFF_S = 10.0
WEEK_MIN = 7 * 24 * 60

AUTH_RE = re.compile(r"\b401\b|\b403\b|unauthori[sz]ed|not logged in|log ?in (again|required)|authenticat|"
                     r"invalid api key|forbidden|access token|refresh token", re.I)
MODEL_RE = re.compile(r"model_not_found|model not found|unknown model|unsupported model|invalid model|"
                      r"model\b.{0,60}(does not exist|not supported|is not available|not available)", re.I)
USAGE_RE = re.compile(r"usage limit|usage_limit|hit your limit|rate.?limit|\b429\b|too many requests|quota|"
                      r"limit reached", re.I)


# ====================================================================== helpers
def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def now_iso(t: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if t is None else t, timezone.utc).isoformat(timespec="seconds")


def iso_week(t: float) -> str:
    y, w, _ = datetime.fromtimestamp(t, timezone.utc).isocalendar()
    return f"{y}-W{w:02d}"


def dumps(o) -> str:
    return json.dumps(o, ensure_ascii=False, sort_keys=True)


def label_expected(n: int) -> float:
    return LABEL_TPI_N100 * n


def cover_expected(n: int) -> float:
    return COVER_A + COVER_B * n


def classify_failure(res: dict) -> str | None:
    """'auth_model' / 'usage_limit' for a call that produced no answer text with such an error, else None."""
    if res.get("text"):
        return None
    blob = " ".join(str(x) for x in (res.get("errors") or [])) + " " + str(res.get("stderr_tail") or "")
    if AUTH_RE.search(blob) or MODEL_RE.search(blob):
        return "auth_model"
    if USAGE_RE.search(blob):
        return "usage_limit"
    return None


def cand_copy_key(cands: list[dict]) -> str:
    """Identity of a cover request's inputs: sorted (idx, copy sha)."""
    return sha256_bytes(",".join(f"{c['idx']}:{c['sha256']}" for c in sorted(cands, key=lambda c: c["idx"])).encode())


# ====================================================================== append-only part files
class PartWriter:
    """Append-only jsonl parts: a new part per invocation (a torn last line of a crashed part stays last, which
    read_jsonl_tolerant ignores); every write() is one write + flush + fsync."""

    def __init__(self, d: Path, max_lines: int = PART_MAX_LINES):
        self.d, self.max_lines = Path(d), max_lines
        self.fh, self.n_lines = None, 0

    def _open(self):
        self.d.mkdir(parents=True, exist_ok=True)
        nums = [int(p.stem.split("-")[1]) for p in self.d.glob("part-*.jsonl") if p.stem.split("-")[1].isdigit()]
        self.path = self.d / f"part-{(max(nums) if nums else 0) + 1:06d}.jsonl"
        self.fh = open(self.path, "a", encoding="utf-8")
        self.n_lines = 0

    def write(self, objs: list[dict]):
        if not objs:
            return
        if self.fh is None or self.n_lines >= self.max_lines:
            self.close()
            self._open()
        self.fh.write("".join(dumps(o) + "\n" for o in objs))
        self.fh.flush()
        os.fsync(self.fh.fileno())
        self.n_lines += len(objs)

    def close(self):
        if self.fh is not None:
            self.fh.close()
            self.fh = None


def iter_stage_lines(d: Path):
    """Valid lines of one stage dir in write order: label rows only from complete batches (all batch_n rows)."""
    for p in sorted(Path(d).glob("part-*.jsonl")):
        rows = fl.read_jsonl_tolerant(p)
        cnt = Counter(r["batch_uid"] for r in rows if r.get("kind") == "label")
        for r in rows:
            if r.get("kind") == "label" and cnt[r["batch_uid"]] != r.get("batch_n"):
                continue
            yield r


def load_codex_latest(out: Path, local_out: Path | None = None) -> tuple[dict, dict]:
    """THE reader for downstream tools: ({(bld, img_idx): label row}, {bld: cover row}) - complete batches only, rows of
    superseded (bld, local_part) dropped, last row per key wins. With local_out, only rows of the building's latest
    local record are kept (also before a supersede marker is written)."""
    out = Path(out)
    sup, labels, covers = set(), {}, {}
    for stage in ("labels", "covers"):
        for r in iter_stage_lines(out / stage):
            k = r.get("kind")
            if k == "supersede":
                sup.add((r["canonical_bld_id"], r["local_part"]))
            elif k == "label":
                labels.setdefault((r["canonical_bld_id"], r["img_idx"]), []).append(r)
            elif k == "cover":
                covers.setdefault(r["canonical_bld_id"], []).append(r)
    latest = fl.latest_parts(local_out) if local_out else None

    def pick(rs, b):
        rs = [r for r in rs if (b, r["local_part"]) not in sup and (latest is None or latest.get(b) == r["local_part"])]
        return rs[-1] if rs else None

    L = {k: v for k, v in ((k, pick(rs, k[0])) for k, rs in labels.items()) if v}
    C = {k: v for k, v in ((k, pick(rs, k)) for k, rs in covers.items()) if v}
    return L, C


# ====================================================================== own-output state (resume)
class OutState:
    def __init__(self, out: Path, redo_failed: bool = False):
        self.label: dict[tuple, dict] = {}        # (b, p, i) -> {status, run_id}
        self.pair_idx = defaultdict(set)          # (b, p) -> {i}
        self.label_done: dict[tuple, dict] = {}   # (b, p) -> building-done marker
        self.cover: dict[tuple, dict] = {}        # (b, p) -> {status, default_tier, run_id}
        self.superseded: set[tuple] = set()       # (stage, b, p)
        self.reuse_label: dict[tuple, dict] = {}  # (i, copy sha) -> ok row (from a real call)
        self.reuse_cover: dict[tuple, dict] = {}  # (b, cand_copy_key) -> ok row (from a real call)
        for r in iter_stage_lines(Path(out) / "labels"):
            self.apply("label", r)
        for r in iter_stage_lines(Path(out) / "covers"):
            self.apply("cover", r)
        if redo_failed:  # only rows existing at start (new rows of this run count as done)
            for k in [k for k, v in self.label.items() if v["status"] == "failed"]:
                self.label.pop(k)
                self.label_done.pop(k[:2], None)
            for k in [k for k, v in self.cover.items() if v["status"] == "failed"]:
                self.cover.pop(k)

    def apply(self, stage: str, r: dict):
        k = r.get("kind")
        b, p = r.get("canonical_bld_id"), r.get("local_part")
        if k == "supersede":
            self.supersede(r["stage"], b, p)
            return
        if (stage, b, p) in self.superseded:
            return
        if k == "label":
            self.label[(b, p, r["img_idx"])] = {"status": r["status"], "run_id": r.get("run_id")}
            self.pair_idx[(b, p)].add(r["img_idx"])
            if r["status"] == "ok" and not r.get("reused_from"):
                self.reuse_label[(r["img_idx"], r["codex_ready_sha256"])] = r
        elif k == "label_building_done":
            self.label_done[(b, p)] = r
        elif k == "cover":
            self.cover[(b, p)] = {"status": r["status"], "default_tier": r.get("default_tier"), "run_id": r.get("run_id")}
            if r["status"] == "ok" and not r.get("reused_from") and r.get("candidate_copy_key"):
                self.reuse_cover[(b, r["candidate_copy_key"])] = r

    def supersede(self, stage: str, b: str, p: int):
        self.superseded.add((stage, b, p))
        if stage == "label":
            for i in self.pair_idx.pop((b, p), set()):
                self.label.pop((b, p, i), None)
            self.label_done.pop((b, p), None)
        else:
            self.cover.pop((b, p), None)

    def label_item_done(self, b, p, i) -> bool:
        v = self.label.get((b, p, i))
        return v is not None and v["status"] in ("ok", "failed")

    def pairs(self, stage: str) -> set:
        if stage == "label":
            return set(self.pair_idx) | set(self.label_done)
        return set(self.cover)


# ====================================================================== local view (checkpointed, latest record)
class LocalView:
    """Incremental load_latest: checkpoint lines -> latest part per building; part files are parsed only for the
    buildings asked for, and only after their SHA matches the checkpoint line (fail-closed)."""

    def __init__(self, local_out: Path, engine_tag: str):
        self.out, self.engine_tag = Path(local_out), engine_tag

    def snapshot(self) -> dict:
        lines = fl.read_jsonl_tolerant(self.out / "checkpoint.jsonl")
        latest, first = {}, []
        seen = set()
        for L in lines:
            for b in L["buildings"]:
                latest[b] = L["part"]
                if b not in seen:
                    seen.add(b)
                    first.append(b)
        runs = fl.read_jsonl_tolerant(self.out / "runs.jsonl")
        man = {}
        try:
            man = json.loads((self.out / "run_manifest.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
        sel_n = ((man.get("selection") or {}).get("selected_buildings"))
        last = runs[-1] if runs else {}
        ended = last.get("event") == "end"
        final = bool(ended and last.get("stop_reason") is None and sel_n is not None and len(latest) >= sel_n)
        return {"lines": {L["part"]: L for L in lines}, "latest": latest, "order": first, "local_final": final,
                "local_ended": ended, "local_stop_reason": last.get("stop_reason") if ended else None,
                "selection_buildings": sel_n, "manifest_engine_tag": (man.get("sha_tags") or {}).get("codex_engine")}

    def _read_part(self, L: dict, kind: str) -> list[dict]:
        name = f"parts/{kind}_{L['part']:06d}.jsonl"
        data = (self.out / name).read_bytes()
        if sha256_bytes(data) != L["files"][name]:
            raise RuntimeError(f"local part file {name} does not match its checkpoint SHA")
        return [json.loads(x) for x in data.decode("utf-8").splitlines() if x.strip()]

    def projections(self, snap: dict, pairs: list[tuple]) -> dict:
        """{(b, p): projection} for the requested (building, latest part) pairs."""
        by_part = defaultdict(set)
        for b, p in pairs:
            by_part[p].add(b)
        out = {}
        for p in sorted(by_part):
            L = snap["lines"][p]
            want = by_part[p] & set(L["buildings"])
            preds = defaultdict(list)
            for r in self._read_part(L, "preds"):
                if r["canonical_bld_id"] in want:
                    preds[r["canonical_bld_id"]].append(r)
            covs = {c["canonical_bld_id"]: c for c in self._read_part(L, "covers") if c["canonical_bld_id"] in want}
            for b in want:
                out[(b, p)] = project(b, p, L, preds.get(b, []), covs.get(b))
        return out


def project(b: str, p: int, L: dict, prows: list[dict], crow: dict | None) -> dict:
    routed, cover_copy, tags = [], {}, set()
    retryable_failed = False
    for r in sorted(prows, key=lambda r: r["img_idx"]):
        tags.add((r.get("sha") or {}).get("codex_engine"))
        if r["status"] != "ok":
            retryable_failed = retryable_failed or r.get("retryable") is True
            continue
        cr = r.get("codex_ready") or {}
        if r.get("routed"):
            c = cr.get("label") or {}
            routed.append({"bld": b, "part": p, "retry_pass": L.get("retry_pass"), "img_idx": r["img_idx"],
                           "image_asset_id": r.get("image_asset_id"), "sort_order": r.get("sort_order"),
                           "stratum": r.get("stratum"), "pixel_sha256": r.get("pixel_sha256"),
                           "route_score": r.get("route_score"), "path": c.get("path"), "sha256": c.get("sha256"),
                           "bytes": c.get("bytes"), "sent_wh": c.get("sent_wh"), "transform": c.get("transform")})
        if cr.get("cover"):
            c = cr["cover"]
            cover_copy[r["img_idx"]] = {"path": c.get("path"), "sha256": c.get("sha256"), "bytes": c.get("bytes"),
                                        "sent_wh": c.get("sent_wh"), "transform": c.get("transform")}
    crow = crow or {}
    cand_idx = list(crow.get("candidate_idx") or [])
    cands = [{"idx": i, **cover_copy.get(i, {"path": None, "sha256": None, "transform": None})} for i in cand_idx]
    return {"bld": b, "part": p, "retry_pass": L.get("retry_pass"), "routed": routed, "cands": cands,
            "cover_status": crow.get("status"), "n_images": crow.get("n_images", len(prows)),
            "n_images_ok": crow.get("n_images_ok"), "local_candidate_sha256": crow.get("candidate_sha256"),
            "local_best_tier": crow.get("best_tier"),
            "local_confident": ((crow.get("n100_s5_rule") or {}).get("local_confident")),
            "retryable_failed": retryable_failed, "engine_tags": sorted(t for t in tags if t), "has_cover_row": bool(crow)}


# ====================================================================== ledger / guards / lock
def _zero():
    return {"calls": 0, "images_sent": 0, "calls_without_usage": 0,
            "tokens": {"input": 0, "cached_input": 0, "output": 0, "reasoning_output": 0, "total": 0}}


def _add(bk: dict, tok: dict, n_images: int):
    bk["calls"] += 1
    bk["images_sent"] += n_images
    if tok.get("total") is None:
        bk["calls_without_usage"] += 1
    for k in bk["tokens"]:
        bk["tokens"][k] += tok.get(k) or 0


class Ledger:
    def __init__(self, path: Path, token_cap: int):
        self.path = Path(path)
        self.d = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {
            "version": VERSION, "total": _zero(), "by_stage": {}, "iso_weeks": {}, "quota_windows": {},
            "runs": [], "pauses": []}
        self.d["token_cap"] = token_cap
        self.cap = token_cap

    @property
    def total(self) -> int:
        return self.d["total"]["tokens"]["total"]

    def record(self, stage: str, tok: dict, n_images: int, t: float, window: str):
        _add(self.d["total"], tok, n_images)
        _add(self.d["by_stage"].setdefault(stage, _zero()), tok, n_images)
        for grp, key in (("iso_weeks", iso_week(t)), ("quota_windows", window)):
            g = self.d[grp].setdefault(key, {"total": _zero(), "by_stage": {}})
            _add(g["total"], tok, n_images)
            _add(g["by_stage"].setdefault(stage, _zero()), tok, n_images)

    def save(self):
        self.d["updated"] = now_iso()
        fl.atomic_write_json(self.path, self.d)


class Guards:
    def __init__(self, max_retry_rate=0.10, retry_window=100, retry_min_calls=50, max_drift=0.30, drift_window=100,
                 drift_min_calls=20, max_no_usage_streak=6):
        self.max_rr, self.rr_min, self.max_drift, self.drift_min = max_retry_rate, retry_min_calls, max_drift, drift_min_calls
        self.max_nu = max_no_usage_streak
        self.win = deque(maxlen=retry_window)
        self.drift = {"label": deque(maxlen=drift_window), "cover": deque(maxlen=drift_window)}
        self.nu_streak = 0

    def add(self, stage: str, attempt: int, n_images: int, total: int | None) -> str | None:
        self.win.append(attempt > 1)
        self.nu_streak = self.nu_streak + 1 if total is None else 0
        if total is not None and attempt == 1 and stage in self.drift:
            self.drift[stage].append((total, label_expected(n_images) if stage == "label" else cover_expected(n_images)))
        return self.check()

    def retry_rate(self):
        first = sum(1 for x in self.win if not x)
        return (len(self.win) - first) / first if first else None

    def drift_ratio(self, stage):
        d = self.drift[stage]
        return sum(a for a, _ in d) / sum(e for _, e in d) if d else None

    def check(self) -> str | None:
        if self.nu_streak >= self.max_nu:
            return f"codex_call_errors: {self.nu_streak} consecutive calls without usage"
        rr = self.retry_rate()
        if len(self.win) >= self.rr_min and rr is not None and rr > self.max_rr:
            return f"retry_rate {rr:.3f} > {self.max_rr} over the last {len(self.win)} calls"
        for st, d in self.drift.items():
            r = self.drift_ratio(st)
            if len(d) >= self.drift_min and r is not None and r > 1 + self.max_drift:
                return f"token_drift {st}: actual/N100-expected {r:.3f} > {1 + self.max_drift:.2f} over {len(d)} calls"
        return None

    def state(self) -> dict:
        return {"window_calls": len(self.win), "retry_rate": self.retry_rate(),
                "drift_ratio": {s: (round(self.drift_ratio(s), 4) if self.drift_ratio(s) else None) for s in self.drift},
                "no_usage_streak": self.nu_streak}


class AlreadyRunning(SystemExit):
    pass


class InstanceLock:
    """OS byte-range lock held for the process lifetime (released by the OS on any exit, also a hard kill)."""

    def __init__(self, d: Path):
        self.p = Path(d) / ".instance.lock"
        self.fh = None

    def acquire(self):
        self.p.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.p, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            raise AlreadyRunning(f"another vnext_s3_full_codex instance holds {self.p}")
        self.fh = fh
        fl.atomic_write_json(self.p.parent / "instance.json", {"pid": os.getpid(), "started": now_iso()})

    def release(self):
        if self.fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self.fh.close()
        self.fh = None


def weekly_window(rl: dict) -> dict | None:
    ws = [w for w in (rl.get("primary"), rl.get("secondary")) if isinstance(w, dict) and w.get("used_percent") is not None]
    if not ws:
        return None
    wk = [w for w in ws if (w.get("window_minutes") or 0) >= WEEK_MIN - 60]
    return wk[0] if wk else max(ws, key=lambda w: w.get("window_minutes") or 0)


def quota_decision(rec: dict | None, stop_pct: float, now: float, margin_s: float = 300) -> dict | None:
    """None = probe unusable; else {weekly_used_percent, weekly_resets_at, pause_until (None = go), reason}."""
    rl = (rec or {}).get("rate_limits")
    if not isinstance(rl, dict):
        return None
    wk = weekly_window(rl)
    if wk is None:
        return None
    ws = [w for w in (rl.get("primary"), rl.get("secondary")) if isinstance(w, dict) and w.get("used_percent") is not None]
    trig, reason = [], []
    if wk["used_percent"] >= stop_pct:
        trig.append(wk)
        reason.append(f"weekly used {wk['used_percent']}% >= {stop_pct}%")
    for w in ws:
        if w["used_percent"] >= 100 and w not in trig:
            trig.append(w)
            reason.append(f"window {w.get('window_minutes')} min exhausted")
    if rl.get("rate_limit_reached_type") and not trig:
        trig.append(wk)
        reason.append(f"rate_limit_reached_type={rl.get('rate_limit_reached_type')}")
    until = None
    if trig:
        rs = [w.get("resets_at") for w in trig if w.get("resets_at")]
        until = max(max(rs) if rs else now + 3600, now) + margin_s
    return {"weekly_used_percent": wk["used_percent"], "weekly_resets_at": wk.get("resets_at"),
            "weekly_resets_at_utc": now_iso(wk["resets_at"]) if wk.get("resets_at") else None,
            "window_minutes": wk.get("window_minutes"), "pause_until": until, "reason": "; ".join(reason) or None}


# ====================================================================== runner
class CodexRunner:
    def __init__(self, local_out: Path, out: Path, *, stages=("label", "cover"), workers: int = 2, follow: bool = False,
                 poll_s: float = 300, model: str = cx.DEFAULT_MODEL, effort: str = cx.DEFAULT_EFFORT,
                 batch_size: int = 8, window_buildings: int = 400, quota_every: int = 50, weekly_stop_pct: float = 70,
                 pause_margin_s: float = 300, max_pause_h: float = 8 * 24, token_cap: int = 460_000_000,
                 guards: Guards | None = None, reuse: bool = True, redo_failed: bool = False,
                 defer_retryable: bool = True, limit_buildings: int | None = None, flush_partial: bool = False,
                 quota_probe=None, sleep=time.sleep, clock=time.time, log=None, argv=None):
        self.local_out, self.out = Path(local_out), Path(out)
        self.stages = tuple(stages)
        self.workers, self.follow, self.poll_s = max(1, workers), follow, poll_s
        self.model, self.effort, self.batch_size, self.window = model, effort, batch_size, window_buildings
        self.quota_every, self.stop_pct, self.margin, self.max_pause_s = quota_every, weekly_stop_pct, pause_margin_s, max_pause_h * 3600
        self.reuse, self.redo_failed, self.defer, self.limit = reuse, redo_failed, defer_retryable, limit_buildings
        self.flush_partial = flush_partial
        self.guards = guards or Guards()
        self.quota_probe = quota_probe or self._engine_quota_probe
        self.sleep, self.clock = sleep, clock
        self.log = log or (lambda s: print(s, flush=True))
        self.argv = argv
        self.engine_sha = fl.sha256_file(CODEX_ENGINE_PATH)
        self.engine_tag = self.engine_sha[:16]
        self.view = LocalView(self.local_out, self.engine_tag)
        self.token_cap = token_cap
        self.run_id = "run" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + f"_{os.getpid()}"
        self.shas = cx.frozen_shas()
        self.hard_stop = None
        self.stop_reason = None
        self.deferred: set[tuple] = set()
        self.calls_since_probe = 0
        self.force_probe = False
        self._os_retries: dict[int, int] = {}
        self.usage_hits = 0
        self.quota = None
        self.probe_hist: list[tuple] = []
        self.pause_total_s = 0.0
        self.pause_streak_s = 0.0  # consecutive pause time without a passing probe (max_pause_h applies to this)
        self.short_pauses = 0
        self.paused_until = None
        self.state_name = "starting"
        self.inv = Counter()
        self.t0 = clock()
        self.active_s = 0.0
        self.snap = None
        self.held_partial = 0
        self.win_proj: dict = {}
        self._prog_t = 0.0
        self._act_start = None
        self.n_writes = 0

    # ---------------------------------------------------------------- io
    def _open(self):
        self.out.mkdir(parents=True, exist_ok=True)
        self.w = {"label": PartWriter(self.out / "labels"), "cover": PartWriter(self.out / "covers"),
                  "calls": PartWriter(self.out / "calls")}
        self.ledger = Ledger(self.out / "ledger.json", self.token_cap)
        self.state = OutState(self.out, self.redo_failed)

    def _close(self):
        for w in self.w.values():
            w.close()

    def event(self, ev: dict):
        with open(self.out / "runs.jsonl", "a", encoding="utf-8") as fh:
            fh.write(dumps({"ts": now_iso(self.clock()), "run_id": self.run_id, **ev}) + "\n")

    def stop_requested(self) -> bool:
        return (self.out / "STOP").exists()

    # ---------------------------------------------------------------- quota
    def _engine_quota_probe(self) -> dict | None:
        """Engine `quota` subcommand in-process (tiny non-ephemeral call -> rate_limits); record appended to
        quota_probes.jsonl by the engine itself."""
        path = self.out / "quota_probes.jsonl"
        n0 = len(fl.read_jsonl_tolerant(path))
        a = SimpleNamespace(model=self.model, effort=self.effort, label=f"{VERSION}:{self.run_id}", out=str(path),
                            ledger=None, token_cap=0)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                cx.cmd_quota(a)
        except Exception as e:  # noqa: BLE001
            self.log(f"quota probe error: {fl._err(e)}")
            return None
        rows = fl.read_jsonl_tolerant(path)
        return rows[-1] if len(rows) > n0 else None

    def window_key(self) -> str:
        k = (self.quota or {}).get("weekly_resets_at")
        return now_iso(round(k / 60) * 60) if k else "unknown"

    def probe_once(self) -> dict | None:
        rec = self.quota_probe()
        dec = quota_decision(rec, self.stop_pct, self.clock(), self.margin)
        if dec is not None:
            dec["probed_at"] = now_iso(self.clock())
            self.quota = dec
        if rec and rec.get("tokens"):
            self.ledger.record("quota_probe", rec["tokens"], 0, self.clock(), self.window_key())
            self.ledger.save()
        if dec is not None:
            self.probe_hist.append((self.ledger.total, dec["weekly_used_percent"], dec["weekly_resets_at"]))
        self.calls_since_probe = 0
        self.force_probe = False
        return dec

    def quota_gate(self) -> bool:
        """Probe; pause until reset (+margin) while over the stop line. False = hard stop / STOP during the pause."""
        bad = 0
        while True:
            dec = self.probe_once()
            if dec is None:
                bad += 1
                if bad >= 2:
                    self.hard_stop = "quota_probe_failed: no rate_limits in two probes"
                    return False
                self.sleep(60)
                continue
            if dec["pause_until"] is None:
                self.paused_until = None
                self.pause_streak_s = 0.0
                self.short_pauses = 0
                return True
            if not self.pause(dec):
                return False

    def pause(self, dec: dict) -> bool:
        until = dec["pause_until"]
        if until - self.clock() < 3600:
            # announced reset already passed but still over the line: back off 5 min, 10, 20, ... capped at 1 h
            until = max(until, self.clock() + min(3600.0, self.margin * (2 ** self.short_pauses)))
            self.short_pauses += 1
        else:
            self.short_pauses = 0
        wait = max(0.0, until - self.clock())
        if self.pause_streak_s + wait > self.max_pause_s:
            self.hard_stop = f"quota pause would exceed {self.max_pause_s / 3600:.0f} h ({dec['reason']})"
            return False
        self.paused_until = until
        self.state_name = "paused_quota"
        msg = {"event": "pause", "reason": dec["reason"], "weekly_used_percent": dec["weekly_used_percent"],
               "until_utc": now_iso(until), "wait_s": round(wait), "ledger_total_tokens": self.ledger.total}
        self.log(f"[{now_iso(self.clock())}] quota pause: {dec['reason']} -> waiting {wait / 3600:.2f} h until "
                 f"{now_iso(until)}")
        self.event(msg)
        self.ledger.d["pauses"].append({"ts": now_iso(self.clock()), **msg})
        self.ledger.save()
        self.write_progress(force=True)
        while self.clock() < until:
            if self.stop_requested():
                self.stop_reason = "stop_file"
                return False
            self.sleep(min(60.0, max(0.0, until - self.clock())))
        self.pause_total_s += wait
        self.pause_streak_s += wait
        self.state_name = "running"
        self.event({"event": "resume", "after_s": round(wait)})
        self.log(f"[{now_iso(self.clock())}] quota pause over - re-probing")
        return True

    def tokens_per_pct(self):
        if not self.probe_hist:
            return None
        last = self.probe_hist[-1]
        same = [h for h in self.probe_hist if h[2] == last[2]]
        d_pct = last[1] - same[0][1]
        return (last[0] - same[0][0]) / d_pct if d_pct >= 2 else None

    # ---------------------------------------------------------------- prepared-file entry points
    def read_copy(self, it: dict, transform: str):
        if it.get("transform") != transform:
            return None, "transform_mismatch"
        if not it.get("path") or not it.get("sha256"):
            return None, "copy_missing"
        try:
            data = (self.local_out / it["path"]).read_bytes()
        except OSError:
            return None, "copy_missing"
        if sha256_bytes(data) != it["sha256"]:
            return None, "copy_sha_mismatch"
        return data, None

    def call_prepared(self, prompt, schema, datas: list[bytes]) -> dict:
        """Verified copy bytes -> opaque names in a per-call empty temp dir -> cx.run_codex (engine harness)."""
        tmp = Path(tempfile.mkdtemp(prefix="vnx_cxf_"))
        try:
            paths = []
            for k, data in enumerate(datas, 1):
                p = tmp / f"{k:02d}.jpg"
                p.write_bytes(data)
                paths.append(p)
            res = cx.run_codex(prompt, schema, paths, tmp, self.model, self.effort)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return res

    def halted(self) -> bool:
        return self.hard_stop is not None or self.stop_reason is not None

    def label_prepared(self, job: dict) -> dict:
        """cx.label_batch on pre-prepared copies: attempt 1 on all, attempt 2 only on invalid images, then failed."""
        final, calls, todo, attempts = {}, [], [], []
        for it in job["items"]:
            data, err = self.read_copy(it, cx.TRANSFORM_LABEL)
            if err:
                final[it["img_idx"]] = {"status": "failed", "errors": [err], "attempt": 0}
            else:
                todo.append((it, data))
        for attempt in (1, 2):
            if not todo:
                break
            if attempt == 2 and self.halted():
                return {"incomplete": True, "calls": calls}
            res = self.call_prepared(cx.PROMPT_LABEL, cx.SCHEMA_LABEL, [d for _, d in todo])
            cls = classify_failure(res)
            local = {k: it for k, (it, _) in enumerate(todo, 1)}
            obj, perr = cx.parse_json_text(res["text"])
            row_errs, got = {}, {}
            if obj is not None:
                rows = obj.get("rows") if isinstance(obj, dict) else None
                if not isinstance(rows, list):
                    perr = "rows_missing"
                else:
                    for r in rows:
                        k = r.get("idx") if isinstance(r, dict) else None
                        if k not in local:
                            row_errs.setdefault("_extra", []).append(f"unknown_idx={k}")
                            continue
                        if k in got:
                            row_errs[k] = ["duplicate_idx"]
                            continue
                        got[k] = r
            bad = []
            for k, it in local.items():
                e = [perr] if perr else (row_errs.get(k) or (["row_missing"] if k not in got else cx.validate_row(got[k])))
                if e:
                    bad.append((it, todo[k - 1][1]))
                    final[it["img_idx"]] = {"status": "invalid", "errors": e, "attempt": attempt, "raw": got.get(k)}
                else:
                    final[it["img_idx"]] = {"status": "ok", "labels": {f: got[k][f] for f in cx.FIELDS},
                                            "attempt": attempt}
            calls.append({"stage": "label", "batch_id": job["batch_id"], "batch_uid": job["batch_uid"],
                          "attempt": attempt, "idx": [it["img_idx"] for it, _ in todo], "n_images": len(todo),
                          "sent": [{"idx": it["img_idx"], "bld": it["bld"], "sha256": it["sha256"],
                                    "sent_wh": it["sent_wh"], "sent_bytes": len(d)} for it, d in todo],
                          "tokens": res["tokens"], "seconds": res["seconds"], "rc": res["rc"], "parse_error": perr,
                          "invalid_idx": [it["img_idx"] for it, _ in bad],
                          "row_errors": {str(local[k]["img_idx"]) if isinstance(k, int) else k: v
                                         for k, v in row_errs.items()},
                          "codex_errors": res["errors"], "stderr_tail": res["stderr_tail"],
                          "raw_text": res["text"] if (perr or bad) else None, "failure_class": cls})
            attempts.append({"attempt": attempt, "n_images": len(todo), "tokens_total": res["tokens"]["total"],
                             "seconds": res["seconds"], "invalid": len(bad)})
            if cls:
                return {"abort": cls, "calls": calls, "detail": (res["errors"] or [res["stderr_tail"]])[:2]}
            todo = bad
        for v in final.values():
            if v["status"] == "invalid":
                v["status"] = "failed"
        return {"rows": final, "calls": calls, "attempts": attempts}

    def cover_prepared(self, job: dict) -> dict:
        """cx.cover_building (prompt 0.3.0, candidate subset, engine shuffle) on pre-prepared copies."""
        bld, cands = job["bld"], job["cands"]
        spec = cx.cover_spec(COVER_VERSION)
        datas, errs = {}, []
        for c in cands:
            data, e = self.read_copy(c, cx.TRANSFORM_COVER)
            if e:
                errs.append(f"{e}:{c['idx']}")
            else:
                datas[c["idx"]] = data
        if errs:
            return {"result": None, "status": "failed", "errors": errs, "calls": [], "attempts": [], "its": cands}
        its = cx.shuffle_items(bld, cands)
        n = len(its)
        calls, attempts, result = [], [], None
        for attempt in (1, 2):
            if attempt == 2 and self.halted():
                return {"incomplete": True, "calls": calls}
            res = self.call_prepared(spec["prompt"], spec["schema"], [datas[it["idx"]] for it in its])
            cls = classify_failure(res)
            obj, perr = cx.parse_json_text(res["text"])
            e = [perr] if perr else spec["validate"](obj, n)
            calls.append({"stage": "cover", "batch_id": f"cover_{bld}", "batch_uid": job["batch_uid"],
                          "canonical_bld_id": bld, "attempt": attempt, "idx": [it["idx"] for it in its], "n_images": n,
                          "sent": [{"idx": it["idx"], "sha256": it["sha256"], "sent_wh": it["sent_wh"],
                                    "sent_bytes": len(datas[it["idx"]])} for it in its],
                          "tokens": res["tokens"], "seconds": res["seconds"], "rc": res["rc"], "errors": e,
                          "codex_errors": res["errors"], "stderr_tail": res["stderr_tail"], "raw_text": res["text"],
                          "engine_version": COVER_VERSION, "failure_class": cls})
            attempts.append({"attempt": attempt, "tokens_total": res["tokens"]["total"], "seconds": res["seconds"],
                             "errors": e})
            if cls:
                return {"abort": cls, "calls": calls, "detail": (res["errors"] or [res["stderr_tail"]])[:2]}
            if not e:
                m = {k: its[k - 1]["idx"] for k in range(1, n + 1)}
                result = {"ranked_idx": [m[k] for k in obj["ranked"]],
                          "acceptable_idx": sorted(m[k] for k in obj["acceptable"]),
                          "default_tier": None if obj["default_tier"] == "none" else int(obj["default_tier"])}
                break
        return {"result": result, "status": "ok" if result else "failed", "errors": [] if result else attempts[-1]["errors"],
                "calls": calls, "attempts": attempts, "its": its}

    def work(self, job: dict) -> dict:
        return self.label_prepared(job) if job["stage"] == "label" else self.cover_prepared(job)

    # ---------------------------------------------------------------- rows
    def label_row(self, it: dict, r: dict, job: dict, n: int, reused: dict | None = None) -> dict:
        lab = r.get("labels")
        row = {"kind": "label", "canonical_bld_id": it["bld"], "img_idx": it["img_idx"], "local_part": it["part"],
               "local_retry_pass": it["retry_pass"], "image_asset_id": it["image_asset_id"],
               "sort_order": it["sort_order"], "stratum": it["stratum"], "pixel_sha256": it["pixel_sha256"],
               "route_score": it["route_score"], "codex_ready_path": it["path"], "codex_ready_sha256": it["sha256"],
               "transform_version": cx.TRANSFORM_LABEL, "engine": cx.ENGINE, "engine_version": cx.LABEL_ENGINE_VERSION,
               "engine_sha256": self.engine_sha, "model": self.model, "reasoning_effort": self.effort,
               "contract_version": cx.CONTRACT_VERSION, "prompt_sha256": self.shas["prompt_label"],
               "status": r["status"], "attempt": r.get("attempt"), "errors": r.get("errors", []), "labels": lab,
               "scores": {}, "derived_semantic_types": cx.derived_types(lab) if lab else [],
               "batch_id": job["batch_id"], "batch_uid": job["batch_uid"], "batch_n": n, "run_id": self.run_id,
               "ts": now_iso(self.clock())}
        if r["status"] == "failed" and r.get("raw") is not None:
            row["raw"] = r["raw"]
        if reused:
            row["reused_from"] = reused
        return row

    def cover_row(self, proj: dict, out: dict, job: dict | None, reused: dict | None = None) -> dict:
        cands = proj["cands"]
        cand_idx = sorted(c["idx"] for c in cands)
        rec = {"kind": "cover", "canonical_bld_id": proj["bld"], "local_part": proj["part"],
               "local_retry_pass": proj["retry_pass"], "n_images": len(cands), "gallery_n_images": proj["n_images"],
               "gallery_n_images_ok": proj["n_images_ok"], "complete": True, "attempts": out.get("attempts", []),
               "status": out["status"], "errors": out.get("errors", []), "engine": cx.ENGINE,
               "engine_version": COVER_VERSION, "engine_sha256": self.engine_sha, "model": self.model,
               "reasoning_effort": self.effort, "prompt_sha256": cx.cover_spec(COVER_VERSION)["prompt_sha256"],
               "transform_version": cx.TRANSFORM_COVER, "candidate_idx": cand_idx,
               "candidate_sha256": cx.candidate_sha(cand_idx) if cand_idx else None,
               "local_candidate_rank_idx": [c["idx"] for c in cands],
               "local_candidate_sha256": proj["local_candidate_sha256"], "local_best_tier": proj["local_best_tier"],
               "local_confident_n100_s5": proj["local_confident"],
               "candidate_copy_sha256": {str(c["idx"]): c["sha256"] for c in cands},
               "candidate_copy_key": cand_copy_key(cands) if cands else None,
               "sent_order_idx": [it["idx"] for it in out.get("its", [])] if out.get("calls") else None,
               "ranked_idx": [], "acceptable_idx": [], "default_tier": None, "default_cover_idx": None,
               "review_required": True, "batch_uid": job["batch_uid"] if job else None, "run_id": self.run_id,
               "ts": now_iso(self.clock())}
        res = out.get("result")
        if res:
            rec.update(res)
            rec["default_cover_idx"] = res["ranked_idx"][0] if res["ranked_idx"] else None
            rec["review_required"] = not res["ranked_idx"]
        if reused:
            rec["reused_from"] = reused
        return rec

    def write(self, stage: str, rows: list[dict]):
        self.n_writes += len(rows)
        self.w[stage].write(rows)
        for r in rows:
            self.state.apply(stage, r)

    def maybe_building_done(self, proj: dict):
        b, p = proj["bld"], proj["part"]
        if (b, p) in self.state.label_done or not all(self.state.label_item_done(b, p, it["img_idx"])
                                                       for it in proj["routed"]):
            return
        st = Counter(self.state.label[(b, p, it["img_idx"])]["status"] for it in proj["routed"])
        self.write("label", [{"kind": "label_building_done", "canonical_bld_id": b, "local_part": p,
                              "local_retry_pass": proj["retry_pass"], "n_routed": len(proj["routed"]),
                              "n_ok": st["ok"], "n_failed": st["failed"], "run_id": self.run_id,
                              "ts": now_iso(self.clock())}])

    # ---------------------------------------------------------------- planning
    def stage_done(self, b, p) -> bool:
        return (("label" not in self.stages or (b, p) in self.state.label_done)
                and ("cover" not in self.stages or (b, p) in self.state.cover))

    def selection(self, snap) -> list[str]:
        return snap["order"][:self.limit] if self.limit is not None else snap["order"]

    def mark_superseded(self, snap):
        latest = snap["latest"]
        for stage in ("label", "cover"):
            stale = sorted((b, p) for b, p in self.state.pairs(stage) if b in latest and latest[b] != p)
            rows = [{"kind": "supersede", "stage": stage, "canonical_bld_id": b, "local_part": p,
                     "superseded_by_local_part": latest[b], "run_id": self.run_id, "ts": now_iso(self.clock())}
                    for b, p in stale]
            if rows:
                self.write(stage, rows)
                self.log(f"supersede {stage}: {len(rows)} building record(s) replaced by a local retry pass")

    def plan(self, snap) -> list[dict]:
        sel = self.selection(snap)
        final = snap["local_final"]
        pend = [(b, snap["latest"][b]) for b in sel if not self.stage_done(b, snap["latest"][b])]
        if not (final or not self.defer):
            pend = [x for x in pend if x not in self.deferred]
        win = pend[:self.window]
        last_window = len(pend) <= self.window
        self.win_proj = self.view.projections(snap, win)
        pos = {b: k for k, (b, _) in enumerate(win)}
        lab_q, jobs, reuse_rows, skip = [], [], [], set()
        for b, p in win:
            pr = self.win_proj[(b, p)]
            if pr["engine_tags"] and pr["engine_tags"] != [self.engine_tag]:
                self.hard_stop = f"codex_engine_sha_mismatch: local rows {pr['engine_tags']} != {self.engine_tag}"
                return []
            if pr["retryable_failed"] and self.defer and not final:
                self.deferred.add((b, p))
                skip.add((b, p))
                continue
            if "label" in self.stages and (b, p) not in self.state.label_done:
                for it in pr["routed"]:
                    if self.state.label_item_done(b, p, it["img_idx"]):
                        continue
                    src = self.reuse_label_src(it)
                    if src is not None:
                        reuse_rows.append((it, src))
                    else:
                        lab_q.append(it)
            if "cover" in self.stages and (b, p) not in self.state.cover:
                if not pr["cands"]:
                    if not pr["has_cover_row"]:
                        out = {"status": "failed", "errors": ["no_local_cover_row"]}
                    elif not pr["n_images_ok"]:
                        out = {"status": "no_images", "errors": []}  # explicit NULL cover, no call
                    else:
                        out = {"status": "failed", "errors": ["no_local_candidates"]}
                    self.write("cover", [self.cover_row(pr, out, None)])
                    self.inv[f"cover_null_{out['status']}"] += 1
                else:
                    src = self.reuse_cover_src(pr)
                    if src is not None:
                        out = {"status": "ok", "attempts": [], "result": {k: src[k] for k in (
                            "ranked_idx", "acceptable_idx", "default_tier")}}
                        row = self.cover_row(pr, out, None, {"local_part": src["local_part"], "run_id": src["run_id"],
                                                             "batch_uid": src.get("batch_uid")})
                        row["sent_order_idx"] = src.get("sent_order_idx")
                        row["source_attempts"] = src.get("attempts")
                        self.write("cover", [row])
                        self.inv["cover_reused"] += 1
                    else:
                        jobs.append((pos[b], {"stage": "cover", "bld": b, "part": p, "cands": pr["cands"],
                                              "batch_uid": f"{self.run_id}:c{self.inv['jobs'] + len(jobs)}"}))
        if reuse_rows:
            uid = f"{self.run_id}:reuse{self.inv['reuse_groups']}"
            self.inv["reuse_groups"] += 1
            job = {"batch_id": "reuse", "batch_uid": uid}
            rows = [self.label_row(it, {"status": "ok", "labels": src["labels"], "attempt": src.get("attempt")}, job,
                                   len(reuse_rows), {"local_part": src["local_part"], "batch_uid": src["batch_uid"],
                                                     "run_id": src.get("run_id")}) for it, src in reuse_rows]
            self.write("label", rows)
            self.inv["label_reused"] += len(rows)
        if "label" in self.stages:
            for b, p in win:
                if (b, p) not in skip:
                    self.maybe_building_done(self.win_proj[(b, p)])
        flush_tail = last_window and (final or self.limit is not None or self.flush_partial)
        self.held_partial = 0
        for i in range(0, len(lab_q), self.batch_size):
            chunk = lab_q[i:i + self.batch_size]
            if len(chunk) < self.batch_size and not flush_tail:
                self.held_partial = len(chunk)
                break
            jobs.append((pos[chunk[0]["bld"]], {
                "stage": "label", "items": chunk, "batch_id": f"b{self.batch_size}_" + "-".join(
                    str(x["img_idx"]) for x in chunk), "batch_uid": f"{self.run_id}:l{self.inv['jobs'] + len(jobs)}"}))
        # building order (a label batch sits at its first image's building), label before cover of the same building
        jobs.sort(key=lambda x: (x[0], 0 if x[1]["stage"] == "label" else 1))
        self.inv["jobs"] += len(jobs)
        return [j for _, j in jobs]

    def reuse_label_src(self, it):
        if not self.reuse:
            return None
        src = self.state.reuse_label.get((it["img_idx"], it["sha256"]))
        if src and src.get("prompt_sha256") == self.shas["prompt_label"] and src.get("model") == self.model and \
                src.get("transform_version") == cx.TRANSFORM_LABEL and src.get("reasoning_effort") == self.effort:
            return src
        return None

    def reuse_cover_src(self, pr):
        if not self.reuse or any(not c.get("sha256") for c in pr["cands"]):
            return None
        src = self.state.reuse_cover.get((pr["bld"], cand_copy_key(pr["cands"])))
        if src and src.get("prompt_sha256") == cx.cover_spec(COVER_VERSION)["prompt_sha256"] and \
                src.get("model") == self.model and src.get("reasoning_effort") == self.effort:
            return src
        return None

    # ---------------------------------------------------------------- execution
    def est_tokens(self, job) -> float:
        n = len(job["items"]) if job["stage"] == "label" else len(job["cands"])
        return 2 * (label_expected(n) if job["stage"] == "label" else cover_expected(n))

    def account(self, stage: str, c: dict):
        t = self.clock()
        c = {"ts": now_iso(t), "run_id": self.run_id, **c}
        self.w["calls"].write([c])
        self.ledger.record(stage, c["tokens"], c["n_images"], t, self.window_key())
        self.inv["calls"] += 1
        self.inv[f"{stage}_calls"] += 1
        self.inv["tokens"] += c["tokens"].get("total") or 0
        self.inv[f"{stage}_tokens"] += c["tokens"].get("total") or 0
        self.calls_since_probe += 1
        g = self.guards.add(stage, c["attempt"], c["n_images"], c["tokens"].get("total"))
        if g and not self.hard_stop:
            self.hard_stop = g
            self.log(f"HARD STOP: {g}")

    def handle(self, job: dict, res: dict, q: deque):
        for c in res.get("calls", []):
            self.account(job["stage"], c)
        self.ledger.save()
        if res.get("abort") == "auth_model":
            self.hard_stop = self.hard_stop or f"auth_or_model_error: {res.get('detail')}"
            self.log(f"HARD STOP: {self.hard_stop}")
            return
        if res.get("abort") == "usage_limit":
            self.usage_hits += 1
            q.appendleft(job)
            self.force_probe = True
            self.log(f"usage-limit error from codex ({res.get('detail')}) - re-probing quota")
            if self.usage_hits > 3:
                self.hard_stop = f"usage_limit errors persist while the probe allows calls: {res.get('detail')}"
            return
        self.usage_hits = 0
        if res.get("incomplete"):
            return
        if job["stage"] == "label":
            n = len(job["items"])
            rows = [self.label_row(it, res["rows"][it["img_idx"]], job, n) for it in job["items"]]
            self.write("label", rows)
            st = Counter(r["status"] for r in rows)
            self.inv["label_images_ok"] += st["ok"]
            self.inv["label_images_failed"] += st["failed"]
            for bp in dict.fromkeys((it["bld"], it["part"]) for it in job["items"]):
                pr = self.win_proj.get(bp)
                if pr is not None:
                    self.maybe_building_done(pr)
        else:
            pr = self.win_proj[(job["bld"], job["part"])]
            self.write("cover", [self.cover_row(pr, res, job)])
            self.inv[f"cover_{res['status']}"] += 1
        self.write_progress()

    def stop_submitting(self) -> bool:
        if self.stop_requested() and not self.stop_reason:
            self.stop_reason = "stop_file"
            self.log("STOP file found - finishing in-flight calls")
        return self.halted()

    def execute(self, jobs: list[dict]):
        q = deque(jobs)
        inflight = {}
        self._act_start = self.clock()
        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="codex") as ex:
            while q or inflight:
                if not self.stop_submitting() and (self.force_probe or self.calls_since_probe >= self.quota_every):
                    if inflight:
                        pass  # probe after the in-flight calls finish (a pause needs them drained anyway)
                    else:
                        self.active_s += self.clock() - self._act_start
                        self._act_start = None
                        ok = self.quota_gate()
                        self._act_start = self.clock()
                        if not ok:
                            break
                        self.state_name = "running"
                while (q and len(inflight) < self.workers and not self.stop_submitting()
                       and not self.force_probe and self.calls_since_probe < self.quota_every):
                    job = q[0]
                    if self.ledger.total + self.est_tokens(job) > self.token_cap:
                        self.hard_stop = f"token_cap: ledger {self.ledger.total} + est > cap {self.token_cap}"
                        self.log(f"HARD STOP: {self.hard_stop}")
                        break
                    q.popleft()
                    inflight[ex.submit(self.work, job)] = job
                if not inflight:
                    if self.halted() or not q:
                        break
                    continue
                done, _ = fwait(list(inflight), timeout=5.0, return_when=FIRST_COMPLETED)
                for f in done:
                    job = inflight.pop(f)
                    try:
                        res = f.result()
                    except OSError as e:
                        # transient Windows file/process locks (WinError 5, AV scans of the per-call temp dir):
                        # work() writes nothing before it returns, so the job is safe to re-run
                        self.log("worker OSError: " + "".join(traceback.format_exception(e)).strip().replace("\n", " | "))
                        tries = self._os_retries.get(id(job), 0) + 1
                        self._os_retries[id(job)] = tries
                        if tries > OS_ERROR_RETRIES:
                            self.hard_stop = self.hard_stop or f"worker_error: {fl._err(e)} (after {OS_ERROR_RETRIES} retries)"
                            self.log(f"HARD STOP: {self.hard_stop}")
                        else:
                            self.log(f"retrying job after OSError ({tries}/{OS_ERROR_RETRIES})")
                            self.sleep(OS_ERROR_BACKOFF_S * tries)
                            q.appendleft(job)
                        continue
                    except Exception as e:  # noqa: BLE001
                        self.hard_stop = self.hard_stop or f"worker_error: {fl._err(e)}"
                        self.log(f"HARD STOP: {self.hard_stop}")
                        continue
                    self.handle(job, res, q)
        self.active_s += self.clock() - self._act_start
        self._act_start = None
        self.win_proj = {}

    # ---------------------------------------------------------------- progress
    def counts(self, snap) -> dict:
        sel = self.selection(snap)
        latest = snap["latest"]
        lab_done = sum(1 for b in sel if (b, latest[b]) in self.state.label_done)
        cov_done = sum(1 for b in sel if (b, latest[b]) in self.state.cover)
        lab_rows = Counter(v["status"] for (b, p, _), v in self.state.label.items() if latest.get(b) == p)
        cov_rows = Counter(v["status"] for (b, p), v in self.state.cover.items() if latest.get(b) == p)
        tiers = Counter(str(v["default_tier"]) for (b, p), v in self.state.cover.items()
                        if latest.get(b) == p and v["status"] == "ok")
        routed_done = sum(m["n_routed"] for (b, p), m in self.state.label_done.items() if latest.get(b) == p)
        return {"sel": sel, "lab_done": lab_done, "cov_done": cov_done, "lab_rows": dict(lab_rows),
                "cov_rows": dict(cov_rows), "tiers": dict(tiers), "routed_done": routed_done}

    def write_progress(self, force=False, final=False):
        if not force and self.clock() - self._prog_t < 30:
            return
        self._prog_t = self.clock()
        snap = self.snap
        if snap is None:
            return
        c = self.counts(snap)
        total_sel = (min(self.limit, snap["selection_buildings"] or self.limit) if self.limit is not None
                     else snap["selection_buildings"]) or len(c["sel"])
        by = self.ledger.d["by_stage"]
        lab_tok = (by.get("label") or _zero())["tokens"]["total"]
        cov_tok = (by.get("cover") or _zero())["tokens"]["total"]
        # remaining tokens: measured per-building averages once >= 20 buildings are done, else N100 priors
        lab_avg = lab_tok / c["lab_done"] if c["lab_done"] >= 20 and lab_tok else label_expected(860 / 407)
        cov_avg = cov_tok / c["cov_done"] if c["cov_done"] >= 20 and cov_tok else cover_expected(4400 / 407)
        rem = (max(0, total_sel - c["lab_done"]) * lab_avg * ("label" in self.stages)
               + max(0, total_sel - c["cov_done"]) * cov_avg * ("cover" in self.stages))
        act = self.active_s + (self.clock() - self._act_start if self._act_start is not None else 0.0)
        tph = self.inv["tokens"] / (act / 3600) if act > 60 else None
        tpp = self.tokens_per_pct()
        q = self.quota or {}
        prog = {"version": VERSION, "ts": now_iso(self.clock()), "run_id": self.run_id, "pid": os.getpid(),
                "state": self.state_name, "final": final, "stop_reason": self.hard_stop or self.stop_reason,
                "hard_stop": self.hard_stop is not None, "stages": list(self.stages), "follow": self.follow,
                "local": {"checkpointed_buildings": len(snap["latest"]), "selection_buildings": snap["selection_buildings"],
                          "local_final": snap["local_final"], "local_ended": snap["local_ended"],
                          "local_stop_reason": snap["local_stop_reason"]},
                "selection_buildings": total_sel,
                "label": {"buildings_done": c["lab_done"], "routed_images_in_done_buildings": c["routed_done"],
                          "image_rows_by_status": c["lab_rows"], "held_partial_batch_images": self.held_partial,
                          "reused_this_run": self.inv["label_reused"]},
                "cover": {"buildings_done": c["cov_done"], "rows_by_status": c["cov_rows"],
                          "default_tier_counts": c["tiers"], "reused_this_run": self.inv["cover_reused"]},
                "deferred_retryable_buildings": len(self.deferred),
                "tokens": {"ledger_total": self.ledger.total, "token_cap": self.token_cap, "label": lab_tok,
                           "cover": cov_tok, "this_run": self.inv["tokens"], "calls_this_run": self.inv["calls"],
                           "label_tokens_per_image": round(lab_tok / max(1, (by.get("label") or _zero())["images_sent"]), 1)
                           if lab_tok else None},
                "eta": {"remaining_tokens_est": round(rem), "active_tokens_per_hour": round(tph) if tph else None,
                        "eta_h_active": round(rem / tph, 1) if tph else None,
                        "tokens_per_quota_pct": round(tpp) if tpp else None,
                        "eta_weeks_at_stop_line": round(rem / (tpp * self.stop_pct), 2) if tpp else None},
                "quota": {"weekly_used_percent": q.get("weekly_used_percent"), "stop_pct": self.stop_pct,
                          "next_reset_utc": q.get("weekly_resets_at_utc"), "probed_at": q.get("probed_at"),
                          "calls_since_probe": self.calls_since_probe, "probe_every": self.quota_every,
                          "paused_until_utc": now_iso(self.paused_until) if self.paused_until else None,
                          "paused_total_h": round(self.pause_total_s / 3600, 2)},
                "guards": self.guards.state(), "this_run": dict(self.inv)}
        fl.atomic_write_json(self.out / "progress.json", prog)
        return prog

    # ---------------------------------------------------------------- main loop
    def all_done(self, snap) -> bool:
        sel = self.selection(snap)
        if any(not self.stage_done(b, snap["latest"][b]) for b in sel):
            return False
        if self.limit is not None:
            return len(sel) >= self.limit or snap["local_final"]
        return snap["local_final"]

    def run(self) -> int:
        lock = InstanceLock(self.out)
        lock.acquire()
        try:
            self._open()
            self.event({"event": "start", "version": VERSION, "argv": self.argv, "engine_sha256": self.engine_sha,
                        "stages": list(self.stages), "workers": self.workers, "follow": self.follow,
                        "model": self.model, "effort": self.effort, "limit_buildings": self.limit})
            self.ledger.d["runs"].append({"run_id": self.run_id, "started": now_iso(self.clock()), "argv": self.argv})
            self.ledger.save()
            self.snap = self.view.snapshot()
            mt = self.snap["manifest_engine_tag"]
            if mt is not None and mt != self.engine_tag:
                self.hard_stop = f"codex_engine_sha_mismatch: local manifest {mt} != {self.engine_tag}"
            self.state_name = "running"
            if not self.hard_stop and self.stop_requested():
                self.stop_reason = "stop_file"
            try:
                self.loop()
            except Exception as e:  # noqa: BLE001  (fail-closed: recorded as a hard stop with an end event)
                import traceback
                self.log(traceback.format_exc())
                self.hard_stop = self.hard_stop or f"exception: {fl._err(e)}"
            return self.finish()
        finally:
            if hasattr(self, "w"):
                self._close()
            lock.release()

    def loop(self):
        if not self.halted():
            self.quota_gate()
        waiting_logged = None
        while not self.halted():
            if self.stop_requested():
                self.stop_reason = "stop_file"
                break
            self.snap = snap = self.view.snapshot()
            writes0 = self.n_writes
            self.mark_superseded(snap)
            jobs = self.plan(snap)
            if self.halted():
                break
            self.write_progress(force=True)
            if jobs:
                waiting_logged = None
                nl = sum(1 for j in jobs if j["stage"] == "label")
                self.log(f"[{now_iso(self.clock())}] window: {nl} label batches + {len(jobs) - nl} cover calls "
                         f"(ledger {self.ledger.total:,} tok)")
                self.execute(jobs)
                continue
            if self.all_done(snap):
                self.stop_reason = None
                self.state_name = "done"
                break
            if self.n_writes > writes0:
                continue  # this window was settled without calls (reuse / NULL rows / markers): plan the next
            if not self.follow:
                self.state_name = "idle"
                break
            self.state_name = "following"
            key = (len(snap["latest"]), snap["local_final"], self.held_partial, len(self.deferred))
            if key != waiting_logged:
                waiting_logged = key
                self.log(f"[{now_iso(self.clock())}] follow: waiting for local checkpoints "
                         f"({len(snap['latest'])} checkpointed, local_final={snap['local_final']}, held partial "
                         f"batch {self.held_partial} img, deferred {len(self.deferred)} bld)")
            self.write_progress(force=True)
            t_end = self.clock() + self.poll_s
            while self.clock() < t_end and not self.stop_requested():
                self.sleep(min(10.0, max(0.0, t_end - self.clock())))

    def finish(self) -> int:
        if self.hard_stop:
            self.state_name = "hard_stop"
        elif self.stop_reason:
            self.state_name = "stopped"
        prog = self.write_progress(force=True, final=True)
        self.ledger.d["runs"][-1].update({"ended": now_iso(self.clock()), "calls": self.inv["calls"],
                                          "tokens": self.inv["tokens"], "state": self.state_name,
                                          "stop_reason": self.hard_stop or self.stop_reason})
        self.ledger.save()
        self.event({"event": "end", "state": self.state_name, "stop_reason": self.hard_stop or self.stop_reason,
                    "this_run": dict(self.inv)})
        self.log(json.dumps({"state": self.state_name, "stop_reason": self.hard_stop or self.stop_reason,
                             "label": prog["label"] if prog else None, "cover": prog["cover"] if prog else None,
                             "tokens": prog["tokens"] if prog else None}, ensure_ascii=False))
        return 2 if self.hard_stop else 0


# ====================================================================== dry run (read-only estimate)
def dry_run(local_out: Path, out: Path, stages, limit=None, window=400) -> dict:
    view = LocalView(local_out, fl.sha256_file(CODEX_ENGINE_PATH)[:16])
    snap = view.snapshot()
    st = OutState(out)
    sel = snap["order"][:limit] if limit is not None else snap["order"]
    pend = [(b, snap["latest"][b]) for b in sel]
    agg = Counter()
    tags = set()
    for i in range(0, len(pend), window):
        prj = view.projections(snap, pend[i:i + window])
        for (b, p), pr in prj.items():
            tags.update(pr["engine_tags"])
            agg["buildings"] += 1
            agg["deferred_retryable"] += pr["retryable_failed"]
            if "label" in stages and (b, p) not in st.label_done:
                n = sum(1 for it in pr["routed"] if not st.label_item_done(b, p, it["img_idx"]))
                agg["label_images_pending"] += n
                agg["label_tokens_est"] += label_expected(n)
            if "cover" in stages and (b, p) not in st.cover:
                if pr["cands"]:
                    agg["cover_calls_pending"] += 1
                    agg["cover_images_pending"] += len(pr["cands"])
                    agg["cover_tokens_est"] += cover_expected(len(pr["cands"]))
                else:
                    agg["cover_null_rows"] += 1
    agg = dict(agg)
    agg["label_tokens_est"] = round(agg.get("label_tokens_est", 0))
    agg["cover_tokens_est"] = round(agg.get("cover_tokens_est", 0))
    agg["label_calls_est"] = -(-agg.get("label_images_pending", 0) // 8)
    sb = snap["selection_buildings"] or 0
    tot = agg["label_tokens_est"] + agg["cover_tokens_est"]
    return {"checkpointed_buildings": len(snap["latest"]), "local_final": snap["local_final"],
            "selection_buildings": sb, "engine_tags_in_rows": sorted(tags),
            "engine_tag_now": view.engine_tag, "pending": agg, "tokens_est_checkpointed": tot,
            "tokens_est_full_extrapolated": round(tot / agg["buildings"] * sb) if agg.get("buildings") and sb else None}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--local-out", default=str(DEFAULT_LOCAL))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--stages", default="label,cover")
    ap.add_argument("--follow", action="store_true", help="poll for new local checkpoints; exit when local is final "
                                                          "and everything is done")
    ap.add_argument("--poll-minutes", type=float, default=5.0)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--model", default=cx.DEFAULT_MODEL)
    ap.add_argument("--effort", default=cx.DEFAULT_EFFORT)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--window-buildings", type=int, default=400)
    ap.add_argument("--limit-buildings", type=int, default=None,
                    help="smoke: only the first N checkpointed buildings (checkpoint order; a later run continues)")
    ap.add_argument("--quota-every", type=int, default=50)
    ap.add_argument("--weekly-stop-pct", type=float, default=70.0)
    ap.add_argument("--pause-margin-s", type=float, default=300.0)
    ap.add_argument("--max-pause-hours", type=float, default=8 * 24)
    ap.add_argument("--token-cap", type=int, default=460_000_000, help="cumulative ledger cap (plan ~382M)")
    ap.add_argument("--max-retry-rate", type=float, default=0.10)
    ap.add_argument("--retry-window", type=int, default=100)
    ap.add_argument("--retry-min-calls", type=int, default=50)
    ap.add_argument("--max-drift", type=float, default=0.30)
    ap.add_argument("--drift-window", type=int, default=100)
    ap.add_argument("--drift-min-calls", type=int, default=20)
    ap.add_argument("--max-no-usage-streak", type=int, default=6)
    ap.add_argument("--no-reuse", action="store_true")
    ap.add_argument("--redo-failed", action="store_true", help="re-send rows that ended failed in earlier runs")
    ap.add_argument("--no-defer-retryable", action="store_true")
    ap.add_argument("--flush-partial", action="store_true", help="send the last partial label batch even if the "
                                                                  "local run is not final")
    ap.add_argument("--dry-run", action="store_true", help="read-only pending/estimate, no codex calls, no writes")
    a = ap.parse_args(argv)
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    stages = tuple(s.strip() for s in a.stages.split(",") if s.strip())
    if not set(stages) <= {"label", "cover"} or not stages:
        ap.error("--stages: label and/or cover")
    local_out, out = Path(a.local_out), Path(a.out)
    local_out = local_out if local_out.is_absolute() else ROOT / local_out
    out = out if out.is_absolute() else ROOT / out
    if local_out.resolve() == out.resolve() or local_out.resolve() in out.resolve().parents:
        ap.error("--out must not be the local run's out dir or inside it (never write there)")
    if a.dry_run:
        print(json.dumps(dry_run(local_out, out, stages, a.limit_buildings, a.window_buildings), indent=1))
        return 0
    g = Guards(a.max_retry_rate, a.retry_window, a.retry_min_calls, a.max_drift, a.drift_window, a.drift_min_calls,
               a.max_no_usage_streak)
    r = CodexRunner(local_out, out, stages=stages, workers=a.workers, follow=a.follow, poll_s=a.poll_minutes * 60,
                    model=a.model, effort=a.effort, batch_size=a.batch_size, window_buildings=a.window_buildings,
                    quota_every=a.quota_every, weekly_stop_pct=a.weekly_stop_pct, pause_margin_s=a.pause_margin_s,
                    max_pause_h=a.max_pause_hours, token_cap=a.token_cap, guards=g, reuse=not a.no_reuse,
                    redo_failed=a.redo_failed, defer_retryable=not a.no_defer_retryable,
                    limit_buildings=a.limit_buildings, flush_partial=a.flush_partial,
                    argv=list(argv) if argv is not None else sys.argv[1:])
    return r.run()


if __name__ == "__main__":
    raise SystemExit(main())

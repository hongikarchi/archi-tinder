"""Screen test that pins how the swipe session behaves today (frontend/src/hooks/useSwipeSession.ts).

Builds the frontend, serves it with `vite preview` on its own port and drives it
with Playwright. Every API and photo request is answered here with made-up data:
no backend, no database, no account, no .env value. See web-testing/AGENTS.md.
"""

import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
import zlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
PORT = int(os.environ.get("SWIPE_TEST_PORT", "5199"))
APP = f"http://127.0.0.1:{PORT}"
API_HOST = "api.swipetest.invalid"
PHOTO_HOST = "photos.swipetest.invalid"
API_BASE = f"https://{API_HOST}/api/v1"
WORKERS = 3
FONT_HOSTS = {"fonts.googleapis.com", "fonts.gstatic.com"}

USER = "1"
SID = "11111111-1111-4111-8111-111111111111"
PID = "22222222-2222-4222-8222-222222222222"
ACTION = "__action_card__"

SWIPES = f"/analysis/sessions/{SID}/swipes/"
STATE = f"/analysis/sessions/{SID}/state/"
RESULT = f"/analysis/sessions/{SID}/result/"
START = "/analysis/sessions/"
PROJECT = f"/projects/{PID}/"
REPORT = f"/projects/{PID}/report/generate/"
REPORT_IMAGE = f"/projects/{PID}/report/generate-image/"

# Header/tab-bar background calls. Their timing is not part of the swipe
# session, so they are answered but left out of the ordered call list.
NOISE = {
    ("GET", "/auth/me/"): {"user_id": 1, "display_name": "Tester", "features": {}},
    ("GET", "/notifications/unread-count/"): {"count": 0},
    ("POST", "/telemetry/image-load/"): {},
}

REPORT_BODY = {"persona_type": "Quiet Concrete", "one_liner": "Calm and heavy.",
               "description": "Made-up report.", "dominant_programs": [], "dominant_styles": [],
               "dominant_materials": []}


def _png(width=40, height=60):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\x00" + b"\x88\x88\x88" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


PNG = _png()


# -- made-up data ------------------------------------------------------------

def bld(letter):
    return f"bld_{letter}"


def card(letter):
    if letter is None:
        return None
    if letter == ACTION:
        return {"canonical_bld_id": ACTION, "card_type": "action"}
    return {"canonical_bld_id": bld(letter), "name": f"Tower {letter}",
            "image_url": f"https://{PHOTO_HOST}/{letter}.png"}


def progress(n, likes=None, **extra):
    likes = n if likes is None else likes
    return {"phase": "exploring", "swipe_count": n, "like_count": likes,
            "dislike_count": n - likes, "target_swipes": 10, **extra}


def session(next_, pf=None, pf2=None, n=0, **extra):
    return {"session_id": SID, "project_id": PID, "next_image": card(next_),
            "prefetch_image": card(pf), "prefetch_image_2": card(pf2),
            "progress": progress(n), "is_analysis_completed": False, **extra}


def swipe_reply(next_, pf=None, pf2=None, n=1, done=False, **extra):
    return {"accepted": True, "next_image": card(next_), "prefetch_image": card(pf),
            "prefetch_image_2": card(pf2), "progress": progress(n),
            "is_analysis_completed": done, **extra}


def swipe_call(letter, buffer, action="like"):
    return ("POST", SWIPES, {
        "canonical_bld_id": bld(letter), "action": action,
        "idempotency_key": f"swp_{SID}_{bld(letter)}",
        "client_buffer_ids": [bld(x) for x in buffer],
    })


START_CALLS = [
    ("POST", "/taste/recognize/", {"text": "quiet concrete", "exclude_ids": []}),
    ("POST", START, {
        "project_id": "proj_<ts>", "name": "Untitled Project", "filters": {},
        "raw_query": "quiet concrete",
        "taste_tags": [{"axis": "style", "value": "minimal", "label_en": "Minimal", "label_ko": "미니멀"}],
        "start_ids": [bld("S1"), bld("S2"), bld("S3")],
    }),
]


# -- the mocked world --------------------------------------------------------

class Hold:
    """A reply the scenario releases by hand."""

    def __init__(self):
        self.route = None

    def release(self, body, status=200):
        assert self.route, "released a request that never arrived"
        fulfill_json(self.route, body, status)


class Status:
    def __init__(self, status, body):
        self.status, self.body = status, body


ABORT = "abort"


def fulfill_json(route, body, status=200):
    route.fulfill(status=status, body=json.dumps(body), content_type="application/json",
                  headers={"Access-Control-Allow-Origin": "*"})


class World:
    def __init__(self, browser):
        self.calls = []        # (method, path[?query], body) in arrival order
        self.times = []
        self.noise = []
        self.photos = []       # photo names in request order
        self.held_photos = {}  # name -> [routes]
        self.hold_names = set()
        self.replies = {}      # (method, path) -> [reply, ...] consumed in order
        self.problems = []
        self.context = browser.new_context(viewport={"width": 390, "height": 844})
        self.context.route("**/*", self._route)
        self.context.add_init_script(f"""
          if (location.origin === {json.dumps(APP)} && !sessionStorage.getItem('swipetest_seeded')) {{
            sessionStorage.setItem('swipetest_seeded', '1')
            sessionStorage.setItem('archithon_user', '{USER}')
            localStorage.setItem('archithon_access', 'fake-access')
            localStorage.setItem('archithon_refresh', 'fake-refresh')
            localStorage.setItem('archithon_language', 'en')
            localStorage.setItem('archithon_dismiss_tutorial_seen', '1')
          }}
          // Record photos the app has finished decoding: only those count as ready.
          window.__decoded = []
          const decode = HTMLImageElement.prototype.decode
          HTMLImageElement.prototype.decode = function () {{
            const src = this.src
            return decode.call(this).then(v => {{ window.__decoded.push(src); return v }})
          }}
        """)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.page.on("pageerror", lambda e: self.problems.append(f"page error: {e}"))

    # -- routing

    def _route(self, route):
        request = route.request
        url = urlsplit(request.url)
        if url.scheme in ("data", "blob") or f"{url.scheme}://{url.netloc}" == APP:
            if url.path.startswith(("/api", "/media")):
                self.problems.append(f"API call to the preview server: {request.url}")
                return route.abort()
            return route.continue_()
        if url.hostname == PHOTO_HOST:
            name = url.path.strip("/").removesuffix(".png")
            self.photos.append(name)
            if name in self.hold_names:
                self.held_photos.setdefault(name, []).append(route)
                return None
            return route.fulfill(status=200, body=PNG, content_type="image/png")
        if url.hostname in FONT_HOSTS:
            return route.fulfill(status=200, body="", content_type="text/css")
        if url.hostname == API_HOST:
            return self._api(route, request, url)
        self.problems.append(f"unexpected host: {request.url}")
        return route.abort()

    def _api(self, route, request, url):
        method = request.method
        path = url.path.removeprefix("/api/v1")
        if (method, path) in NOISE:
            self.noise.append((method, path))
            return fulfill_json(route, NOISE[(method, path)])
        raw = request.post_data
        body = json.loads(raw) if raw else None
        if path == START and isinstance(body, dict):
            body["project_id"] = re.sub(r"^proj_\d+$", "proj_<ts>", str(body.get("project_id")))
        self.calls.append((method, path + (f"?{url.query}" if url.query else ""), body))
        self.times.append(time.monotonic())
        queue = self.replies.get((method, path))
        if not queue:
            self.problems.append(f"unmocked API call: {method} {path} {body}")
            return fulfill_json(route, {"detail": "unmocked"}, 599)
        reply = queue.pop(0)
        if reply == ABORT:
            return route.abort("failed")
        if isinstance(reply, Hold):
            reply.route = route
            return None
        if isinstance(reply, Status):
            return fulfill_json(route, reply.body, reply.status)
        return fulfill_json(route, reply)

    def on(self, method, path, *replies):
        self.replies.setdefault((method, path), []).extend(replies)

    def release_photo(self, name):
        self.hold_names.discard(name)
        for route in self.held_photos.pop(name, []):
            route.fulfill(status=200, body=PNG, content_type="image/png")

    # -- waiting

    def wait(self, what, condition, timeout=5.0):
        end = time.monotonic() + timeout
        while True:
            if condition():
                return
            if time.monotonic() > end:
                raise AssertionError(f"timed out waiting for {what}; calls so far: {self.short_calls()}")
            self.page.wait_for_timeout(20)

    def short_calls(self):
        return [f"{m} {p}" for m, p, _ in self.calls]

    def count(self, method, path):
        return sum(1 for m, p, _ in self.calls if m == method and p.split("?")[0] == path)

    def wait_calls(self, method, path, n, timeout=5.0):
        self.wait(f"{n} x {method} {path}", lambda: self.count(method, path) >= n, timeout)

    # -- what is on screen

    def top_title(self):
        return self.page.evaluate("""() => {
          const top = document.querySelector('div[aria-hidden="false"]')
          if (!top || !top.offsetParent) return null
          const img = top.querySelector('img[alt]:not([alt=""])')
          return img ? img.alt : (top.innerText.includes('TASTE FOUND') ? 'ACTION' : null)
        }""")

    def top_in_view(self):
        """False once the top card has flown off the screen."""
        return self.page.evaluate("""() => {
          const frame = document.querySelector('div[aria-hidden="false"] > div')
          if (!frame) return false
          const r = frame.getBoundingClientRect()
          return r.right > 40 && r.left < innerWidth - 40 && r.bottom > 40 && r.top < innerHeight - 40
        }""")

    def loading(self):
        return self.page.evaluate("""() => [...document.querySelectorAll('div')]
          .some(d => d.style.animationName === 'spin' && d.offsetParent)""")

    def see(self, text):
        return self.page.get_by_text(text, exact=True).first.is_visible()

    def wait_card(self, title, timeout=5.0):
        self.wait(f"card {title!r} on screen (now {self.top_title()!r})",
                  lambda: self.top_title() == title and self.top_in_view(), timeout)

    def wait_decoded(self, letter):
        url = f"https://{PHOTO_HOST}/{letter}.png"
        self.wait(f"photo {letter} decoded", lambda: self.page.evaluate("u => window.__decoded.includes(u)", url))

    # -- user actions

    def key(self, direction="right"):
        self.page.keyboard.press("ArrowRight" if direction == "right" else "ArrowLeft")

    def drag(self, dx=260):
        box = self.page.locator('div[aria-hidden="false"] > div').first.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 3
        self.page.mouse.move(x, y)
        self.page.mouse.down()
        for step in range(1, 6):
            self.page.mouse.move(x + dx * step / 5, y)
            self.page.wait_for_timeout(16)
        self.page.mouse.up()

    def click(self, name):
        self.page.get_by_role("button", name=name, exact=True).click()

    def start(self, first_reply):
        """Taste start through the UI, up to the swipe screen."""
        cards = [{"card": card(f"S{i}"), "matched_keys": [], "hit": 1, "total": 1} for i in (1, 2, 3)]
        self.on("POST", "/taste/recognize/", {
            "source": "dictionary",
            "tags": [{"axis": "style", "value": "minimal", "label_en": "Minimal", "label_ko": "미니멀"}],
            "cards": cards,
        })
        self.on("POST", START, first_reply)
        self.page.goto(f"{APP}/search")
        self.page.locator("textarea").fill("quiet concrete")
        self.page.locator("textarea").press("Enter")
        self.page.locator("[data-taste-cta]").click()
        self.wait("the swipe screen", lambda: self.page.url == f"{APP}/swipe")

    def started(self, next_="A", pf="B", pf2="C", ready=True):
        """start(), wait for the first card and drop the start calls from the log."""
        self.start(session(next_, pf, pf2))
        self.wait_card("ACTION" if next_ == ACTION else f"Tower {next_}")
        if ready and pf and pf != ACTION:
            self.wait_decoded(pf)
        self.expect(START_CALLS)
        self.calls.clear()
        self.times.clear()

    def settle(self, ms=250):
        """Give a call that must NOT happen the time to show up."""
        self.page.wait_for_timeout(ms)

    def expect(self, calls):
        actual = [list(c) for c in self.calls]
        wanted = [list(c) for c in calls]
        if actual != wanted:
            lines = ["API calls differ.", "expected:"]
            lines += [f"  {json.dumps(c, ensure_ascii=False)}" for c in wanted]
            lines += ["actual:"]
            lines += [f"  {json.dumps(c, ensure_ascii=False)}" for c in actual]
            raise AssertionError("\n".join(lines))

    def stored_project(self):
        projects = json.loads(self.page.evaluate(f"localStorage.getItem('archithon_projects_{USER}')") or "[]")
        return projects[0] if projects else None

    def close(self):
        self.page.close()
        self.context.unroute_all(behavior="ignoreErrors")   # requests still held
        self.context.close()


# -- scenarios ---------------------------------------------------------------

def taste_start_and_swipe_body(w):
    w.start(session("A", "B", "C"))
    w.wait_card("Tower A")
    w.wait_decoded("B")
    assert w.see("0%") and w.see("Exploring")
    w.on("POST", SWIPES, swipe_reply("D", n=1), swipe_reply("E", n=2))
    w.key("right")
    w.wait_card("Tower B")
    w.wait_decoded("D")
    w.wait("progress 7%", lambda: w.see("7%"))
    w.drag(-260)                                # one swipe by mouse drag
    w.wait_card("Tower C")
    w.wait_decoded("E")
    w.expect(START_CALLS + [swipe_call("A", "BC"), swipe_call("B", "CD", "dislike")])
    w.wait("both swipes stored", lambda: w.stored_project()["swipedIds"] == [bld("A"), bld("B")])
    project = w.stored_project()
    assert project["sessionId"] == SID and project["backendId"] == PID
    assert [c["image_id"] for c in project["likedBuildings"]] == [bld("A")]


def fast_path_fills_tail_from_next_image(w):
    w.started()
    held = Hold()
    w.on("POST", SWIPES, held, swipe_reply("E", n=2))
    w.key()
    w.wait_card("Tower B")                      # before the response
    w.wait_calls("POST", SWIPES, 1)
    assert not w.loading() and w.see("7%"), "optimistic progress on the fast path"
    held.release(swipe_reply("D", pf="X", pf2="Y", n=1))
    w.wait_decoded("D")
    w.wait_decoded("C")
    assert "X" not in w.photos and "Y" not in w.photos, "prefetch_image(s) were used on the fast path"
    w.key()
    w.wait_card("Tower C")
    w.wait_decoded("E")
    w.expect([swipe_call("A", "BC"), swipe_call("B", "CD")])
    assert "X" not in w.photos and "Y" not in w.photos, "prefetch_image(s) were used on the fast path"


def slow_path_waits_and_rebuilds_queue(w):
    w.hold_names.add("B")
    w.started(ready=False)
    w.wait("photo B requested", lambda: "B" in w.held_photos)
    held = Hold()
    w.on("POST", SWIPES, held, swipe_reply("Z", n=2))
    w.hold_names.add("D")
    w.key()
    w.wait_calls("POST", SWIPES, 1)
    w.wait("loading overlay", w.loading)
    assert w.top_title() == "Tower A", "the swiped card stays the current card"
    assert not w.top_in_view(), "today the current card has flown off; only the card under it shows"
    assert w.see("0%"), "no optimistic progress on the slow path"
    held.release(swipe_reply("D", pf="E", pf2="F", n=1))
    w.wait("photo D requested", lambda: "D" in w.held_photos)
    w.settle()
    assert w.top_title() == "Tower A" and w.loading(), "card changed before its photo arrived"
    w.release_photo("D")
    w.release_photo("B")
    w.wait_card("Tower D")
    w.wait_decoded("E")
    w.key()
    w.wait_card("Tower E")
    w.wait_calls("POST", SWIPES, 2)
    w.expect([swipe_call("A", "BC"), swipe_call("D", "EF")])


def one_card_buffer_keeps_the_new_card(w):
    """A normal swipe with one card buffered: next_image becomes the next card."""
    w.started(pf="B", pf2=None)
    w.on("POST", SWIPES, swipe_reply("D", n=1), swipe_reply("E", n=2))
    w.key()
    w.wait_card("Tower B")
    w.wait_decoded("D")
    w.key()
    w.wait_card("Tower D")
    w.wait_calls("POST", SWIPES, 2)
    w.expect([swipe_call("A", "B"), swipe_call("B", "D")])


def gap_in_prefetch_is_closed(w):
    """prefetch_image_2 without prefetch_image, from a start and from a swipe."""
    w.started(pf=None, pf2="C")
    w.wait_decoded("C")
    w.hold_names.add("D")
    w.on("POST", SWIPES, swipe_reply("D", n=1), swipe_reply("E", pf2="F", n=2),
         swipe_reply("G", n=3))
    w.key()
    w.wait_card("Tower C")                      # A -> C
    w.wait_calls("POST", SWIPES, 1)
    w.wait("photo D requested", lambda: "D" in w.held_photos)
    w.settle()
    w.key()                                     # D not ready: slow path, queue from reply
    w.wait_calls("POST", SWIPES, 2)             # saved while D was still loading
    w.release_photo("D")
    w.wait_card("Tower E")
    w.wait_decoded("F")
    w.key()
    w.wait_card("Tower F")
    w.wait_calls("POST", SWIPES, 3)
    w.expect([swipe_call("A", "C"), swipe_call("C", "D"), swipe_call("E", "F")])


def null_next_image_slow_path_asks_state(w):
    w.started(pf=None, pf2=None)
    w.on("POST", SWIPES, swipe_reply(None, n=1))
    w.on("GET", STATE, session("F", "G", n=1))
    w.key()
    w.wait_card("Tower F")
    assert w.see("7%")
    w.expect([swipe_call("A", ""), ("GET", STATE, None)])


def null_next_image_fast_path_does_not_ask_state(w):
    w.started()
    w.on("POST", SWIPES, swipe_reply(None, n=1), swipe_reply("E", n=2))
    w.key()
    w.wait_card("Tower B")
    w.wait_calls("POST", SWIPES, 1)
    w.settle()
    w.key()
    w.wait_card("Tower C")
    w.wait_calls("POST", SWIPES, 2)
    w.expect([swipe_call("A", "BC"), swipe_call("B", "C")])


def action_card_right_opens_results(w):
    w.started(pf=ACTION, pf2=None)
    w.on("POST", SWIPES, swipe_reply("D", n=1))
    w.key()
    w.wait_card("ACTION")
    w.wait_decoded("D")
    w.on("GET", RESULT, {"liked_images": [card("A")], "predicted_images": []})
    w.on("POST", REPORT, {"final_report": REPORT_BODY, "axis_scores": {}})
    w.on("POST", REPORT_IMAGE, {"image_data": "aGk=", "mime_type": "image/png"})
    w.key("right")
    w.wait("results screen", lambda: w.page.url == f"{APP}/result/{SID}")
    w.wait("save button", lambda: w.page.get_by_role("button", name="Save and go to profile").count() > 0)
    w.wait_calls("POST", REPORT_IMAGE, 1)
    w.settle()
    w.expect([
        swipe_call("A", ""),
        ("GET", RESULT, None),
        ("POST", REPORT, {"client_liked_count": 1}),
        ("POST", REPORT_IMAGE, None),
    ])


def action_card_left_keeps_exploring(w):
    w.started(pf=ACTION, pf2="C")
    w.on("POST", SWIPES, swipe_reply("D", n=1), swipe_reply("E", n=2))
    w.key()
    w.wait_card("ACTION")
    w.wait_decoded("D")
    w.wait_decoded("C")
    finish = w.page.get_by_role("button", name="Finish & View Report →")
    assert finish.count() == 0
    w.key("left")
    w.wait_card("Tower C")
    finish.wait_for()
    w.key()
    w.wait_card("Tower D")
    w.wait_calls("POST", SWIPES, 2)
    w.expect([swipe_call("A", "C"), swipe_call("C", "D")])


def action_card_left_shows_the_tail_card(w):
    """Only the action card buffered: next_image fills the first empty slot."""
    w.started(pf=ACTION, pf2=None)
    w.on("POST", SWIPES, swipe_reply("D", n=1))
    w.key()
    w.wait_card("ACTION")
    w.wait_decoded("D")
    w.key("left")
    w.wait_card("Tower D")
    w.settle()
    w.expect([swipe_call("A", "")])


def action_card_left_with_empty_queue_asks_state(w):
    w.started(next_=ACTION, pf=None, pf2=None)
    w.on("GET", STATE, session("F", "G", n=0))
    w.key("left")
    w.wait_card("Tower F")
    w.page.get_by_role("button", name="Finish & View Report →").wait_for()
    w.expect([("GET", STATE, None)])


RETRYING = "Check your network connection. Retrying…"
SWIPE_AGAIN = "Check your network connection, then swipe the card again."
NOT_SAVED = "Your last swipe was not saved. Check your network connection."


def network_error_one_resend_succeeds(w):
    w.started(pf=None, pf2=None)
    w.on("POST", SWIPES, ABORT, swipe_reply("D", n=1))
    w.key()
    w.wait_card("Tower D")
    assert not w.see(RETRYING)
    w.expect([swipe_call("A", "")] * 2)
    assert w.times[1] - w.times[0] < 1.0, "the resend is immediate"


def network_error_slow_path_retries_once_then_stops(w):
    w.started(pf=None, pf2=None)
    w.on("POST", SWIPES, ABORT, ABORT, ABORT, ABORT)
    w.key()
    w.wait("retry message", lambda: w.see(RETRYING))
    w.wait_card("Tower A")                      # back while the retry waits
    w.wait_calls("POST", SWIPES, 4, timeout=6)
    w.wait("give-up message", lambda: w.see(SWIPE_AGAIN))
    assert not w.see(RETRYING) and not w.loading()
    w.wait_card("Tower A")
    w.expect([swipe_call("A", "")] * 4)
    assert w.times[1] - w.times[0] < 1.0 and w.times[2] - w.times[1] >= 1.4, w.times
    w.settle(1700)                              # no further retry
    w.expect([swipe_call("A", "")] * 4)
    # A drag and then an arrow key act on the returned card.
    w.on("POST", SWIPES, ABORT, ABORT, ABORT, ABORT, swipe_reply("D", n=1))
    w.drag(-260)
    w.wait_calls("POST", SWIPES, 8, timeout=6)
    w.wait("give-up message again", lambda: w.see(SWIPE_AGAIN))
    w.wait_card("Tower A")
    w.key()
    w.wait_card("Tower D")
    w.expect([swipe_call("A", "")] * 4 + [swipe_call("A", "", "dislike")] * 4 + [swipe_call("A", "")])


def network_error_slow_path_auto_retry_succeeds(w):
    w.started(pf=None, pf2=None)
    w.on("POST", SWIPES, ABORT, ABORT, swipe_reply("D", n=1))
    w.key()
    w.wait("retry message", lambda: w.see(RETRYING))
    w.wait_card("Tower A")
    w.wait_card("Tower D", timeout=6)
    w.wait("message cleared", lambda: not w.see(RETRYING))
    w.expect([swipe_call("A", "")] * 3)
    assert w.times[2] - w.times[1] >= 1.4


def network_error_swipe_replaces_waiting_retry(w):
    w.started(pf=None, pf2=None)
    w.on("POST", SWIPES, ABORT, ABORT, ABORT, ABORT, swipe_reply("D", n=1))
    w.key()
    w.wait("retry message", lambda: w.see(RETRYING))
    w.wait_card("Tower A")
    w.key("left")                               # before the 1.5 s retry
    w.wait_card("Tower D", timeout=6)
    w.settle(1700)
    # The first swipe's "like" is not sent again; the new one gets its own retry.
    w.expect([swipe_call("A", "")] * 2 + [swipe_call("A", "", "dislike")] * 3)


def network_error_fast_path_keeps_new_card(w):
    w.started()
    w.on("POST", SWIPES, ABORT, ABORT, swipe_reply("E", n=1))
    w.key()
    w.wait_card("Tower B")
    w.wait("not-saved message", lambda: w.see(NOT_SAVED))
    assert not w.see(RETRYING)
    w.settle(1700)                              # no 1.5 s retry on this path
    assert w.top_title() == "Tower B"
    w.expect([swipe_call("A", "BC")] * 2)
    w.key()
    w.wait_card("Tower C")
    w.wait_calls("POST", SWIPES, 3)
    w.expect([swipe_call("A", "BC")] * 2 + [swipe_call("B", "C")])
    # Only the second swipe is kept: the lost one is not recorded locally.
    w.wait("swiped ids [B] stored", lambda: w.stored_project()["swipedIds"] == [bld("B")])


def http_500_slow_path_puts_the_card_back(w):
    w.started(pf=None, pf2=None)
    w.on("POST", SWIPES, Status(500, {"detail": "boom"}))
    w.key()
    w.wait("server message", lambda: w.see("Server error. Please try again shortly. (500)"))
    w.wait_card("Tower A")
    w.settle(1700)                              # no retry for a server error
    w.expect([swipe_call("A", "")])


def http_403_ends_the_session(w):
    w.started()
    w.on("POST", SWIPES, Status(403, {"detail": "forbidden"}))
    w.on("POST", "/auth/logout/", {})
    w.key()
    w.wait("login screen", lambda: w.page.url == f"{APP}/login")
    w.settle()
    w.expect([swipe_call("A", "BC"), ("POST", "/auth/logout/", {"refresh": "fake-refresh"})])
    assert w.page.evaluate("localStorage.getItem('archithon_access')") is None
    assert w.page.evaluate("sessionStorage.getItem('archithon_user')") is None


def completed_replies(w):
    w.on("GET", RESULT, {"liked_images": [card("A")], "predicted_images": []})
    w.on("POST", REPORT, {"final_report": REPORT_BODY, "axis_scores": {}})
    w.on("POST", REPORT_IMAGE, {"image_data": "aGk=", "mime_type": "image/png"})
    w.on("GET", PROJECT, {"project_id": PID, "name": "Quiet Concrete", "final_report": REPORT_BODY,
                          "report_stale": False, "liked_ids": [{"id": bld("A")}], "is_temp": True})


COMPLETION_CALLS = [
    ("GET", RESULT, None),
    ("POST", REPORT_IMAGE, None),
    ("POST", REPORT, {"client_liked_count": 1}),
    ("GET", PROJECT, None),
]


def reach_results_of_completed_session(w):
    w.started(pf=None, pf2=None)
    held = Hold()
    w.on("POST", SWIPES, held)
    completed_replies(w)
    w.key()
    w.wait_calls("POST", SWIPES, 1)
    w.settle(400)
    w.expect([swipe_call("A", "")])             # nothing about results before the save
    held.release(swipe_reply(None, n=1, done=True))
    w.wait_calls("GET", PROJECT, 1)
    w.wait("empty deck", lambda: w.see("No more cards · check results above"))
    w.settle()
    w.expect([swipe_call("A", "")] + COMPLETION_CALLS)
    assert w.page.url == f"{APP}/swipe", "today the results screen does not open by itself"
    w.wait("project renamed", lambda: w.stored_project()["projectName"] == "Quiet Concrete")


def completed_session(w):
    reach_results_of_completed_session(w)
    w.on("GET", PROJECT, {"project_id": PID, "name": "Quiet Concrete", "final_report": REPORT_BODY,
                          "report_stale": False, "liked_ids": [{"id": bld("A")}], "is_temp": True})
    w.click("Finish & View Report →")
    w.wait("results screen", lambda: w.page.url == f"{APP}/result/{SID}")
    w.wait("save button", lambda: w.page.get_by_role("button", name="Save and go to profile").count() > 0)
    w.wait_calls("GET", PROJECT, 2)
    w.settle()
    # The result fetched at completion is reused (4 s window); only the board is read again.
    w.expect([swipe_call("A", "")] + COMPLETION_CALLS + [("GET", PROJECT, None)])


def finish_while_last_swipe_is_saving(w):
    w.started()
    held = Hold()
    w.on("POST", SWIPES, held)
    w.key()
    w.wait_card("Tower B")
    w.wait_calls("POST", SWIPES, 1)
    # Nothing shows the Finish button yet, so the save in flight is checked on the
    # results URL: the report must wait for it.
    w.on("GET", RESULT, {"liked_images": [], "predicted_images": []})
    w.page.evaluate("""path => { history.pushState({}, '', path); dispatchEvent(new PopStateEvent('popstate')) }""",
                    f"/result/{SID}")
    w.wait_calls("GET", RESULT, 1)
    w.settle(500)
    w.expect([swipe_call("A", "BC"), ("GET", RESULT, None)])
    w.on("POST", REPORT, {"final_report": REPORT_BODY, "axis_scores": {}})
    w.on("POST", REPORT_IMAGE, {"image_data": "aGk=", "mime_type": "image/png"})
    held.release(swipe_reply("D", n=1))
    w.wait_calls("POST", REPORT_IMAGE, 1)
    w.expect([swipe_call("A", "BC"), ("GET", RESULT, None),
              ("POST", REPORT, {"client_liked_count": 1}), ("POST", REPORT_IMAGE, None)])


def finish_button_while_swipe_is_saving(w):
    """goToResults itself: the button is visible, the last swipe is still unsaved."""
    w.started()
    held = Hold()
    w.on("POST", SWIPES, swipe_reply("D", n=15), held)
    w.key()
    w.wait_card("Tower B")
    finish = w.page.get_by_role("button", name="Finish & View Report →")
    finish.wait_for()                           # swipe_count >= target + 5
    w.wait_decoded("C")
    w.key()
    w.wait_card("Tower C")
    w.wait_calls("POST", SWIPES, 2)
    w.on("GET", RESULT, {"liked_images": [], "predicted_images": []})
    finish.click()
    w.wait("results screen", lambda: w.page.url == f"{APP}/result/{SID}")
    w.settle(500)
    # The results screen already asks for the result; the report waits for the save.
    w.expect([swipe_call("A", "BC"), swipe_call("B", "CD"), ("GET", RESULT, None)])
    w.on("POST", REPORT, {"final_report": REPORT_BODY, "axis_scores": {}})
    w.on("POST", REPORT_IMAGE, {"image_data": "aGk=", "mime_type": "image/png"})
    held.release(swipe_reply("E", n=16))
    w.wait_calls("POST", REPORT_IMAGE, 1)
    w.settle()
    w.expect([swipe_call("A", "BC"), swipe_call("B", "CD"), ("GET", RESULT, None),
              ("POST", REPORT, {"client_liked_count": 2}), ("POST", REPORT_IMAGE, None)])


def second_swipe_while_saving_fast_path(w):
    w.started()
    held = Hold()
    w.on("POST", SWIPES, held, swipe_reply("E", n=2))
    w.key()
    w.wait_card("Tower B")
    w.wait_calls("POST", SWIPES, 1)
    w.wait_decoded("C")
    w.page.evaluate("""document.querySelector('div[aria-hidden="false"] > div').dataset.mark = '1'""")
    w.key()
    w.wait("card B put back, or a second POST", lambda: w.count("POST", SWIPES) > 1 or w.page.evaluate(
        """() => !document.querySelector('[data-mark]')"""))
    w.settle()
    w.expect([swipe_call("A", "BC")])
    w.wait_card("Tower B")
    held.release(swipe_reply("D", n=1))
    w.wait_decoded("D")
    w.settle()
    w.expect([swipe_call("A", "BC")])           # dropped, not queued
    w.key()
    w.wait_card("Tower C")
    w.wait_calls("POST", SWIPES, 2)
    w.expect([swipe_call("A", "BC"), swipe_call("B", "CD")])


def second_swipe_while_saving_slow_path(w):
    w.started(pf=None, pf2=None)
    held = Hold()
    w.on("POST", SWIPES, held)
    w.key()
    w.wait_calls("POST", SWIPES, 1)
    w.wait("loading overlay", w.loading)
    w.key()
    w.key("left")
    w.settle(900)                               # longer than the card's fly-out
    w.expect([swipe_call("A", "")])
    held.release(swipe_reply("D", n=1))
    w.wait_card("Tower D")
    w.settle()
    w.expect([swipe_call("A", "")])


def reload_restores_card_and_progress(w):
    w.started()
    w.on("POST", SWIPES, swipe_reply("D", n=1))
    w.key()
    w.wait_card("Tower B")
    w.wait_decoded("D")
    w.wait("progress 7%", lambda: w.see("7%"))
    w.on("GET", STATE, session("B", "C", "D", n=1))
    w.on("POST", SWIPES, swipe_reply("E", n=2))
    w.page.reload()
    w.wait_card("Tower B")
    w.wait("progress 7%", lambda: w.see("7%"))
    w.wait_decoded("C")
    w.key()
    w.wait_card("Tower C")
    w.wait_calls("POST", SWIPES, 2)
    w.expect([swipe_call("A", "BC"), ("GET", f"{STATE}?current={bld('B')}", None), swipe_call("B", "CD")])


def exit_with_no_likes_deletes_the_board(w):
    w.started()
    w.on("GET", PROJECT, {"project_id": PID, "is_temp": True, "liked_ids": [], "final_report": None})
    w.on("DELETE", PROJECT, {})
    w.click("Exit session")
    w.click("Cancel")
    w.settle()
    w.expect([])
    w.click("Exit session")
    w.click("Start new project")
    w.wait("taste start screen", lambda: w.page.url == f"{APP}/search" and w.page.locator("textarea").is_visible())
    w.wait("project dropped", lambda: w.stored_project() is None)
    w.settle()
    w.expect([("GET", PROJECT, None), ("DELETE", PROJECT, None)])


def exit_after_a_like_keeps_the_board(w):
    w.started()
    w.on("POST", SWIPES, swipe_reply("D", n=1))
    w.key()
    w.wait_card("Tower B")
    w.wait_decoded("D")
    # The home screen loads its own deck; that is not part of the swipe session.
    w.on("GET", "/discovery/", {"results": [], "has_more": False})
    w.click("Exit session")
    w.click("Go home")
    w.wait("home screen", lambda: w.page.url == f"{APP}/discovery")
    w.wait_calls("GET", "/discovery/", 1)
    w.settle()
    assert w.stored_project()["backendId"] == PID
    assert w.page.evaluate(f"localStorage.getItem('archithon_activeId_{USER}')") is None
    swipe_calls = [c for c in w.calls if not c[1].startswith("/discovery/")]
    assert swipe_calls == [swipe_call("A", "BC")], swipe_calls


def browser_back_with_no_likes_deletes_the_board(w):
    w.started()
    w.on("GET", PROJECT, {"project_id": PID, "is_temp": True, "liked_ids": [], "final_report": None})
    w.on("DELETE", PROJECT, {})
    w.page.go_back()
    w.wait("project dropped", lambda: w.stored_project() is None)
    w.page.go_forward()
    w.wait("empty swipe screen", lambda: w.see("Start a taste analysis to begin swiping"))
    w.expect([("GET", PROJECT, None), ("DELETE", PROJECT, None)])


def browser_back_after_a_like_keeps_the_card(w):
    w.started()
    w.on("POST", SWIPES, swipe_reply("D", n=1))
    w.key()
    w.wait_card("Tower B")
    w.wait_decoded("D")
    w.page.go_back()
    w.wait("taste start screen", lambda: w.page.url == f"{APP}/search")
    w.settle()
    w.page.go_forward()
    w.wait_card("Tower B")
    w.expect([swipe_call("A", "BC")])


def save_board_from_results(w):
    reach_results_of_completed_session(w)
    board = {"project_id": PID, "name": "Quiet Concrete", "final_report": REPORT_BODY,
             "report_stale": False, "liked_ids": [{"id": bld("A")}], "is_temp": True,
             "visibility": "public", "user": {"user_id": 1, "display_name": "Tester"}}
    w.on("GET", PROJECT, board)
    w.click("Finish & View Report →")
    w.page.get_by_role("button", name="Save and go to profile").click()
    w.wait("save sheet", lambda: w.see("Save Board"))
    assert w.page.locator("#save-board-name").input_value() == "Quiet Concrete"
    w.wait_calls("GET", PROJECT, 2)
    before = len(w.calls)
    w.on("PATCH", PROJECT, board)
    # The board page that opens next loads itself.
    w.on("GET", PROJECT, board, board, board)
    w.on("GET", f"/projects/{PID}/recommended_architects/", {"results": []},
         {"results": []})
    w.on("POST", "/images/batch/", [card("A")], [card("A")])
    w.on("GET", f"/projects/{PID}/recommendations/", {"predicted_like_images": []},
         {"predicted_like_images": []})
    w.click("Save")
    w.wait("board page", lambda: w.page.url == f"{APP}/board/{PID}")
    w.wait("saved flag", lambda: w.stored_project()["isTemp"] is False)
    w.settle()
    assert w.calls[before] == ("PATCH", PROJECT, {"is_temp": False, "name": "Quiet Concrete",
                                                  "visibility": "public"}), w.calls[before]
    assert w.count("PATCH", PROJECT) == 1 and w.count("POST", SWIPES) == 1


def unsaved_report_banner_delete(w):
    reach_results_of_completed_session(w)
    before = list(w.calls)
    w.click("Exit session")
    w.on("DELETE", PROJECT, {})
    w.click("Start new project")
    w.wait("banner", lambda: w.see("You have a completed report"))
    w.settle()
    w.expect(before)                            # leaving a finished board deletes nothing
    w.click("Delete")
    w.wait("toast", lambda: w.see("Report deleted"))
    w.expect(before + [("DELETE", PROJECT, None)])
    w.wait("project dropped", lambda: w.stored_project() is None)


def resume_from_board_page(w):
    board = {"project_id": PID, "name": "Old board", "final_report": None, "liked_ids": [],
             "latest_session_id": SID, "is_temp": False, "visibility": "public",
             "filters": {}, "user": {"user_id": 1, "display_name": "Tester"}}
    w.on("GET", PROJECT, board, board)
    w.on("GET", STATE, session("H", "I", n=3))
    w.on("GET", f"/projects/{PID}/recommended_architects/", {"results": []})
    w.on("GET", RESULT, {"liked_images": [], "predicted_images": []})
    w.page.goto(f"{APP}/board/{PID}")
    w.click("Continue exploring")
    w.wait_card("Tower H")
    assert w.see("20%") and w.page.url == f"{APP}/swipe"
    w.expect([("GET", PROJECT, None), ("GET", f"/projects/{PID}/recommended_architects/", None),
              ("GET", RESULT, None), ("GET", PROJECT, None), ("GET", STATE, None)])


SCENARIOS = [
    ("1 taste start, first card, swipe body", taste_start_and_swipe_body),
    ("2 fast path: tail from next_image", fast_path_fills_tail_from_next_image),
    ("3 slow path: wait, rebuild queue", slow_path_waits_and_rebuilds_queue),
    ("3b one card buffered: none skipped", one_card_buffer_keeps_the_new_card),
    ("3c gap in prefetch is closed", gap_in_prefetch_is_closed),
    ("4a null next_image, slow path -> state", null_next_image_slow_path_asks_state),
    ("4b null next_image, fast path -> no state", null_next_image_fast_path_does_not_ask_state),
    ("5a action card right -> results", action_card_right_opens_results),
    ("5b action card left -> keep exploring", action_card_left_keeps_exploring),
    ("5c action card left, empty queue", action_card_left_with_empty_queue_asks_state),
    ("5d action card left, only tail card", action_card_left_shows_the_tail_card),
    ("6a network: resend succeeds", network_error_one_resend_succeeds),
    ("6b network: slow path gives up", network_error_slow_path_retries_once_then_stops),
    ("6c network: slow path auto retry ok", network_error_slow_path_auto_retry_succeeds),
    ("6f network: swipe replaces retry", network_error_swipe_replaces_waiting_retry),
    ("6d network: fast path keeps new card", network_error_fast_path_keeps_new_card),
    ("6e HTTP 403 -> logged out", http_403_ends_the_session),
    ("6g HTTP 500 -> card back", http_500_slow_path_puts_the_card_back),
    ("7a completed session", completed_session),
    ("7b results URL while saving", finish_while_last_swipe_is_saving),
    ("7c Finish button while saving", finish_button_while_swipe_is_saving),
    ("8a second swipe while saving, fast", second_swipe_while_saving_fast_path),
    ("8b second swipe while saving, slow", second_swipe_while_saving_slow_path),
    ("9 reload restores card and progress", reload_restores_card_and_progress),
    ("10a exit with no likes", exit_with_no_likes_deletes_the_board),
    ("10b exit after a like", exit_after_a_like_keeps_the_board),
    ("10c browser back with no likes", browser_back_with_no_likes_deletes_the_board),
    ("10d browser back after a like", browser_back_after_a_like_keeps_the_card),
    ("10e save board", save_board_from_results),
    ("10f unsaved report banner: delete", unsaved_report_banner_delete),
    ("11 resume from board page", resume_from_board_page),
]


# -- build and serve ---------------------------------------------------------

VITE_JS = """
import { build, preview } from 'vite'
const [mode, envDir, outDir, port] = process.argv.slice(1)
if (mode === 'build') {
  await build({ envDir, logLevel: 'error', build: { outDir, emptyOutDir: true } })
} else {
  await preview({ envDir, logLevel: 'error', build: { outDir },
    preview: { host: '127.0.0.1', port: Number(port), strictPort: true, proxy: {} } })
}
"""


def vite_command(mode, tmp):
    return ["node", "--input-type=module", "-e", VITE_JS, "--", mode, str(tmp), str(tmp / "dist"), str(PORT)]


def port_free():
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", PORT)) != 0


def serve(tmp):
    # envDir is an empty folder and inherited VITE_* are dropped: no .env value is read.
    env = {k: v for k, v in os.environ.items() if not k.startswith("VITE_")}
    env["VITE_API_BASE_URL"] = API_BASE
    subprocess.run(vite_command("build", tmp), cwd=FRONTEND, env=env, check=True)
    if not port_free():
        sys.exit(f"port {PORT} is in use; set SWIPE_TEST_PORT")
    server = subprocess.Popen(vite_command("preview", tmp), cwd=FRONTEND, env=env)
    for _ in range(200):
        if server.poll() is not None:
            sys.exit("vite preview stopped")
        try:
            urllib.request.urlopen(APP, timeout=1).close()
            return server
        except OSError:
            time.sleep(0.05)
    server.terminate()
    sys.exit("vite preview did not answer")


def run_one(browser, name, scenario):
    t0 = time.monotonic()
    world = World(browser)
    error = None
    try:
        scenario(world)
    except Exception as e:  # noqa: BLE001 - one line per scenario, keep going
        error = e
        if os.environ.get("SWIPE_TEST_TRACE"):
            traceback.print_exc()
    if world.problems:
        error = AssertionError("; ".join(world.problems) + (f" | {error}" if error else ""))
    world.close()
    line = f"{'FAIL' if error else 'PASS'}  {name}  ({time.monotonic() - t0:.1f}s)"
    if error:
        line += "\n      " + str(error).replace("\n", "\n      ")
    print(line, flush=True)
    return bool(error)


def run_worker(todo):
    """One browser per thread: the sync Playwright API cannot be shared."""
    with sync_playwright() as p:
        browser = p.chromium.launch()
        failed = 0
        while todo:
            try:
                name, scenario = todo.popleft()
            except IndexError:
                break
            failed += run_one(browser, name, scenario)
        browser.close()
        return failed


def main():
    only = sys.argv[1:]  # optional scenario number prefixes, e.g. "6" "8a"
    started = time.monotonic()
    todo = deque((n, f) for n, f in SCENARIOS if not only or any(n.startswith(o) for o in only))
    if not todo:
        sys.exit(f"no scenario starts with {only}")
    tmp = Path(tempfile.mkdtemp(prefix="swipe-screen-test-"))
    server = None
    try:
        server = serve(tmp)
        with ThreadPoolExecutor(WORKERS) as pool:
            failed = sum(pool.map(run_worker, [todo] * WORKERS))
    finally:
        if server:
            server.terminate()
            server.wait(timeout=10)
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"{'FAILED ' + str(failed) if failed else 'OK'} in {time.monotonic() - started:.1f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())

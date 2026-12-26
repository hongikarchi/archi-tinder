"""
promote_prefetch.py -- precompute the promote-to-taste seeded pool.

`engine.create_taste_seeded_pool` dominates promote latency (5-24 s). When a
Discovery draft reaches the promote threshold, DiscoveryFeedbackView starts it
in a background thread and stores the result in the Django cache; the promote
view then reuses it on an EXACT key match and otherwise computes as before.

Key = sha1(user id, draft id, deduped liked ids in promote order, disliked ids
passed as exclude_ids, pool-shaping settings). The pool is a pure function of
those inputs except for its random exploration slice, so a cached pool is one
valid sample of what a cold compute would return.

Cache keys (all Django cache, so cross-worker with Redis):
  promote_prefetch:pool:<hash>      result (pool_ids, pool_scores)
  promote_prefetch:inflight:<hash>  marker while a thread computes that key;
                                    the value is its wall-clock start
  promote_prefetch:draft:<draft>    one prefetch thread per draft at a time
  promote_prefetch:latest:<draft>   newest requested (key, seeds, excludes); the
                                    draft's thread runs it when its current
                                    compute finishes (older ones are dropped)

A pool computed by the promote request itself is stored under the same pool
key, so a client retry does not pay again.

Threads are daemons, so a worker restart can leave markers behind. A waiter
therefore counts discovery_promote_prefetch_wait_seconds from the marker's
start (not from its own request), and markers expire after _INFLIGHT_TTL.

Concurrent computations are capped per process by a non-blocking semaphore
(discovery_promote_prefetch_max_concurrent); when full, prefetch is skipped.
"""
import hashlib
import json
import logging
import threading
import time

from django.conf import settings
from django.core.cache import cache
from django.db import connections

from .. import engine

logger = logging.getLogger('apps.recommendation')

_POOL = 'promote_prefetch:pool:'
_INFLIGHT = 'promote_prefetch:inflight:'
_DRAFT = 'promote_prefetch:draft:'
_LATEST = 'promote_prefetch:latest:'
_INFLIGHT_TTL = 30
_POLL_SECONDS = 0.25

_SETTING_KEYS = (
    'bounded_pool_target', 'taste_pool_overfetch',
    'taste_pool_mmr_penalty', 'taste_pool_random_fraction',
)


def _rc():
    return settings.RECOMMENDATION


_slots = threading.BoundedSemaphore(
    max(1, int(_rc().get('discovery_promote_prefetch_max_concurrent', 2))),
)


def enabled():
    return bool(_rc().get('discovery_promote_prefetch_enabled', True))


def make_key(user_id, draft_id, seed_ids, exclude_ids):
    """Stable hash of everything the pool depends on."""
    rc = _rc()
    raw = json.dumps(
        [str(user_id), str(draft_id), list(seed_ids), list(exclude_ids),
         [rc.get(k) for k in _SETTING_KEYS]],
        default=str,
    )
    return hashlib.sha1(raw.encode()).hexdigest()[:24]


def build_pref_vector(seed_ids, embeddings):
    """Same fold as the promote view (seeds without an embedding are skipped)."""
    pref_vector = []
    for bid in seed_ids:
        emb = embeddings.get(bid)
        if emb is None:
            continue
        emb_list = emb.tolist() if hasattr(emb, 'tolist') else list(emb)
        pref_vector = engine.update_preference_vector(pref_vector, emb_list, 'like')
    return pref_vector


def _store(key, pool_ids, pool_scores):
    """Cache a non-empty pool. Never raises."""
    try:
        if pool_ids:
            cache.set(_POOL + key, (list(pool_ids), dict(pool_scores)),
                      int(_rc().get('discovery_promote_prefetch_ttl_seconds', 600)))
    except Exception as exc:
        logger.warning('promote-prefetch: cache write failed key=%s (%s)', key, exc)


def _compute_one(key, seed_ids, exclude_ids):
    """Compute one pool and cache it. Never raises."""
    try:
        t0 = time.perf_counter()
        pref_vector = build_pref_vector(seed_ids, engine.get_pool_embeddings(list(seed_ids)))
        if not pref_vector:
            return
        pool_ids, pool_scores = engine.create_taste_seeded_pool(
            pref_vector, seed_ids, exclude_ids=exclude_ids,
        )
        _store(key, pool_ids, pool_scores)
        logger.info('promote-prefetch: done key=%s pool=%d ms=%.0f',
                    key, len(pool_ids), (time.perf_counter() - t0) * 1000)
    except Exception as exc:
        logger.warning('promote-prefetch: failed key=%s (%s)', key, exc)
    finally:
        try:
            cache.delete(_INFLIGHT + key)
        except Exception:
            pass


def _next_request(draft_id, done):
    """Newest requested (key, seeds, excludes) still worth computing, else None."""
    latest = cache.get(_LATEST + str(draft_id))
    if not latest or latest[0] in done or cache.get(_POOL + latest[0]) is not None:
        return None
    return latest


def _compute_and_store(key, draft_id, seed_ids, exclude_ids, slot=None):
    """Thread body: compute, then rerun for the newest request made meanwhile.

    Only the latest request is kept, so the chain ends as soon as no new like
    arrived during the last run. `slot` is the semaphore held by this thread.
    """
    draft_key = _DRAFT + str(draft_id)
    owns_draft = True
    done = set()
    try:
        while True:
            _compute_one(key, seed_ids, exclude_ids)
            done.add(key)
            latest = _next_request(draft_id, done)
            if latest is None:
                cache.delete(draft_key)
                owns_draft = False
                # A request may have been queued just before the release.
                latest = _next_request(draft_id, done)
                if latest is None or not cache.add(draft_key, latest[0], _INFLIGHT_TTL):
                    break
                owns_draft = True
            key, seed_ids, exclude_ids = latest
            cache.set(draft_key, key, _INFLIGHT_TTL)
            cache.set(_INFLIGHT + key, time.time(), _INFLIGHT_TTL)
    except Exception as exc:
        logger.warning('promote-prefetch: rerun failed (%s)', exc)
    finally:
        try:
            if owns_draft:
                cache.delete(draft_key)
        except Exception:
            pass
        if slot is not None:
            slot.release()
        connections.close_all()


def start_prefetch(user_id, draft_id, seed_ids, exclude_ids):
    """Fire-and-forget. Never raises; the caller never waits for the thread."""
    try:
        if not enabled():
            return False
        key = make_key(user_id, draft_id, seed_ids, exclude_ids)
        # Recorded first, so a running thread for this draft picks it up.
        cache.set(_LATEST + str(draft_id), (key, list(seed_ids), list(exclude_ids)),
                  _INFLIGHT_TTL)
        if cache.get(_POOL + key) is not None:
            return False
        # One thread per draft at a time (cache.add is atomic).
        if not cache.add(_DRAFT + str(draft_id), key, _INFLIGHT_TTL):
            logger.info('promote-prefetch: queued (draft busy) key=%s', key)
            return False
        slot = _slots
        if not slot.acquire(blocking=False):
            cache.delete(_DRAFT + str(draft_id))
            logger.info('promote-prefetch: skip (at capacity) key=%s', key)
            return False
        try:
            cache.set(_INFLIGHT + key, time.time(), _INFLIGHT_TTL)
            threading.Thread(
                target=_compute_and_store,
                args=(key, draft_id, list(seed_ids), list(exclude_ids), slot),
                name='promote-prefetch', daemon=True,
            ).start()
        except Exception:
            slot.release()
            cache.delete(_INFLIGHT + key)
            cache.delete(_DRAFT + str(draft_id))
            raise
        logger.info('promote-prefetch: started key=%s seeds=%d', key, len(seed_ids))
        return True
    except Exception as exc:
        logger.warning('promote-prefetch: start failed (%s)', exc)
        return False


def _remaining_wait(started):
    """Seconds still worth waiting for a compute that started at `started`."""
    wait = float(_rc().get('discovery_promote_prefetch_wait_seconds', 5))
    try:
        # Capped at `wait` in case the writer's clock is ahead of ours.
        return min(wait, float(started) + wait - time.time())
    except (TypeError, ValueError):
        return 0.0


def get_pool(user_id, draft_id, seed_ids, pref_vector, exclude_ids):
    """Return (pool_ids, pool_scores) for promote; hit, in-flight join or cold compute.

    Raises whatever engine.create_taste_seeded_pool raises on a cold compute
    (the caller already handles that by falling back).
    """
    key = make_key(user_id, draft_id, seed_ids, exclude_ids)
    t0 = time.perf_counter()
    try:
        cached = cache.get(_POOL + key)
        joined = False
        started = cache.get(_INFLIGHT + key) if cached is None else None
        remaining = _remaining_wait(started) if started is not None else 0.0
        if remaining > 0:
            deadline = t0 + remaining
            while (left := deadline - time.perf_counter()) > 0:
                time.sleep(min(_POLL_SECONDS, left))
                cached = cache.get(_POOL + key)
                if cached is not None or cache.get(_INFLIGHT + key) is None:
                    break
            joined = True
    except Exception as exc:
        logger.warning('promote-prefetch: cache read failed (%s)', exc)
        cached, joined = None, False
    if cached is not None:
        pool_ids, pool_scores = cached
        logger.info('promote-prefetch: %s key=%s wait_ms=%.0f',
                    'join-hit' if joined else 'hit', key, (time.perf_counter() - t0) * 1000)
        return list(pool_ids), dict(pool_scores)
    logger.info('promote-prefetch: %s key=%s', 'join-miss' if joined else 'miss', key)
    pool_ids, pool_scores = engine.create_taste_seeded_pool(
        pref_vector, seed_ids, exclude_ids=exclude_ids,
    )
    _store(key, pool_ids, pool_scores)
    return pool_ids, pool_scores

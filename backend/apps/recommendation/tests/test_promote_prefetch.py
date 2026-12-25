"""Promote prefetch: cache hit is identical to a cold compute; any mismatch recomputes."""
import threading
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from apps.recommendation.discovery_feed import create_discovery_draft
from apps.recommendation.models import AnalysisSession, SwipeEvent
from apps.recommendation.services import promote_prefetch as pp

_EMB = np.array([0.1] * 384, dtype=np.float64)
SEEDS = [f'bld_{i:06d}' for i in range(10)]
POOL = (['bld_000100', 'bld_000101'], {'bld_000100': 0.9})


@pytest.fixture(autouse=True)
def _enable(monkeypatch):
    monkeypatch.setitem(settings.RECOMMENDATION, 'discovery_promote_prefetch_enabled', True)
    monkeypatch.setattr(pp, '_slots', threading.BoundedSemaphore(2))
    cache.clear()
    yield
    cache.clear()


class _FakeThread:
    """Records the thread instead of running it (so feedback cannot block on it)."""
    started = []

    def __init__(self, target=None, args=(), **kw):
        self.target, self.args = target, args

    def start(self):
        _FakeThread.started.append(self)

    def run_now(self):
        self.target(*self.args)


def _pool_patches(pool=POOL):
    return (
        patch('apps.recommendation.services.promote_prefetch.engine.get_pool_embeddings',
              return_value={b: _EMB for b in SEEDS}),
        patch('apps.recommendation.services.promote_prefetch.engine.create_taste_seeded_pool',
              return_value=pool),
        patch('apps.recommendation.services.promote_prefetch.connections'),
    )


def test_hit_returns_identical_pool_to_cold_compute():
    p_emb, p_pool, p_conn = _pool_patches()
    with p_emb, p_pool as pool_fn, p_conn as conns:
        pp._compute_and_store(pp.make_key(1, 'd', SEEDS, ['x']), 'd', SEEDS, ['x'])
        assert pool_fn.call_count == 1
        conns.close_all.assert_called_once()
        hit = pp.get_pool(1, 'd', SEEDS, [0.1], ['x'])
        assert pool_fn.call_count == 1              # served from cache
    assert hit == (POOL[0], POOL[1])
    # cold compute for the same inputs gives the same value
    with patch('apps.recommendation.services.promote_prefetch.engine.create_taste_seeded_pool',
               return_value=POOL):
        cache.clear()
        assert pp.get_pool(1, 'd', SEEDS, [0.1], ['x']) == hit


def test_key_mismatch_recomputes():
    p_emb, p_pool, p_conn = _pool_patches()
    with p_emb, p_pool as pool_fn, p_conn:
        pp._compute_and_store(pp.make_key(1, 'd', SEEDS, ['x']), 'd', SEEDS, ['x'])
        pp.get_pool(1, 'd', SEEDS, [0.1], ['x', 'y'])          # extra dislike
        pp.get_pool(1, 'd', SEEDS + ['bld_000050'], [0.1], ['x'])   # extra like
        assert pool_fn.call_count == 3


def test_other_user_cache_not_used():
    p_emb, p_pool, p_conn = _pool_patches()
    with p_emb, p_pool as pool_fn, p_conn:
        pp._compute_and_store(pp.make_key(1, 'd', SEEDS, []), 'd', SEEDS, [])
        pp.get_pool(2, 'd', SEEDS, [0.1], [])
        assert pool_fn.call_count == 2


def test_prefetch_failure_is_logged_not_raised_and_clears_locks():
    p_emb, p_pool, p_conn = _pool_patches()
    with p_emb, p_pool as pool_fn, p_conn as conns:
        pool_fn.side_effect = RuntimeError('boom')
        key = pp.make_key(1, 'd', SEEDS, [])
        cache.set(pp._INFLIGHT + key, 1, 60)
        pp._compute_and_store(key, 'd', SEEDS, [])
        assert cache.get(pp._POOL + key) is None
        assert cache.get(pp._INFLIGHT + key) is None
        conns.close_all.assert_called_once()


def test_join_inflight_uses_result_without_second_compute():
    key = pp.make_key(1, 'd', SEEDS, [])
    cache.set(pp._INFLIGHT + key, time.time(), 60)
    calls = {'n': 0}

    def fake_sleep(_):
        calls['n'] += 1
        cache.set(pp._POOL + key, (list(POOL[0]), dict(POOL[1])), 60)
        cache.delete(pp._INFLIGHT + key)

    with patch('apps.recommendation.services.promote_prefetch.time.sleep', fake_sleep), \
         patch('apps.recommendation.services.promote_prefetch.engine.create_taste_seeded_pool') as pool_fn:
        assert pp.get_pool(1, 'd', SEEDS, [0.1], []) == POOL
        pool_fn.assert_not_called()


def test_join_inflight_that_failed_falls_back_to_compute():
    key = pp.make_key(1, 'd', SEEDS, [])
    cache.set(pp._INFLIGHT + key, time.time(), 60)
    with patch('apps.recommendation.services.promote_prefetch.time.sleep',
               lambda _: cache.delete(pp._INFLIGHT + key)), \
         patch('apps.recommendation.services.promote_prefetch.engine.create_taste_seeded_pool',
               return_value=POOL) as pool_fn:
        assert pp.get_pool(1, 'd', SEEDS, [0.1], []) == POOL
        assert pool_fn.call_count == 1


def test_one_prefetch_per_draft_and_skip_when_cached():
    _FakeThread.started = []
    with patch('apps.recommendation.services.promote_prefetch.threading.Thread', _FakeThread):
        assert pp.start_prefetch(1, 'd', SEEDS, []) is True
        assert pp.start_prefetch(1, 'd', SEEDS + ['bld_000050'], []) is False   # queued
        assert len(_FakeThread.started) == 1
        cache.clear()
        cache.set(pp._POOL + pp.make_key(1, 'd', SEEDS, []), POOL, 60)
        assert pp.start_prefetch(1, 'd', SEEDS, []) is False                    # already cached


def test_capacity_full_skips_and_frees_after_run():
    _FakeThread.started = []
    p_emb, p_pool, p_conn = _pool_patches()
    with patch('apps.recommendation.services.promote_prefetch.threading.Thread', _FakeThread), \
         p_emb, p_pool, p_conn:
        assert pp.start_prefetch(1, 'a', SEEDS, []) is True
        assert pp.start_prefetch(1, 'b', SEEDS, []) is True
        assert pp.start_prefetch(1, 'c', SEEDS, []) is False        # both slots taken
        assert cache.get(pp._DRAFT + 'c') is None
        _FakeThread.started[0].run_now()
        assert pp.start_prefetch(1, 'c', SEEDS, []) is True


def test_only_latest_request_reruns_after_current_run():
    _FakeThread.started = []
    p_emb, p_pool, p_conn = _pool_patches()
    with patch('apps.recommendation.services.promote_prefetch.threading.Thread', _FakeThread), \
         p_emb, p_pool as pool_fn, p_conn as conns:
        assert pp.start_prefetch(1, 'd', SEEDS, []) is True
        assert pp.start_prefetch(1, 'd', SEEDS + ['bld_000050'], []) is False
        assert pp.start_prefetch(1, 'd', SEEDS + ['bld_000051'], []) is False
        _FakeThread.started[0].run_now()
        assert pool_fn.call_count == 2                              # first + latest only
        conns.close_all.assert_called_once()
    latest = pp.make_key(1, 'd', SEEDS + ['bld_000051'], [])
    assert cache.get(pp._POOL + latest) is not None
    assert cache.get(pp._DRAFT + 'd') is None
    assert pp._slots.acquire(blocking=False) and pp._slots.acquire(blocking=False)


def test_promote_is_throttled_per_user():
    from apps.recommendation.throttles import PromoteToTasteThrottle
    from apps.recommendation.views.discovery import DiscoveryPromoteView
    assert DiscoveryPromoteView.throttle_classes == [PromoteToTasteThrottle]
    assert PromoteToTasteThrottle.rate == '20/min'
    assert settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']['promote_to_taste'] == '20/min'


def _cursor():
    c = MagicMock()
    c.__enter__ = lambda s: s
    c.__exit__ = MagicMock(return_value=False)
    c.fetchone.return_value = (1,)
    return c


@pytest.mark.django_db
def test_feedback_starts_background_prefetch_without_calling_pool(auth_client, user_profile):
    draft = create_discovery_draft(user_profile)
    draft.liked_ids = [{'id': b, 'intensity': 1.0} for b in SEEDS[:9]]
    draft.save(update_fields=['liked_ids'])
    _FakeThread.started = []
    with patch('apps.recommendation.views.discovery._dj_connections') as conns, \
         patch('apps.recommendation.services.promote_prefetch.threading.Thread', _FakeThread), \
         patch('apps.recommendation.engine.create_taste_seeded_pool') as pool_fn:
        conns.__getitem__.return_value.cursor.return_value = _cursor()
        resp = auth_client.post(
            '/api/v1/discovery/feedback/',
            {'canonical_bld_id': SEEDS[9], 'action': 'like', 'draft_id': str(draft.project_id)},
            format='json',
        )
    assert resp.status_code == 200
    assert resp.json()['draft_like_count'] == 10
    assert len(_FakeThread.started) == 1
    pool_fn.assert_not_called()          # feedback never computes the pool inline


@pytest.mark.django_db
def test_feedback_below_threshold_starts_nothing(auth_client, user_profile):
    draft = create_discovery_draft(user_profile)
    _FakeThread.started = []
    with patch('apps.recommendation.views.discovery._dj_connections') as conns, \
         patch('apps.recommendation.services.promote_prefetch.threading.Thread', _FakeThread):
        conns.__getitem__.return_value.cursor.return_value = _cursor()
        resp = auth_client.post(
            '/api/v1/discovery/feedback/',
            {'canonical_bld_id': SEEDS[0], 'action': 'like', 'draft_id': str(draft.project_id)},
            format='json',
        )
    assert resp.status_code == 200
    assert _FakeThread.started == []


@pytest.mark.django_db
def test_feedback_survives_prefetch_start_failure(auth_client, user_profile):
    draft = create_discovery_draft(user_profile)
    draft.liked_ids = [{'id': b, 'intensity': 1.0} for b in SEEDS[:9]]
    draft.save(update_fields=['liked_ids'])
    with patch('apps.recommendation.views.discovery._dj_connections') as conns, \
         patch('apps.recommendation.services.promote_prefetch.threading.Thread',
               side_effect=RuntimeError('no threads')):
        conns.__getitem__.return_value.cursor.return_value = _cursor()
        resp = auth_client.post(
            '/api/v1/discovery/feedback/',
            {'canonical_bld_id': SEEDS[9], 'action': 'like', 'draft_id': str(draft.project_id)},
            format='json',
        )
    assert resp.status_code == 200


@pytest.mark.django_db
def test_promote_cold_cache_and_warm_cache(auth_client, user_profile):
    draft = create_discovery_draft(user_profile)
    draft.liked_ids = [{'id': b, 'intensity': 1.0} for b in SEEDS]
    draft.save(update_fields=['liked_ids'])
    emb_map = {b: _EMB for b in SEEDS}
    cards = [{'canonical_bld_id': 'bld_000100'}]

    def run():
        return auth_client.post(
            '/api/v1/discovery/promote-to-taste/',
            {'draft_id': str(draft.project_id)}, format='json',
        )

    with patch('apps.recommendation.engine.get_pool_embeddings', return_value=emb_map), \
         patch('apps.recommendation.engine.create_taste_seeded_pool',
               return_value=POOL) as pool_fn, \
         patch('apps.recommendation.engine.get_buildings_by_ids', return_value=cards):
        # warm the cache with the key promote will compute
        pref = pp.build_pref_vector(SEEDS, emb_map)
        assert pref
        cache.set(pp._POOL + pp.make_key(user_profile.id, draft.project_id, SEEDS, []),
                  (list(POOL[0]), dict(POOL[1])), 60)
        assert run().status_code == 201
        assert pool_fn.call_count == 0                  # served from prefetch

    cache.clear()
    draft.refresh_from_db()
    # fresh draft for the cold run (the first promote reused the draft's session)
    draft2 = create_discovery_draft(user_profile)
    draft2.liked_ids = [{'id': b, 'intensity': 1.0} for b in SEEDS]
    draft2.save(update_fields=['liked_ids'])
    with patch('apps.recommendation.engine.get_pool_embeddings', return_value=emb_map), \
         patch('apps.recommendation.engine.create_taste_seeded_pool',
               return_value=POOL) as pool_fn, \
         patch('apps.recommendation.engine.get_buildings_by_ids', return_value=cards):
        resp = auth_client.post(
            '/api/v1/discovery/promote-to-taste/',
            {'draft_id': str(draft2.project_id)}, format='json',
        )
        assert resp.status_code == 201
        assert pool_fn.call_count == 1                  # cold cache -> computed


# -- cold results are cached --------------------------------------------------

def test_cold_miss_is_cached_and_not_recomputed():
    p_emb, p_pool, p_conn = _pool_patches()
    with p_emb, p_pool as pool_fn, p_conn:
        first = pp.get_pool(1, 'd', SEEDS, [0.1], [])
        assert pp.get_pool(1, 'd', SEEDS, [0.1], []) == first == POOL
        assert pool_fn.call_count == 1


def test_empty_cold_result_is_not_cached():
    with patch('apps.recommendation.services.promote_prefetch.engine.create_taste_seeded_pool',
               return_value=([], {})):
        assert pp.get_pool(1, 'd', SEEDS, [0.1], []) == ([], {})
    assert cache.get(pp._POOL + pp.make_key(1, 'd', SEEDS, [])) is None


def test_cache_write_failure_does_not_break_get_pool():
    with patch.object(pp.cache, 'set', side_effect=RuntimeError('redis down')), \
         patch('apps.recommendation.services.promote_prefetch.engine.create_taste_seeded_pool',
               return_value=POOL):
        assert pp.get_pool(1, 'd', SEEDS, [0.1], []) == POOL


# -- the wait is counted from the marker's start ------------------------------

@pytest.fixture
def clock(monkeypatch):
    """Fake `time` for promote_prefetch only; sleeping advances it."""
    state = SimpleNamespace(now=1_000_000.0, sleeps=[])

    def sleep(seconds):
        state.sleeps.append(seconds)
        state.now += seconds

    monkeypatch.setattr(pp, 'time', SimpleNamespace(
        time=lambda: state.now, perf_counter=lambda: state.now, sleep=sleep))
    monkeypatch.setitem(settings.RECOMMENDATION, 'discovery_promote_prefetch_wait_seconds', 5)
    return state


def _get_pool_with_marker(marker):
    cache.set(pp._INFLIGHT + pp.make_key(1, 'd', SEEDS, []), marker, 60)
    with patch('apps.recommendation.services.promote_prefetch.engine.create_taste_seeded_pool',
               return_value=POOL) as pool_fn:
        assert pp.get_pool(1, 'd', SEEDS, [0.1], []) == POOL
        assert pool_fn.call_count == 1


@pytest.mark.parametrize('age', [6, 3600])
def test_stale_marker_is_not_waited_for(clock, age):
    _get_pool_with_marker(clock.now - age)
    assert clock.sleeps == []


def test_legacy_marker_is_not_waited_for(clock):
    _get_pool_with_marker(1)
    assert clock.sleeps == []


@pytest.mark.parametrize('age, allowance', [(3, 2), (0, 5), (-100, 5)])
def test_young_marker_is_waited_for_its_remaining_allowance(clock, age, allowance):
    _get_pool_with_marker(clock.now - age)              # negative age: writer's clock ahead
    assert sum(clock.sleeps) == pytest.approx(allowance)
    assert len(clock.sleeps) == allowance / pp._POLL_SECONDS


def test_join_timeout_then_compute_is_cached(clock):
    _get_pool_with_marker(clock.now)
    assert cache.get(pp._POOL + pp.make_key(1, 'd', SEEDS, [])) == POOL


def test_markers_carry_a_timestamp_and_short_ttl():
    _FakeThread.started = []
    p_emb, p_pool, p_conn = _pool_patches()
    latest_key = pp.make_key(1, 'd', SEEDS + ['bld_000050'], [])
    with patch('apps.recommendation.services.promote_prefetch.threading.Thread', _FakeThread), \
         patch.object(pp.cache, 'set', wraps=cache.set) as cache_set, \
         p_emb, p_pool, p_conn:
        before = time.time()
        pp.start_prefetch(1, 'd', SEEDS, [])                    # first marker
        pp.start_prefetch(1, 'd', SEEDS + ['bld_000050'], [])   # queued
        _FakeThread.started[0].run_now()                        # rerun marker
    markers = {c.args[0]: c.args[1:] for c in cache_set.call_args_list
               if c.args[0].startswith(pp._INFLIGHT)}
    assert pp._INFLIGHT + latest_key in markers and len(markers) == 2
    for value, ttl in markers.values():
        assert before <= value <= time.time()
        assert ttl == 30


# -- a retried promote reuses the session -------------------------------------

def _draft_with_likes(user_profile, likes=SEEDS):
    draft = create_discovery_draft(user_profile)
    draft.liked_ids = [{'id': b, 'intensity': 1.0} for b in likes]
    draft.save(update_fields=['liked_ids'])
    return draft


@pytest.fixture
def engine_mocks():
    ids = SEEDS + ['bld_000050', 'bld_000100', 'bld_000101']

    def card(bid):
        return {'canonical_bld_id': bid}

    with patch('apps.recommendation.engine.get_pool_embeddings',
               return_value={b: _EMB for b in ids}), \
         patch('apps.recommendation.engine.create_taste_seeded_pool',
               return_value=POOL) as pool_fn, \
         patch('apps.recommendation.engine.get_buildings_by_ids',
               side_effect=lambda bids: [card(b) for b in bids]) as cards_fn, \
         patch('apps.recommendation.engine.get_building_card', side_effect=card):
        yield SimpleNamespace(pool=pool_fn, cards=cards_fn)


def _promote(auth_client, draft):
    resp = auth_client.post(
        '/api/v1/discovery/promote-to-taste/',
        {'draft_id': str(draft.project_id)}, format='json',
    )
    assert resp.status_code == 201
    return resp.json()


def _age_sessions(seconds):
    AnalysisSession.objects.update(created_at=timezone.now() - timedelta(seconds=seconds))


@pytest.mark.django_db
@pytest.mark.parametrize('clear_cache', [False, True])
def test_promote_retry_returns_the_same_session(auth_client, user_profile, engine_mocks, clear_cache):
    draft = _draft_with_likes(user_profile)
    first = _promote(auth_client, draft)
    if clear_cache:
        cache.clear()
    retry = _promote(auth_client, draft)
    assert AnalysisSession.objects.count() == 1
    assert engine_mocks.pool.call_count == 1
    for field in ('session_id', 'project_id', 'session_status', 'next_image', 'progress',
                  'filter_relaxed'):
        assert retry[field] == first[field], field
    assert set(first) <= set(retry)


@pytest.mark.django_db
def test_promote_second_check_catches_a_session_created_while_computing(
        auth_client, user_profile, engine_mocks):
    draft = _draft_with_likes(user_profile)
    first = _promote(auth_client, draft)
    _age_sessions(120)                      # invisible to the early check

    def appear(bids):                       # runs after it, before the insert
        _age_sessions(0)
        return [{'canonical_bld_id': b} for b in bids]

    engine_mocks.cards.side_effect = appear
    assert _promote(auth_client, draft)['session_id'] == first['session_id']
    assert AnalysisSession.objects.count() == 1
    assert engine_mocks.cards.call_count == 2       # the second request did compute


@pytest.mark.django_db
@pytest.mark.parametrize('change', ['likes', 'dislike_in_pool', 'swiped', 'swipe_event', 'completed', 'old'])
def test_promote_creates_a_new_session_when_not_a_retry(
        auth_client, user_profile, engine_mocks, change):
    draft = _draft_with_likes(user_profile)
    first = _promote(auth_client, draft)
    session = AnalysisSession.objects.get(session_id=first['session_id'])
    if change == 'likes':
        draft.liked_ids = draft.liked_ids + [{'id': 'bld_000050', 'intensity': 1.0}]
        draft.save(update_fields=['liked_ids'])
    elif change == 'dislike_in_pool':
        draft.disliked_ids = [next(b for b in session.pool_ids if b not in SEEDS)]
        draft.save(update_fields=['disliked_ids'])
    elif change == 'swiped':
        session.current_round += 1
        session.save(update_fields=['current_round'])
    elif change == 'swipe_event':
        SwipeEvent.objects.create(session=session, canonical_bld_id='bld_000100',
                                  action='like', idempotency_key='k1')
    elif change == 'completed':
        session.status = session.phase = 'completed'
        session.save(update_fields=['status', 'phase'])
    else:
        _age_sessions(61)
    assert _promote(auth_client, draft)['session_id'] != first['session_id']
    assert AnalysisSession.objects.count() == 2

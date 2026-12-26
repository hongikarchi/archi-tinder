"""swipe_service.py — orchestration extracted from views/swipe.py.

Pure move: buffer helpers and view-body orchestration relocated verbatim
from SwipeView.  Zero behaviour changes.

Mock-patch discipline (CRITICAL):
- engine, event_log imported AS MODULES so that test patches via
  ``apps.recommendation.views.engine.<fn>`` resolve at call time through
  the shared module object.
- NEVER ``from ..engine import some_fn`` — that copies the name and
  breaks the patch path.
- threading.Thread is NOT imported here; it stays in views/swipe.py so
  ``apps.recommendation.views.swipe.threading.Thread`` remains patchable.
- _emit_telemetry_thread is NOT moved here; it stays in views/swipe.py
  so ``apps.recommendation.views.swipe._emit_telemetry_thread`` remains
  patchable.
"""
import contextlib
import copy
import hashlib
import logging

import numpy as np
from django.conf import settings
from django.db import IntegrityError, connections, transaction
from rest_framework import status
from rest_framework.response import Response

from .. import engine  # noqa: import MODULE — patch via apps.recommendation.views.engine.*
from .. import event_log  # noqa: import MODULE
from ..models import Project, AnalysisSession, SwipeEvent
from ..caches import (
    evict_swipe_caches_after_commit,
)
from ..views._shared import _progress, _liked_id_only
from .hydration import hydrate_like_vectors, cache_embedding
from ..taste_start import session_pool, session_selector, swipe_rules

logger = logging.getLogger('apps.recommendation')
RC = settings.RECOMMENDATION

# ── Action-card sentinel (TASTE-FLOW action card) ─────────────────────────────
_ACTION_CARD_ID = '__action_card__'


def _build_action_card():
    """Return the synthetic action-card next_image payload.

    The frontend normalises next_image via api/images.js.  It already
    recognises card_type='action' / canonical_bld_id='__action_card__'.
    This sentinel is never a real building and must never reach the
    buildings DB, like_vectors, or exposed_ids.
    """
    return {
        'canonical_bld_id': _ACTION_CARD_ID,
        'card_type': 'action',
        'action_card_message': '취향이 충분히 모였어요!',
        'action_card_subtitle': (
            '오른쪽으로 스와이프하면 취향 리포트를 볼 수 있어요 '
            '· 왼쪽으로 넘기면 계속 탐색해요'
        ),
    }


def _merge_buffer_into_exposed(exposed_ids, client_buffer_ids):
    """
    Merge client_buffer_ids into exposed_ids, preserving order and deduplicating.
    Returns a new list (does not mutate input).
    """
    if not client_buffer_ids:
        return list(exposed_ids)
    exposed_set = set(exposed_ids)
    merged = list(exposed_ids)
    for bid in client_buffer_ids:
        if bid and bid != '__action_card__' and bid not in exposed_set:
            merged.append(bid)
            exposed_set.add(bid)
    return merged


def _building_id_is_trusted(session, canonical_bld_id):
    """True when canonical_bld_id is provably a publishable building without a DB check.

    pool_ids are produced by is_publishable-gated queries, so a pool member needs
    no per-swipe existence SELECT. Two client-controlled leaks make the naive
    "pool_ids or exposed_ids" rule unsafe, so they are excluded:
      - original_seed_ids: client `seed_ids` are injected into pool_ids unvalidated
        (session create only checks type/length).
      - exposed_ids: client_buffer_ids are merged into it unvalidated.
    Every server-selected exposed id is a pool member anyway, so exposed_ids adds
    nothing legitimate. Trade-off: a building flipped non-publishable after pool
    creation is still accepted for that session.
    """
    if canonical_bld_id in (session.original_seed_ids or []):
        return False
    return canonical_bld_id in (session.pool_ids or [])


def _recent_actions(session, window):
    return list(
        reversed(
            list(
                session.swipes.order_by('-created_at')
                .values_list('action', flat=True)[:window]
            )
        )
    )


_V2_FORCED_REFRESH_ATTEMPTS = 3

# Every AnalysisSession attribute the normal-swipe path may assign (in
# handle_swipe_normal and its step functions, or via session_pool.ensure_v2 /
# refresh_if_low). The save
# writes only the members whose value actually changed (snapshot compare), so a
# swipe that did not refresh the pool no longer rewrites pool_ids/pool_scores.
# test_swipe_save_fields.py asserts by source scan that no assigned attribute is
# missing from this tuple (a missed field would be silent data loss).
_SWIPE_TRACKED_FIELDS = (
    'preference_vector', 'current_round', 'exposed_ids', 'phase', 'like_vectors',
    'convergence_history', 'previous_pref_vector', 'action_card_shown',
    'pool_ids', 'pool_scores', 'current_pool_tier',
    'original_filters', 'initial_batch',
)


def _snapshot_session_fields(session):
    return {f: copy.deepcopy(getattr(session, f)) for f in _SWIPE_TRACKED_FIELDS}


def _field_changed(before, after):
    try:
        return bool(before != after)
    except (ValueError, TypeError):   # e.g. ndarray truthiness: assume changed (safe)
        return True


def _changed_session_fields(session, snapshot, force=()):
    """update_fields for the swipe save: tracked fields that differ from the
    snapshot taken under the row lock, plus any `force`d names."""
    return [
        f for f in _SWIPE_TRACKED_FIELDS
        if f in force or _field_changed(snapshot[f], getattr(session, f))
    ]


def _v2_select_card(session, hydrated_lv, project, recent_actions):
    """taste_v2 card pick (replaces the phase-based legacy selection).

    Builds the SelectorCtx from the already-fetched `recent_actions` (no extra
    query), picks via session_selector.select_next, and if nothing is selectable
    while the pool may still hold unusable ids (e.g. no embeddings) force-tops-up
    the pool and retries (up to _V2_FORCED_REFRESH_ATTEMPTS times, while each
    top-up still grows the pool).

    Returns (next_bid | None, kind, ctx, pool_embeddings, embedding_stats,
    pool_refreshed). The ctx is built BEFORE the pool-embedding fetch so the
    dislike-embedding lookup does not clobber the swipe-selection cache stats.
    """
    ctx = session_pool.build_session_ctx(
        session, hydrated_lv, project=project, recent_actions=recent_actions)
    pool_embeddings = engine.get_pool_embeddings(session.pool_ids)
    stats = engine.get_last_embedding_call_stats() or {}
    initial_batch = list(session.initial_batch or [])
    bid, kind = session_selector.select_next(
        session.pool_ids, session.exposed_ids, pool_embeddings, initial_batch, ctx)
    refreshed = False
    for _ in range(_V2_FORCED_REFRESH_ATTEMPTS):
        if bid is not None or not session_pool.refresh_if_low(
                session, hydrated_lv, force=True):
            break
        refreshed = True
        ctx.pool_scores = dict(session.pool_scores or {})
        pool_embeddings = engine.get_pool_embeddings(session.pool_ids)
        bid, kind = session_selector.select_next(
            session.pool_ids, session.exposed_ids, pool_embeddings, initial_batch, ctx)
    return bid, kind, ctx, pool_embeddings, stats, refreshed


# ── View body orchestration ───────────────────────────────────────────────────

def handle_swipe_extend(request, profile, session, session_id, client_buffer_ids,
                        session_locked=False):
    """Handle the S3 extend-session short-circuit path of SwipeView.post.

    Returns a Response directly.  `session_locked=True`: the caller already holds
    the select_for_update row lock inside an open transaction and passes that row.
    """
    with (contextlib.nullcontext() if session_locked else transaction.atomic()):
        if not session_locked:
            session = AnalysisSession.objects.select_for_update().get(
                session_id=session_id, user=profile
            )
        if session.phase not in ('converged', 'completed'):
            residual_noop = len([
                pid for pid in session.pool_ids
                if pid not in set(session.exposed_ids)
            ]) if session.pool_ids else 0
            can_continue_noop = (residual_noop >= 1)
            return Response({
                'accepted': True,
                'session_status': session.status,
                'progress': _progress(session),
                'next_image': None,
                'prefetch_image': None,
                'prefetch_image_2': None,
                'is_analysis_completed': session.phase in ('converged', 'completed'),
                'can_continue': can_continue_noop and session.phase in ('converged', 'completed'),
                'confidence': None,
            })

        _upgraded = session_pool.ensure_v2(session)
        session.phase = 'analyzing'
        session.convergence_history = []
        # Seed previous_pref_vector from the current centroid so delta_v tracking
        # resumes on the first post-extend swipe. Clearing to [] (old behaviour)
        # made compute_confidence always return None in the extended session.
        if session.like_vectors:
            _hydrated_lv_extend = hydrate_like_vectors(session)
            _, global_centroid = engine.compute_taste_centroids(
                _hydrated_lv_extend, session.current_round,
                multimodal_floor=session.multimodal_floor,
            )
            session.previous_pref_vector = global_centroid.tolist()
        else:
            _hydrated_lv_extend = []
            session.previous_pref_vector = []

        if client_buffer_ids:
            session.exposed_ids = _merge_buffer_into_exposed(session.exposed_ids, client_buffer_ids)

        _extend_fields = [
            'phase', 'convergence_history', 'previous_pref_vector',
            'exposed_ids', 'pool_ids', 'pool_scores', 'current_pool_tier',
            'original_filters',
        ]
        if _upgraded:
            _extend_fields.append('initial_batch')
        # Pool top-up + card pick via the v2 selector.
        session_pool.refresh_if_low(session, _hydrated_lv_extend)
        next_card_id = _v2_select_card(
            session, _hydrated_lv_extend, session.project,
            _recent_actions(session, session_pool.recent_actions_window()),
        )[0]
        next_card = engine.get_building_card(next_card_id) if next_card_id else None
        if next_card:
            session.exposed_ids = session.exposed_ids + [next_card['canonical_bld_id']]

        session.save(update_fields=_extend_fields)

    residual_after = len([
        pid for pid in session.pool_ids if pid not in set(session.exposed_ids)
    ]) if session.pool_ids else 0
    return Response({
        'accepted': True,
        'session_status': session.status,
        'progress': _progress(session),
        'next_image': next_card,
        'prefetch_image': None,
        'prefetch_image_2': None,
        'is_analysis_completed': next_card is None,
        'can_continue': (residual_after >= 1),
        'confidence': None,
    })


def _building_missing(session, canonical_bld_id):
    """True when the swiped id has to be rejected as 'building not found'."""
    # Validate building exists and is publishable before acquiring the row lock.
    # '__action_card__' is a synthetic sentinel — never hits the buildings DB.
    # Pool members (server-produced, publishable-gated; client seeds excluded) skip
    # the per-swipe buildings SELECT 1 — see _building_id_is_trusted.
    if (
        canonical_bld_id and canonical_bld_id != _ACTION_CARD_ID
        and not _building_id_is_trusted(session, canonical_bld_id)
    ):
        with connections['buildings'].cursor() as cur:
            cur.execute(
                'SELECT 1 FROM canonical_v2_buildings'
                ' WHERE canonical_bld_id = %s AND is_publishable = true',
                [canonical_bld_id],
            )
            if not cur.fetchone():
                return True
    return False


def _record_swipe_event(session, canonical_bld_id, action, idempotency_key):
    """Step 2. Returns the 'duplicate' Response when the key is already recorded, else None."""
    # 2. Record swipe — nested savepoint to handle concurrent duplicate races.
    # Two concurrent requests with the same idempotency_key can both pass the
    # pre-check at line ~424 before either has committed. The savepoint ensures
    # the outer atomic block stays healthy when the constraint fires on the second.
    try:
        with transaction.atomic():  # savepoint
            SwipeEvent.objects.create(
                session=session, canonical_bld_id=canonical_bld_id,
                action=action, idempotency_key=idempotency_key,
            )
    except IntegrityError:
        # Concurrent duplicate raced past the pre-check. Bail out — the other
        # request already committed the row. Re-read session for latest state.
        logger.info('Concurrent duplicate swipe caught at create: %s', idempotency_key)
        session.refresh_from_db()
        return Response({
            'accepted': True,
            'session_status': session.status,
            'progress': _progress(session),
            'next_image': None,
            'prefetch_image': None,
            'prefetch_image_2': None,
            'is_analysis_completed': session.status == 'completed',
            'can_continue': False,
            'confidence': None,
            'detail': 'duplicate',
        })
    return None


def _apply_to_taste_lists(request, profile, session, project,
                          canonical_bld_id, action, embedding):
    """Step 3 (real cards only)."""
    if action == 'like':
        existing_ids = _liked_id_only(project.liked_ids)
        if canonical_bld_id not in existing_ids:
            try:
                raw_intensity = request.data.get('intensity', 1.0)
                intensity = float(raw_intensity) if raw_intensity is not None else 1.0
            except (TypeError, ValueError):
                intensity = 1.0
            intensity = max(0.0, min(2.0, intensity))
            project.liked_ids = project.liked_ids + [
                {'id': canonical_bld_id, 'intensity': intensity}
            ]
        if embedding:
            # New shape: store only {id, round} — no 384-float payload in the
            # session row.  Populate the embedding cache immediately while we
            # still have `embedding` in hand so same-process hydration always hits.
            cache_embedding(canonical_bld_id, embedding)
            session.like_vectors = session.like_vectors + [
                {'id': canonical_bld_id, 'round': session.current_round}
            ]
    else:
        if canonical_bld_id not in project.disliked_ids:
            project.disliked_ids = project.disliked_ids + [canonical_bld_id]
    project.save(update_fields=['liked_ids', 'disliked_ids', 'updated_at'])
    # /projects/ list (counts changed) + project detail: one batched
    # delete_many, deferred to after COMMIT so the cache round trips happen
    # outside the session/project row locks.
    evict_swipe_caches_after_commit(profile.id, project.project_id)


def _hydrate_session_likes(session):
    """Hydrated like_vectors of the session (also for action-card swipes)."""
    # Hydrate like_vectors once here; reused by all convergence + MMR calls below.
    # Hydration is cheap when embeddings are already in Django cache (like-time set).
    _hydrated_lv = hydrate_like_vectors(session) if session.like_vectors else []
    if session.like_vectors and len(_hydrated_lv) < len(session.like_vectors):
        logger.warning(
            'Session %s: %d like_vectors stored but %d hydrated — dropped likes with missing embeddings',
            session.session_id, len(session.like_vectors), len(_hydrated_lv),
        )
    return _hydrated_lv


def _track_convergence(session, _hydrated_lv):
    """Step 5 (real cards only): append Delta-V and move previous_pref_vector."""
    # 5. Convergence -- use K-Means global centroid during analyzing, pref_vector during exploring.
    # Note: Delta-V is appended on EVERY analyzing swipe (not gated by action == 'like'),
    # so `convergence_window` counts rounds, not likes. On a dislike the centroid still
    # shifts slightly due to recency-weight drift, so Delta-V is smaller but non-zero.
    # Known bias: dislike Delta-V < like Delta-V may pull the moving average down on
    # dislike-heavy sequences. Acceptable per research/spec/requirements.md Section 11
    # Tier A Topic 10 Option A; revisit with data if problematic.
    # Action-card swipe: skip convergence tracking (no taste data recorded).
    if session.phase == 'analyzing' and _hydrated_lv:
        _, global_centroid = engine.compute_taste_centroids(
            _hydrated_lv, session.current_round,
            multimodal_floor=session.multimodal_floor,
        )
        centroid_list = global_centroid.tolist()
        if session.previous_pref_vector:
            delta_v = engine.compute_convergence(centroid_list, session.previous_pref_vector)
            if delta_v is not None:
                session.convergence_history = session.convergence_history + [delta_v]
        session.previous_pref_vector = centroid_list
    elif session.phase == 'exploring':
        if session.preference_vector and session.previous_pref_vector:
            delta_v = engine.compute_convergence(
                session.preference_vector, session.previous_pref_vector
            )
            if delta_v is not None:
                session.convergence_history = session.convergence_history + [delta_v]
        session.previous_pref_vector = list(session.preference_vector) if session.preference_vector else []


def _enter_analyzing_if_ready(session, _hydrated_lv):
    """Step 6, exploring -> analyzing (real cards only)."""
    like_count = len(_hydrated_lv) if _hydrated_lv is not None else len(session.like_vectors)

    if session.phase == 'exploring' and swipe_rules.should_enter_analyzing(like_count):
        session.phase = 'analyzing'
        # Reset convergence state: the analyzing phase tracks Delta-V between K-Means
        # centroids, but `previous_pref_vector` currently holds the exploring-phase
        # preference_vector (a different physical quantity). Clearing both prevents
        # the first analyzing Delta-V from being a cross-metric centroid-vs-pref_vector
        # distance. Matches the reset pattern in the "Reset and keep going" action-card
        # path above. See research/spec/requirements.md Section 11 Tier A Topic 10.
        session.convergence_history = []
        session.previous_pref_vector = []
        logger.info('Session %s: exploring -> analyzing (likes=%d)', session.session_id, like_count)


def _converge_if_ready(session, _is_action_card):
    """Step 6, analyzing -> converged.

    Returns the recent-actions window: it is read on every swipe and reused by
    card selection and telemetry.
    """
    _convergence_window = RC.get('convergence_window', 3)
    _recent_action_window = max(_convergence_window, session_pool.recent_actions_window())
    _recent_actions_window = _recent_actions(session, _recent_action_window)
    _recent_convergence_actions = _recent_actions_window[-_convergence_window:]
    if not _is_action_card and session.phase == 'analyzing' and (
        swipe_rules.convergence_floor_met(session_pool.swipes_in_session(session))
    ) and engine.check_convergence(
        session.convergence_history,
        RC.get('convergence_threshold', 0.13),
        _convergence_window,
        _recent_convergence_actions,
        RC.get('convergence_min_recent_likes', 0),
    ):
        session.phase = 'converged'
        logger.info('Session %s: analyzing -> converged', session.session_id)
    return _recent_actions_window


def _refresh_pool(session, _hydrated_lv):
    """Step 6b. Returns True when the pool was refreshed."""
    # 6b. Pool exhaustion guard (§5.6 + §6 implementation requirement A4):
    # If remaining pool < 5 buildings, escalate to next filter relaxation tier
    # to extend the pool with new candidates before card selection.
    # refresh_pool_if_low mutates session.pool_ids/pool_scores/current_pool_tier
    # in-place when escalation fires.
    _pool_refreshed_v2 = False
    if session.phase not in ('converged', 'completed'):
        _pool_refreshed_v2 = session_pool.refresh_if_low(session, _hydrated_lv)
    return _pool_refreshed_v2


def _converge_if_pool_exhausted(session):
    """Step 7."""
    # 7. Check pool exhaustion (hard-empty fallback after refresh attempt)
    remaining = [pid for pid in session.pool_ids if pid not in set(session.exposed_ids)]
    if not remaining and session.phase not in ('converged', 'completed'):
        session.phase = 'converged'
        logger.info('Session %s: pool exhausted -> converged', session.session_id)


def _select_for_swipe(session, _hydrated_lv, project, _recent_actions_window,
                      action, _is_action_card):
    """Step 8, the selector half.

    Returns (v2_bid, card_kind, selector_ctx, pool_embeddings, embedding_stats,
    pool_refreshed).
    """
    _selector_ctx = None
    _card_kind = '-'
    _v2_bid = None
    # Does this swipe pick a real card? (mirrors the branch chain in _choose_next_bid)
    if _is_action_card:
        _v2_wants_card = action != 'like'
    elif session.phase == 'converged':
        _v2_wants_card = bool(session.action_card_shown)
    else:
        _v2_wants_card = session.phase in ('exploring', 'analyzing')
    if _v2_wants_card:
        (_v2_bid, _card_kind, _selector_ctx, pool_embeddings,
         _embedding_stats, _v2_refreshed) = _v2_select_card(
            session, _hydrated_lv, project, _recent_actions_window)
    else:
        pool_embeddings = engine.get_pool_embeddings(session.pool_ids)
        # Capture IMP-7 cache stats right after the primary get_pool_embeddings call.
        _embedding_stats = engine.get_last_embedding_call_stats() or {}
        _v2_refreshed = False
    return (_v2_bid, _card_kind, _selector_ctx, pool_embeddings,
            _embedding_stats, _v2_refreshed)


def _choose_next_bid(session, action, _is_action_card, _v2_bid):
    """Step 8, the branch chain. Returns (next_bid, action_card_accepted)."""
    # ID selection only — DB fetch deferred to post-transaction batch call.
    #
    # TASTE-FLOW: When converged, do NOT force-end the session.
    # Emit the action-card sentinel so the frontend offers "결과 보러 가기"
    # without auto-navigating.  The sentinel is never added to exposed_ids or
    # fetched from the buildings DB.
    #
    # Action-card 'dislike' (LEFT = keep exploring): select the next real card
    # from the pool, as if convergence hadn't happened.  If pool is empty,
    # the view sets is_analysis_completed.
    #
    # Action-card 'like' (RIGHT = go to report): the view returns
    # is_analysis_completed=True so the frontend navigates to the report.
    # We fall through to next_bid=None here; the view special-cases this.
    if _is_action_card and action == 'like':
        # User chose the report: signal completion to the view.
        next_bid = None
        _action_card_accepted = True
    elif _is_action_card and action == 'dislike':
        # LEFT swipe on the action card = keep exploring: pick the next real card.
        # action_card_shown is already True, so the prompt is never re-offered.
        next_bid = _v2_bid
        _action_card_accepted = False
    elif session.phase == 'converged':
        # TASTE-FLOW emit-once: show the action card only the FIRST time
        # convergence is reached.  Afterwards serve real cards (converged-continue).
        if not session.action_card_shown:
            next_bid = _ACTION_CARD_ID
            session.action_card_shown = True
            _action_card_accepted = False
        else:
            _action_card_accepted = False
            next_bid = _v2_bid
    elif session.phase in ('exploring', 'analyzing'):
        _action_card_accepted = False
        next_bid = _v2_bid
        if not next_bid:
            # Nothing selectable even after a forced top-up: the DB is truly spent.
            session.phase = 'converged'
            logger.info('Session %s: taste_v2 pool exhausted -> converged', session.session_id)
    else:
        _action_card_accepted = False
        next_bid = None

    # Add real cards to exposed_ids; the action-card sentinel is NEVER added.
    if next_bid and next_bid != _ACTION_CARD_ID and next_bid not in session.exposed_ids:
        session.exposed_ids = session.exposed_ids + [next_bid]

    return next_bid, _action_card_accepted


def _save_swipe_session(session, _session_snapshot, _pool_refreshed_v2, _v2_upgraded):
    # Save session BEFORE prefetch so concurrent requests see updated exposed_ids.
    # Only fields that changed under the lock are written (value compare against
    # the snapshot); pool_* / original_filters / initial_batch are additionally
    # forced when the pool was refreshed or the v2 upgrade ran, so the old
    # "persist refresh_if_low / ensure_v2 mutations" guarantee is kept even if
    # the compare were ever fooled.
    _force = set()
    if _pool_refreshed_v2:
        _force.update(('pool_ids', 'pool_scores', 'current_pool_tier', 'original_filters'))
    if _v2_upgraded:
        _force.update(('pool_scores', 'original_filters', 'initial_batch'))
    _save_fields = _changed_session_fields(session, _session_snapshot, _force)
    if _save_fields:
        session.save(update_fields=_save_fields)


def _build_swipe_result(
    session, project, next_bid, _hydrated_lv, pool_embeddings, _recent_actions_window,
    _selector_ctx, _card_kind, _embedding_stats, _pool_escalation_fired,
    _timing_marks, _t_start, _action_card_accepted,
):
    # Save copies for prefetch calculation outside transaction.
    # saved_like_vectors is already hydrated (via _hydrated_lv computed above)
    # so compute_sync_prefetch can pass it directly to engine functions.
    saved_pool_ids = list(session.pool_ids)
    saved_exposed_ids = list(session.exposed_ids)
    saved_like_vectors = list(_hydrated_lv)
    saved_initial_batch = list(session.initial_batch) if session.initial_batch else []
    saved_current_round = session.current_round
    saved_phase = session.phase
    saved_multimodal_floor = session.multimodal_floor
    # Cache pool_embeddings -- same pool_ids, no need to re-fetch outside transaction
    saved_pool_embeddings = pool_embeddings
    saved_recent_actions = list(_recent_actions_window)
    # taste_v2 only: plain-data selector snapshot for the prefetch lookahead
    saved_selector_ctx = _selector_ctx

    # Return the data needed by the view for the post-transaction prefetch + response
    return {
        'session': session,
        'project': project,
        'next_bid': next_bid,
        'saved_pool_ids': saved_pool_ids,
        'saved_exposed_ids': saved_exposed_ids,
        'saved_like_vectors': saved_like_vectors,
        'saved_initial_batch': saved_initial_batch,
        'saved_current_round': saved_current_round,
        'saved_phase': saved_phase,
        'saved_multimodal_floor': saved_multimodal_floor,
        'saved_pool_embeddings': saved_pool_embeddings,
        'saved_recent_actions': saved_recent_actions,
        'saved_selector_ctx': saved_selector_ctx,
        '_card_kind': _card_kind,
        'pool_embeddings': pool_embeddings,
        '_embedding_stats': _embedding_stats,
        '_pool_escalation_fired': _pool_escalation_fired,
        '_timing_marks': _timing_marks,
        '_t_start': _t_start,
        # True when user RIGHT-swiped the action card (chose the report)
        '_action_card_accepted': _action_card_accepted,
    }


def handle_swipe_normal(
    request, profile, session, session_id,
    canonical_bld_id, action, idempotency_key, client_buffer_ids,
    session_locked=False,
):
    """Handle the normal swipe path of SwipeView.post.

    Returns either a Response (on error / concurrent-duplicate path) or a
    plain dict with transaction results.  The view unpacks the dict and handles
    the post-transaction prefetch + thread spawning with local patch targets
    (``apps.recommendation.views.swipe.threading.Thread`` and
    ``apps.recommendation.views.swipe._emit_telemetry_thread``).

    `session_locked=True`: the view already holds the session row lock (one
    select_for_update read inside its own transaction) and passes that row; this
    function then neither opens a transaction nor re-reads the session. Lock order
    is unchanged: Session -> Project.
    """
    import time as _time
    _t_start = _time.perf_counter()
    _timing_marks = {}  # step_name -> elapsed_ms from _t_start

    def _mark(step):
        _timing_marks[step] = round((_time.perf_counter() - _t_start) * 1000, 2)

    _is_action_card = canonical_bld_id == _ACTION_CARD_ID
    if _building_missing(session, canonical_bld_id):
        return Response({'detail': 'building not found'}, status=status.HTTP_404_NOT_FOUND)

    with (contextlib.nullcontext() if session_locked else transaction.atomic()):
        # Lock session row to prevent concurrent swipe corruption
        if not session_locked:
            session = AnalysisSession.objects.select_for_update().get(
                session_id=session_id, user=profile
            )
        # Values as read under the lock; the save below writes only what changed.
        _session_snapshot = _snapshot_session_fields(session)
        _mark('lock_acquired')
        # Every session runs on the taste_v2 rule: upgrade marker-less (pre-deploy)
        # sessions lazily, under this row lock.
        _v2_upgraded = session_pool.ensure_v2(session)
        # Keep Project JSON lists synchronized per existing API contract.
        # Lock order: Session -> Project.
        project = Project.objects.select_for_update().get(pk=session.project_id)

        # 1. Get embedding and update preference vector
        # Action-card swipe: no building involved — skip embedding entirely.
        embedding = None
        if not _is_action_card:
            embedding = engine.get_building_embedding(canonical_bld_id)
        _mark('embed_done')
        if embedding:
            session.preference_vector = engine.update_preference_vector(
                session.preference_vector, embedding, action
            )

        # 2. Record swipe.
        # Action-card swipes are not real buildings — do NOT create a SwipeEvent row
        # (avoids FK/unique constraint failures and keeps taste data clean).
        if not _is_action_card:
            duplicate = _record_swipe_event(session, canonical_bld_id, action, idempotency_key)
            if duplicate is not None:
                return duplicate

        # 3. Update project liked/disliked lists and in-session like vectors.
        # Action-card swipe must never pollute liked_ids / disliked_ids / like_vectors.
        if not _is_action_card:
            _apply_to_taste_lists(
                request, profile, session, project, canonical_bld_id, action, embedding)

        # 4. Increment round (action-card swipe does NOT count as a real round)
        if not _is_action_card:
            session.current_round += 1

        # 5. Convergence.
        _hydrated_lv = _hydrate_session_likes(session)
        if not _is_action_card:
            _track_convergence(session, _hydrated_lv)

        # 5a. Merge client buffer into exposed_ids BEFORE card selection.
        # This prevents the backend from re-selecting any card the frontend
        # already has in its visible queue (fixes queue drift bugs).
        if client_buffer_ids:
            session.exposed_ids = _merge_buffer_into_exposed(session.exposed_ids, client_buffer_ids)

        # 6. Phase transitions (skip for action-card swipe — phase is already 'converged'
        # and no new taste evidence was recorded, so transitions would be spurious).
        if not _is_action_card:
            _enter_analyzing_if_ready(session, _hydrated_lv)
        _recent_actions_window = _converge_if_ready(session, _is_action_card)

        # 6b. Pool refresh, then 7. pool exhaustion.
        _tier_before_refresh = session.current_pool_tier
        _pool_refreshed_v2 = _refresh_pool(session, _hydrated_lv)
        _converge_if_pool_exhausted(session)

        # 8. Card selection (taste_v2 selector for every session)
        (_v2_bid, _card_kind, _selector_ctx, pool_embeddings,
         _embedding_stats, _v2_refreshed) = _select_for_swipe(
            session, _hydrated_lv, project, _recent_actions_window, action, _is_action_card)
        _pool_refreshed_v2 = _pool_refreshed_v2 or _v2_refreshed
        _pool_escalation_fired = session.current_pool_tier != _tier_before_refresh
        next_bid, _action_card_accepted = _choose_next_bid(
            session, action, _is_action_card, _v2_bid)

        _mark('select_done')

        _save_swipe_session(session, _session_snapshot, _pool_refreshed_v2, _v2_upgraded)

    return _build_swipe_result(
        session, project, next_bid, _hydrated_lv, pool_embeddings, _recent_actions_window,
        _selector_ctx, _card_kind, _embedding_stats, _pool_escalation_fired,
        _timing_marks, _t_start, _action_card_accepted,
    )


def build_swipe_telemetry(
    request, session, profile, action, canonical_bld_id, idempotency_key,
    _embedding_stats, _pool_escalation_fired, _timing_marks, prefetch_strategy,
    saved_recent_actions,
):
    """Build the telemetry kwargs dicts for the swipe + confidence_update events.

    Called by SwipeView.post after prefetch, before spawning the telemetry thread.
    Pure data assembly — no DB writes, no threads.
    """
    _timing_breakdown = {
        'lock_ms':     max(0, _timing_marks.get('lock_acquired', 0)),
        'embed_ms':    max(0, _timing_marks.get('embed_done', 0) - _timing_marks.get('lock_acquired', 0)),
        'select_ms':   max(0, _timing_marks.get('select_done', 0) - _timing_marks.get('embed_done', 0)),
        'prefetch_ms': max(0, _timing_marks.get('prefetch_done', 0) - _timing_marks.get('select_done', 0)),
        'total_ms':    max(0, _timing_marks.get('total', 0)),
    }
    # intensity was computed inside the action=='like' branch; initialize to None for dislike
    _intensity = None
    if action == 'like':
        try:
            raw_intensity = request.data.get('intensity', 1.0)
            _intensity = float(raw_intensity) if raw_intensity is not None else 1.0
            _intensity = max(0.0, min(2.0, _intensity))
        except (TypeError, ValueError):
            _intensity = 1.0
    _rank_in_pool = None
    try:
        _rank_in_pool = session.pool_ids.index(canonical_bld_id)
    except (ValueError, AttributeError):
        pass
    # IMP-7 §6 swipe telemetry extensions
    _cache_misses = _embedding_stats.get('cache_misses', 1)
    _pool_sig = None
    try:
        _pool_sig = hashlib.sha256(
            ','.join(sorted(session.pool_ids)).encode()
        ).hexdigest()[:16]
    except Exception:
        pass

    confidence = engine.compute_confidence(
        session.convergence_history,
        RC.get('convergence_threshold', 0.13),
        window=RC.get('convergence_window', 3),
        recent_actions=saved_recent_actions[-RC.get('convergence_window', 3):],
        min_recent_likes=RC.get('convergence_min_recent_likes', 0),
    )

    _swipe_telem = dict(
        session=session, user=profile, direction=action, card_id=canonical_bld_id,
        intensity=_intensity, rank_in_pool=_rank_in_pool,
        timing_breakdown=_timing_breakdown, idempotency_key=idempotency_key,
        cache_hit=_cache_misses == 0,
        cache_source='precompute' if _cache_misses == 0 else 'fresh',
        cache_partial_miss_count=_cache_misses,
        prefetch_strategy=prefetch_strategy,
        db_call_count=None,
        pool_escalation_fired=_pool_escalation_fired,
        pool_signature_hash=_pool_sig,
    )
    _confidence_telem = None
    if confidence is not None:
        dominant_attrs = []
        if session.preference_vector:
            pref = np.asarray(session.preference_vector, dtype=float)
            if pref.size > 0:
                top_idxs = np.argsort(np.abs(pref))[-3:][::-1]
                dominant_attrs = [int(i) for i in top_idxs]
        _clustering_stats = engine.get_last_clustering_stats() or {}
        _confidence_telem = dict(
            session=session, user=profile,
            confidence=round(float(confidence), 4),
            dominant_attrs=dominant_attrs,
            action=action,
            cluster_count_used=_clustering_stats.get('cluster_count_used'),
            silhouette_score=_clustering_stats.get('silhouette_score'),
            soft_relevance_used=_clustering_stats.get('soft_relevance_used', False),
            n_likes_at_decision=_clustering_stats.get('n_likes_at_decision'),
        )

    return _swipe_telem, _confidence_telem, confidence, _timing_breakdown, _cache_misses


def compute_sync_prefetch(
    saved_phase=None, saved_exposed_ids=None, saved_initial_batch=None,
    saved_current_round=None, saved_pool_ids=None, saved_pool_embeddings=None,
    saved_like_vectors=None, saved_multimodal_floor=None,
    *, selector_ctx=None,
):
    """Compute prefetch IDs on the sync path (CPU-only, no DB).

    Returns (pf_bid, pf2_bid) from the taste_v2 selector lookahead. The legacy
    phase/round/like-vector positionals are accepted (and ignored) so older
    callers keep working; `selector_ctx` is what drives the pick.
    """
    if selector_ctx is None:
        return None, None
    try:
        return swipe_rules.lookahead(
            saved_pool_ids or [], saved_exposed_ids or [], saved_pool_embeddings or {},
            saved_initial_batch or [], selector_ctx,
        )
    except Exception:
        return None, None

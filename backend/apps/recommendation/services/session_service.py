"""session_service.py — orchestration extracted from views/sessions.py.

Pure move: logic relocated verbatim from SessionCreateView, SessionStateView,
and SessionResultView. Zero behaviour changes. Response objects are built and
returned here so the views stay thin.

Mock-patch discipline (CRITICAL):
- engine, services, event_log imported AS MODULES so that test patches via
  `apps.recommendation.views.engine.<fn>` resolve at call time through the
  shared module object.
- NEVER `from ..engine import some_fn` — that copies the name into this
  module's namespace and breaks the patch path.
"""
import logging

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from rest_framework import status
from rest_framework.response import Response

from .. import engine  # noqa: import MODULE — patch path apps.recommendation.views.engine.*
from .. import event_log  # noqa: import MODULE — patch path apps.recommendation.views.event_log.*
from .. import services  # noqa: import MODULE — patch path apps.recommendation.views.services.*
from ..models import Project, AnalysisSession
from ..caches import evict_projects_list, evict_user_profile_detail, evict_project_detail
from ..perf_timing import stage
from ..views._shared import _progress, _liked_id_only
from ..taste_start import session_pool, session_selector
from ..taste_start.tag_io import parse_tags
from .hydration import hydrate_like_vectors
from .swipe_service import _build_action_card

logger = logging.getLogger('apps.recommendation')
RC = settings.RECOMMENDATION


# ---------------------------------------------------------------------------
# TASTE-BOARD-NAME (PERF-MISC-1): deterministic board names, no LLM
# ---------------------------------------------------------------------------
# A placeholder board name is replaced synchronously by a deterministic
# name-from-filters (services._deterministic_board_name + _dedup_board_name).
# The former post-commit Gemini "name upgrade" thread was removed: the name it
# produced was never seen (SaveBoardModal overwrites it) and cost one LLM call
# (~0.8-1.5 s background) per session. services.generate_taste_board_name stays
# importable for tooling/tests but create_session no longer calls it.

# Names the clients send when the user has not named the board:
#   ''                    -- no name
#   'untitled'            -- frontend api/sessions.js fallback ('Untitled')
#   'untitled project'    -- en locale search.untitledProject
#   '제목 없는 프로젝트'  -- ko locale search.untitledProject
# Compared against `_raw_name.lower()`.
_PLACEHOLDER_NAMES = frozenset({'', 'untitled', 'untitled project', '제목 없는 프로젝트'})


# ---------------------------------------------------------------------------
# SessionCreateView orchestration
# ---------------------------------------------------------------------------

def create_session(request, profile, recent_cutoff):
    """Orchestrate session creation.

    ``recent_cutoff`` is computed by the caller (views/sessions.py) as
    ``timezone.now() - timedelta(seconds=30)`` so that the
    ``apps.recommendation.views.sessions.timezone`` mock.patch target in
    test_session_create_dedupe.py remains effective.

    All other orchestration (input validation, dedupe, pool creation,
    initial-batch selection, DB writes, cache eviction, event emission)
    lives here verbatim from the original view body.
    """
    project_id      = request.data.get('project_id')
    _raw_name       = (request.data.get('name') or '').strip()[:100]
    # Detect placeholder names that should be replaced with an auto-generated name.
    _is_placeholder_name = _raw_name.lower() in _PLACEHOLDER_NAMES
    filters         = request.data.get('filters') or {}

    # Validate and sanitize seed_ids: must be a list of strings, max 50
    raw_seeds = request.data.get('seed_ids') or []
    if not isinstance(raw_seeds, list):
        raw_seeds = []
    seed_ids = [s for s in raw_seeds if isinstance(s, str) and len(s) <= 20][:50]

    # raw_query: accept 'raw_query' (new FE key) with 'query' fallback for old clients.
    # Separate from _raw_query_early below (which is coerced to None > 1000 chars for RRF).
    raw_query = (request.data.get('raw_query') or request.data.get('query') or '').strip()[:2000]

    # Fix 2: resolve project_id early so dedupe can skip when client targets a specific project.
    # If project_id is provided and matches an owned Project, the user is targeting THIS board:
    # the Case #3 resume guard below resumes its live session by default (force_new opens a fresh
    # one) -- either way dedupe (which guards project-less duplicate POSTs) is inappropriate here.
    project = None
    if project_id:
        try:
            project = Project.objects.filter(project_id=project_id, user=profile).first()
        except Exception:
            project = None

    # ── Case #3 resume guard (server-side) ───────────────────────────────
    # When the client targets an existing board (project_id resolved) and does
    # NOT explicitly request a fresh session (force_new), resume the latest
    # non-completed AnalysisSession for that project instead of opening a blank
    # one. All algorithm state (like_vectors with original rounds,
    # preference_vector, phase, convergence_history, pool_ids, exposed_ids)
    # lives on the session row, so resuming == full restoration with zero
    # reconstruction. get_session_state() serves the current card from the
    # session's phase (exploring/analyzing/converged) + prefetch.
    force_new = request.data.get('force_new') in (True, 'true', 'True', 1, '1')
    if project is not None and not force_new:
        resumable = (
            AnalysisSession.objects
            .filter(project=project, user=profile)
            .exclude(status='completed')
            .exclude(phase='completed')
            .order_by('-created_at')
            .first()
        )
        if resumable is not None:
            logger.info(
                'Session resume (Case #3): project=%s -> session=%s phase=%s likes=%d',
                project.project_id, resumable.session_id, resumable.phase,
                len(resumable.like_vectors or []),
            )
            return get_session_state(request, resumable)

    # taste_v2 (Taste-start redesign): tags + chosen start cards instead of filters.
    if isinstance(request.data.get('taste_tags'), list) and 'start_ids' in request.data:
        return _create_session_v2(
            request, profile, recent_cutoff, project, force_new,
            _raw_name, _is_placeholder_name, raw_query,
        )

    # Legacy-filters create (no taste_tags): convert the filters to tags and go
    # through the SAME v2 create path as the Taste-start screen. Used by the
    # frontend resume fallback when a board has no resumable session.
    return _create_session_from_filters(
        request, profile, recent_cutoff, project, force_new,
        _raw_name, _is_placeholder_name, raw_query, filters, seed_ids,
    )


def _create_session_from_filters(request, profile, recent_cutoff, project, force_new,
                                 raw_name, is_placeholder_name, raw_query, filters, seed_ids):
    """Legacy-filters create -> tags -> start cards -> shared v2 create core."""
    from ..taste_start import legacy_filters, matching, tag_io

    if not isinstance(filters, dict):
        filters = {}
    project_name = raw_name or 'Untitled'

    # Dedupe guard (INFRA-DEPLOY-3 follow-up): a client retry-on-timeout within 30 s
    # with the same name + raw_query + filters reuses the existing session instead of
    # creating a second Project/Session pair. Only when the client did NOT supply a
    # valid project_id. The board's stored filters carry the v2 tags next to the
    # original filters, so compare without the 'taste_tags' key.
    if project is None:
        existing_session = (
            AnalysisSession.objects.filter(
                user=profile,
                created_at__gte=recent_cutoff,
                project__name=project_name,
                project__raw_query=raw_query,
            )
            .order_by('-created_at')
            .first()
        )
        if existing_session and {
            k: v for k, v in (existing_session.project.filters or {}).items()
            if k != 'taste_tags'
        } == (filters or {}):
            with stage('dedupe_return_existing', session_id=str(existing_session.session_id)):
                initial_batch = list(existing_session.initial_batch or [])
                first_card = engine.get_building_card(initial_batch[0]) if initial_batch else None
                logger.info(
                    'Session create dedupe hit: returning existing session %s for user %s '
                    '(name=%r raw_query=%r)',
                    existing_session.session_id, profile.id, project_name,
                    raw_query[:40] if raw_query else '',
                )
                evict_projects_list(profile.id)
                evict_user_profile_detail(profile.user.id)
                return Response({
                    'session_id': str(existing_session.session_id),
                    'project_id': str(existing_session.project.project_id),
                    'name': existing_session.project.name,
                    'session_status': existing_session.status,
                    'next_image': first_card,
                    'prefetch_image': None,
                    'prefetch_image_2': None,
                    'progress': _progress(existing_session),
                    'filter_relaxed': False,
                    'deduped': True,
                }, status=status.HTTP_200_OK)

    # Guest board-limit gate -- same rule (and same position) as before the refactor,
    # so a blocked guest gets 403 without any pool / start-card queries.
    if project is None and profile.is_guest and Project.objects.filter(user=profile).count() >= 3:
        return Response(
            {'detail': 'verify_required', 'reason': 'board_limit_reached', 'limit': 3},
            status=status.HTTP_403_FORBIDDEN,
        )

    active_filters = dict(filters or (project.filters if project else None) or {})

    # Tags: the board's own v2 tags win; else convert the (request or board) filters.
    tags = session_pool.stored_tags(project) if project is not None else []
    if not tags:
        tags = legacy_filters.filters_to_tags(active_filters)
    tag_dicts = [t.to_dict() for t in tags]
    # Re-read through tag_io (same trust boundary as browser-sent tags).
    tags = tag_io.parse_tags(tag_dicts)

    exclude_ids = []
    if project is not None:
        exclude_ids = _liked_id_only(project.liked_ids) + [
            d for d in (project.disliked_ids or []) if isinstance(d, str)]

    # Start cards: best tag matches, else 3 diverse buildings (as the recognize view does).
    with stage('legacy_start_ids'):
        if matching.has_want_tags(tags):
            start_ids = [m['canonical_bld_id'] for m in
                         matching.top_matches(tags, exclude_ids=exclude_ids, limit=_MAX_START_IDS)]
        else:
            excl = set(exclude_ids)
            start_ids = [c['canonical_bld_id'] for c in
                         engine.get_diverse_random(n=_MAX_START_IDS + len(excl))
                         if c and c.get('canonical_bld_id') not in excl][:_MAX_START_IDS]
    if not start_ids:
        return Response({'detail': 'No buildings match your criteria'}, status=404)

    saved_filters = {k: v for k, v in active_filters.items() if k != 'image_focus'}  # legacy key
    return _create_v2_core(
        profile, recent_cutoff, project, raw_name, is_placeholder_name, raw_query,
        tags, start_ids, exclude_ids,
        seed_ids=seed_ids, name_filters=saved_filters, board_filters=filters,
        dedupe=False, guest_gate=False,
    )


# ---------------------------------------------------------------------------
# taste_v2 session create (Taste-start redesign, spec §5/§6)
# ---------------------------------------------------------------------------

_MAX_START_IDS = 3
_MAX_EXCLUDE_IDS = 100


def _tags_to_name_filters(tags):
    """Filters-like dict (want tags only) so _deterministic_board_name can name the board."""
    out = {}
    for t in tags:
        if t.polarity == 'exclude' or not isinstance(t.value, str):
            continue
        if t.axis == 'use':
            key = 'typology_primary' if 'typology_primary' in (t.match or {}) else 'program'
        elif t.axis == 'style':
            key = 'style'
        elif t.axis == 'material':
            key = 'material'
        elif t.axis == 'country':
            key = 'location_country'
        else:
            continue
        out.setdefault(key, t.value)
    return out


def _bad_request(detail):
    return Response({'detail': detail}, status=status.HTTP_400_BAD_REQUEST)


def _create_session_v2(request, profile, recent_cutoff, project, force_new,
                       raw_name, is_placeholder_name, raw_query):
    """Create a taste_v2 session: tags + 1..3 chosen start cards (in order)."""
    # -- validate ---------------------------------------------------------
    try:
        tags = parse_tags(request.data.get('taste_tags'))
    except ValueError as exc:
        return _bad_request(f'invalid taste_tags: {exc}')
    raw_start = request.data.get('start_ids')
    if (not isinstance(raw_start, list) or not raw_start or len(raw_start) > _MAX_START_IDS
            or not all(isinstance(s, str) and 0 < len(s) <= 20 for s in raw_start)
            or len(set(raw_start)) != len(raw_start)):
        return _bad_request('start_ids must be 1-3 unique building id strings')

    raw_excl = request.data.get('exclude_ids') or []
    if (not isinstance(raw_excl, list) or len(raw_excl) > _MAX_EXCLUDE_IDS
            or not all(isinstance(s, str) and len(s) <= 20 for s in raw_excl)):
        return _bad_request('exclude_ids must be a list of at most 100 building id strings')

    return _create_v2_core(
        profile, recent_cutoff, project, raw_name, is_placeholder_name, raw_query,
        tags, raw_start, raw_excl,
    )


def _create_v2_core(profile, recent_cutoff, project, raw_name, is_placeholder_name, raw_query,
                    tags, raw_start, raw_excl, *, seed_ids=(),
                    name_filters=None, board_filters=None, dedupe=True, guest_gate=True):
    """Shared taste_v2 create: tags + 1..3 start cards (in order) -> session.

    Used by the Taste-start screen (`_create_session_v2`) and by the legacy-filters
    create (`_create_session_from_filters`). `seed_ids` (client seeds) stay in the
    pool right after the start cards; they remain untrusted (original_seed_ids).
    """
    tag_dicts = [t.to_dict() for t in tags]
    project_name = raw_name or 'Untitled'

    # -- dedupe (same user, last 30 s, same tags + start cards) -------------
    existing = None
    if dedupe:
        dedupe_qs = AnalysisSession.objects.filter(user=profile, created_at__gte=recent_cutoff)
        if project is not None:
            dedupe_qs = dedupe_qs.filter(project=project)
        elif not is_placeholder_name:
            # placeholder names get replaced by an auto-name, so they cannot be compared
            dedupe_qs = dedupe_qs.filter(project__name=project_name)
        existing = dedupe_qs.order_by('-created_at').first()
    if (existing is not None and session_pool.is_v2(existing)
            and (existing.project.filters or {}).get('taste_tags') == tag_dicts
            and list(existing.initial_batch or []) == list(raw_start)):
        with stage('dedupe_return_existing', session_id=str(existing.session_id)):
            ib = list(existing.initial_batch or [])
            first_card = engine.get_building_card(ib[0]) if ib else None
            evict_projects_list(profile.id)
            evict_user_profile_detail(profile.user.id)
            return Response({
                'session_id':       str(existing.session_id),
                'project_id':       str(existing.project.project_id),
                'name':             existing.project.name,
                'session_status':   existing.status,
                'next_image':       first_card,
                'prefetch_image':   None,
                'prefetch_image_2': None,
                'progress':         _progress(existing),
                'filter_relaxed':   False,
                'deduped':          True,
            }, status=status.HTTP_200_OK)

    # Guest board-limit gate (same rule as the legacy path).
    if guest_gate and project is None and profile.is_guest and Project.objects.filter(user=profile).count() >= 3:
        return Response(
            {'detail': 'verify_required', 'reason': 'board_limit_reached', 'limit': 3},
            status=status.HTTP_403_FORBIDDEN,
        )

    # -- start cards: publishable only, given order kept ---------------------
    with stage('fetch_initial_cards', n=len(raw_start)):
        cards = [c for c in engine.get_buildings_by_ids(raw_start) if c]
    by_id = {c['canonical_bld_id']: c for c in cards}
    start_ids = [s for s in raw_start if s in by_id]
    if not start_ids:
        return _bad_request('none of start_ids is a valid building')
    cards = [by_id[s] for s in start_ids]

    # -- pool ----------------------------------------------------------------
    exclude_ids = list(raw_excl)
    if project is not None:   # update mode: never re-serve what the board already judged
        exclude_ids += _liked_id_only(project.liked_ids) + [
            d for d in (project.disliked_ids or []) if isinstance(d, str)]
    with stage('create_pool', mode='taste_v2'):
        pool_ids, pool_scores = session_pool.build_pool(
            tags, start_ids, exclude_ids, head_ids=list(seed_ids or []))

    original_filters = {
        session_pool.SELECTOR_KEY: session_pool.SELECTOR_V2,
        'taste_tags': tag_dicts,
    }

    with stage('session_insert'):
        with transaction.atomic():
            if project is None:
                if is_placeholder_name:
                    base = services._deterministic_board_name(
                        name_filters if name_filters is not None else _tags_to_name_filters(tags))
                    if base == 'Untitled' and raw_name:
                        base = raw_name
                    project_name = services._dedup_board_name(base, profile)
                project = Project.objects.create(
                    user=profile, name=project_name,
                    filters={**(board_filters or {}), 'taste_tags': tag_dicts},
                    raw_query=raw_query, is_temp=True,
                )
            else:
                project.filters = {**(project.filters or {}), 'taste_tags': tag_dicts}
                project.save(update_fields=['filters', 'updated_at'])
            session = AnalysisSession.objects.create(
                user                     = profile,
                project                  = project,
                phase                    = 'exploring',
                pool_ids                 = pool_ids,
                pool_scores              = pool_scores,
                current_round            = 0,
                preference_vector        = [],
                exposed_ids              = [start_ids[0]],
                initial_batch            = start_ids,
                like_vectors             = [],
                convergence_history      = [],
                previous_pref_vector     = [],
                original_filters         = original_filters,
                original_filter_priority = [],
                original_seed_ids        = list(seed_ids or []),
                current_pool_tier        = 1,
            )

    evict_projects_list(profile.id)
    evict_user_profile_detail(profile.user.id)
    evict_project_detail(str(project.project_id))

    cache.set(
        f'prefetch:{session.session_id}:1',
        {
            'prefetch_card_id': start_ids[1] if len(start_ids) > 1 else None,
            'prefetch_card_2_id': start_ids[2] if len(start_ids) > 2 else None,
        },
        timeout=RC.get('async_prefetch_cache_timeout_seconds', 60),
    )

    logger.info('Session created (taste_v2): %s (pool=%d, tags=%d)',
                session.session_id, len(pool_ids), len(tags))

    with stage('emit_events'):
        event_log.emit_event_batch([
            {
                'event_type': 'session_start',
                'session': session,
                'user': profile,
                'query': raw_query or None,
                'filters': original_filters,
                'filter_priority': [],
                'raw_query': raw_query or None,
                'visual_description': None,
                'v_initial_success': False,
            },
            {
                'event_type': 'pool_creation',
                'session': session,
                'user': profile,
                'pool_size': len(pool_ids),
                'tier_used': 1,
                'filter_relaxed': False,
                'seed_count': len(seed_ids or []),
            },
        ])

    return Response({
        'session_id':       str(session.session_id),
        'project_id':       str(project.project_id),
        'name':             project.name,
        'session_status':   session.status,
        'next_image':       cards[0],
        'prefetch_image':   cards[1] if len(cards) > 1 else None,
        'prefetch_image_2': cards[2] if len(cards) > 2 else None,
        'progress':         _progress(session),
        'filter_relaxed':   False,
    }, status=status.HTTP_201_CREATED)


# ---------------------------------------------------------------------------
# SessionStateView orchestration
# ---------------------------------------------------------------------------

def _v2_next_card(session, ctx, pool_ids, exposed_ids, emb, initial_batch):
    """(card | None, building_id | None) via the taste_v2 selector."""
    bid, _kind = session_selector.select_next(pool_ids, exposed_ids, emb, initial_batch, ctx)
    if not bid:
        return None, None
    return engine.get_building_card(bid), bid


def _v2_lookahead_cards(session, like_vectors, pool_ids, exposed_ids, emb, initial_batch):
    """(prefetch_card, prefetch_card_2) behind the current card (spec §5-3).

    `exposed_ids` must already include the current card. Never raises.
    """
    prefetch_card = None
    prefetch_card_2 = None
    try:
        ctx = session_pool.build_session_ctx(session, like_vectors)
        prefetch_card, pf1 = _v2_next_card(
            session, ctx, pool_ids, exposed_ids, emb, initial_batch)
        if pf1:
            prefetch_card_2, _ = _v2_next_card(
                session, ctx, pool_ids, exposed_ids + [pf1], emb, initial_batch)
    except Exception:
        logger.exception('taste_v2 prefetch failed for session %s', session.session_id)
    return prefetch_card, prefetch_card_2


def get_session_state(request, session):
    """Orchestrate session-state retrieval. Verbatim from SessionStateView.get."""
    # Completed session: tell the frontend to go to results
    if session.status == 'completed' or session.phase == 'completed':
        return Response({
            'session_id':      str(session.session_id),
            'project_id':      str(session.project.project_id),
            'session_status':  session.status,
            'next_image':      None,
            'prefetch_image':  None,
            'prefetch_image_2': None,
            'progress':        _progress(session),
            'filter_relaxed':  False,
            'is_analysis_completed': True,
            'can_continue':    False,
        })

    # Every session uses the taste_v2 rule: upgrade a marker-less (pre-deploy)
    # session lazily, under a row lock, before anything reads it.
    session = session_pool.ensure_v2_locked(session)

    # Current card: the last card added to exposed_ids (or the first if brand-new)
    # If phase is converged, return an action card instead of a building card.
    exposed_ids = list(session.exposed_ids or [])
    pool_ids = list(session.pool_ids or [])
    initial_batch = list(session.initial_batch or [])
    like_vectors = hydrate_like_vectors(session) if session.like_vectors else []
    phase = session.phase

    # Optional query param `current=<building_id>`: the card the client was displaying.
    current_hint = request.query_params.get('current', '').strip()

    if phase == 'converged':
        # Reload after the action card: re-serve the card the user is still looking
        # at, so reloading neither swaps the card nor consumes the pool. Checked
        # before the exhaustion guard: the last pool card may still be unswiped.
        hint_card = None
        if (session.action_card_shown
                and current_hint in set(exposed_ids)
                and not session.swipes.filter(canonical_bld_id=current_hint).exists()):
            hint_card = engine.get_building_card(current_hint)  # None if not publishable

        residual = len([pid for pid in pool_ids if pid not in set(exposed_ids)]) if pool_ids else 0
        can_continue = (residual >= 1)

        if residual == 0 and not hint_card:
            # Truly exhausted — terminal state.
            return Response({
                'session_id':      str(session.session_id),
                'project_id':      str(session.project.project_id),
                'session_status':  session.status,
                'next_image':      None,
                'prefetch_image':  None,
                'prefetch_image_2': None,
                'progress':        _progress(session),
                'filter_relaxed':  False,
                'is_analysis_completed': True,
                'can_continue':    False,
            })

        # residual >= 1: mirror the swipe path's converged card-serving logic
        # (swipe_service.py lines 895-913) so resume == live behaviour.
        # Do NOT top up the pool — the live path skips it for converged.
        pool_embeddings = engine.get_pool_embeddings(pool_ids) if pool_ids else {}
        prefetch_card = None
        prefetch_card_2 = None

        if hint_card:
            next_card = hint_card
            prefetch_card, prefetch_card_2 = _v2_lookahead_cards(
                session, like_vectors, pool_ids, exposed_ids, pool_embeddings,
                initial_batch)
        elif not session.action_card_shown:
            # Emit the action card exactly once (emit-once sentinel).
            next_card = _build_action_card()
            session.action_card_shown = True
            session.save(update_fields=['action_card_shown'])
        else:
            # Action card already shown — select the next real card (taste_v2 selector).
            _v2_ctx = session_pool.build_session_ctx(session, like_vectors)
            next_card, next_bid = _v2_next_card(
                session, _v2_ctx, pool_ids, exposed_ids, pool_embeddings,
                initial_batch)

            # Add served card to exposed_ids (sentinel is never added).
            if next_bid and next_bid not in set(exposed_ids):
                exposed_ids = exposed_ids + [next_bid]
                session.exposed_ids = exposed_ids
                session.save(update_fields=['exposed_ids'])

            # Prefetch: one lookahead card for converged-continue
            try:
                if next_bid:
                    prefetch_card, _ = _v2_next_card(
                        session, _v2_ctx, pool_ids, exposed_ids, pool_embeddings,
                        initial_batch)
            except Exception:
                prefetch_card = None

        return Response({
            'session_id':      str(session.session_id),
            'project_id':      str(session.project.project_id),
            'session_status':  session.status,
            'next_image':      next_card,
            'prefetch_image':  prefetch_card,
            'prefetch_image_2': prefetch_card_2,
            'progress':        _progress(session),
            'filter_relaxed':  False,
            'is_analysis_completed': False,
            'can_continue':    can_continue,
        })

    # Recover the "current card" shown to the user.
    # The `current` hint lets the frontend say which card it was actually displaying
    # (via instant-swap buffering). Without the hint we fall back
    # to exposed_ids[-1], which is the backend's last-selected next_image -- this may be
    # 1-2 cards ahead of what the user was looking at, but progress is still preserved.
    # An already swiped card is never re-served (a reload while the swipe POST is
    # in flight sends a stale hint; judging it again would record it twice).
    swiped = set(session.swipes.values_list('canonical_bld_id', flat=True))
    candidates = list(reversed(exposed_ids)) if exposed_ids else initial_batch
    if current_hint in set(exposed_ids) or current_hint in set(pool_ids):
        candidates = [current_hint] + candidates

    current_bid = None
    current_card = None
    for bid in candidates:
        if bid not in swiped:
            current_card = engine.get_building_card(bid)  # None if not publishable
            if current_card:
                current_bid = bid
                break
    # If the current card wasn't in exposed_ids, add it so prefetch excludes it
    if current_bid and current_bid not in set(exposed_ids):
        exposed_ids = exposed_ids + [current_bid]

    pool_embeddings = engine.get_pool_embeddings(pool_ids) if pool_ids else {}

    # Every exposed card is judged: select the next one (persisted, as served).
    if current_card is None and pool_ids:
        ctx = session_pool.build_session_ctx(session, like_vectors)
        seen = exposed_ids + list(swiped - set(exposed_ids))
        current_card, next_bid = _v2_next_card(
            session, ctx, pool_ids, seen, pool_embeddings, initial_batch)
        if current_card:
            exposed_ids = exposed_ids + [next_bid]
            session.exposed_ids = exposed_ids
            session.save(update_fields=['exposed_ids'])

    # Compute prefetch + prefetch_2 using current exposed_ids (already includes current_bid)
    prefetch_card, prefetch_card_2 = _v2_lookahead_cards(
        session, like_vectors, pool_ids, exposed_ids, pool_embeddings, initial_batch)
    return Response({
        'session_id':      str(session.session_id),
        'project_id':      str(session.project.project_id),
        'session_status':  session.status,
        'next_image':      current_card,
        'prefetch_image':  prefetch_card,
        'prefetch_image_2': prefetch_card_2,
        'progress':        _progress(session),
        'filter_relaxed':  False,
        'can_continue':    False,
    })


# ---------------------------------------------------------------------------
# SessionResultView orchestration
# ---------------------------------------------------------------------------

def get_session_result(session):
    """Orchestrate session-result computation. Verbatim from SessionResultView.get."""
    # Liked buildings (batch fetch — cache-aware, preserves order, applies is_publishable gate).
    #
    # BACK-RECOMMEND-7: liked_images is sourced from session.project.liked_ids
    # (the board's like list — the SAME source the persona report uses), not
    # from this session's own SwipeEvent rows. A Discovery -> Taste promotion
    # reuses the draft Project (and its liked_ids), so likes swiped during
    # Discovery have no SwipeEvent row in this session and were previously
    # dropped from the result, disagreeing with the persona report. Falls
    # back to the old session-swipe query if session.project is unset
    # (defensive — should not happen for a real session).
    if session.project is not None:
        liked_ids = _liked_id_only(session.project.liked_ids)
    else:
        liked_ids = list(session.swipes.filter(action='like').values_list('canonical_bld_id', flat=True))
    # Dedupe while preserving stored order (first occurrence wins).
    _seen_liked = set()
    _deduped_liked_ids = []
    for _lid in liked_ids:
        if _lid not in _seen_liked:
            _seen_liked.add(_lid)
            _deduped_liked_ids.append(_lid)
    liked_ids   = _deduped_liked_ids
    liked_cards = engine.get_buildings_by_ids(liked_ids)
    liked_cards = [c for c in liked_cards if c]

    predicted_cards, *_unused = build_predicted_cards(session)

    return Response({
        'session_id':          str(session.session_id),
        'session_status':      session.status,
        'liked_images':        liked_cards,
        'predicted_images':    predicted_cards,
        'predicted_like_count': len(predicted_cards),
        'analysis_report':     session.project.analysis_report,
        'generated_at':        session.created_at.isoformat(),
    })


def build_predicted_cards(session):
    """Compute the session's predicted (recommended) building cards.

    Factored out of get_session_result (FULL-REPORT-UI-1) so the board
    recommendations endpoint reuses the exact MMR / rerank / DPP pipeline.
    Pure read: no DB writes. Returns
    (predicted_cards, cosine_top10, gemini_top10, dpp_top10).
    """
    # Hydrate like_vectors once; reused by all MMR / DPP calls below.
    _hydrated_lv_result = hydrate_like_vectors(session) if session.like_vectors else []

    # Use MMR-diversified results when like_vectors available
    if _hydrated_lv_result:
        predicted_cards = engine.get_top_k_mmr(
            _hydrated_lv_result,
            session.exposed_ids,
            k=RC['top_k_results'],
            round_num=session.current_round,
            multimodal_floor=session.multimodal_floor,
        )
    else:
        predicted_cards = engine.get_top_k_results(
            session.preference_vector,
            session.exposed_ids,
            k=RC['top_k_results'],
        )

    # Topic 04(b) DPP: when flag ON, over-fetch candidates so DPP MAP can actually narrow.
    # Without over-fetch, n == k and DPP's early-return branch fires (no-op).
    # Cosine/Gemini top-10 provenance fields slice the first top_k_results entries
    # of the over-fetched set so their semantics match pre-fix.
    _overfetch_mult = RC.get('dpp_overfetch_multiplier', 3) if RC.get('dpp_topk_enabled', False) else 1
    if _overfetch_mult > 1 and _hydrated_lv_result:
        # Re-fetch with larger k via the MMR branch (already used when like_vectors exist)
        predicted_cards = engine.get_top_k_mmr(
            _hydrated_lv_result,
            session.exposed_ids,
            k=RC['top_k_results'] * _overfetch_mult,
            round_num=session.current_round,
            multimodal_floor=session.multimodal_floor,
        )

    # Capture initial cosine order BEFORE any reorder (needed for RRF composition)
    candidate_ids_cosine_order = [c['canonical_bld_id'] for c in predicted_cards]
    rerank_rank_by_id = None  # populated only when Topic 02 ran with a real reorder

    # IMP-10 sub-task A / Spec v1.7 §11.1: track top-10 sets (returned by build_predicted_cards; no longer persisted).
    # cosine_top10 is always captured here (pre-rerank); other channels only when their flag ran.
    # Sessions created before migration 0013 have None for all three fields (backward-compat).
    # Note: SessionResultView is a GET but writes these fields once per result view.
    # Writes are idempotent (same result on repeated calls) -- no semantic problem.
    _cosine_top10 = candidate_ids_cosine_order[:10]
    _gemini_top10 = None   # populated below only when rerank actually reordered
    _dpp_top10 = None       # populated below only when DPP ran

    # Topic 02: Gemini setwise rerank (session-end, off swipe hot path)
    if RC.get('gemini_rerank_enabled', False) and len(predicted_cards) >= 2:
        # Pass cards in the shape rerank_candidates expects: canonical_bld_id +
        # name (top-level) and metadata.axis_* (as produced by engine._row_to_card).
        candidate_metadata = [
            {
                'canonical_bld_id': c['canonical_bld_id'],
                'name': c.get('name', ''),
                'metadata': c.get('metadata') or {},
            }
            for c in predicted_cards
        ]
        liked_summary = services._liked_summary_for_rerank(session.project.liked_ids)
        new_order = services.rerank_candidates(candidate_metadata, liked_summary)

        # Capture both ranks for potential RRF fusion (Topic 02 ∩ 04 Option α).
        # Sentinel: only set rerank_rank_by_id when rerank produced a real reorder.
        # If rerank returned input order (failure / no-op), DPP falls back to cosine q.
        # IMP-10 fix: _gemini_top10 reflects "Gemini ranked it" regardless of whether
        # order changed -- provenance = "Gemini ran", not "Gemini moved it".
        if new_order and set(new_order) == set(candidate_ids_cosine_order):
            card_by_id = {c['canonical_bld_id']: c for c in predicted_cards}
            _gemini_top10 = new_order[:10]  # IMP-10: store Gemini top-10 for provenance
            if new_order != candidate_ids_cosine_order:
                rerank_rank_by_id = {bid: i + 1 for i, bid in enumerate(new_order)}
            predicted_cards = [card_by_id[bid] for bid in new_order if bid in card_by_id]

    # Topic 04 (b): DPP greedy MAP at session-final top-K (with Option α composition)
    if (RC.get('dpp_topk_enabled', False)
            and len(predicted_cards) >= 2
            and _hydrated_lv_result):
        candidate_ids = [c['canonical_bld_id'] for c in predicted_cards]
        k = min(RC.get('top_k_results', 20), len(candidate_ids))
        card_by_id = {c['canonical_bld_id']: c for c in predicted_cards}

        if rerank_rank_by_id is not None:
            # Option α composition: q = min-max-rescaled RRF fusion
            # (Investigation 07 + Investigation 14 §q derivation)
            cosine_rank_by_id = {bid: i + 1 for i, bid in enumerate(candidate_ids_cosine_order)}
            K_RRF = 60  # Investigation 07 standard k=60
            fused = {
                bid: (1.0 / (K_RRF + cosine_rank_by_id[bid])) + (1.0 / (K_RRF + rerank_rank_by_id[bid]))
                for bid in candidate_ids
                if bid in cosine_rank_by_id and bid in rerank_rank_by_id
            }
            if fused:
                fmin = min(fused.values())
                fmax = max(fused.values())
                if fmax > fmin:
                    q_values = {
                        bid: 0.01 + 0.99 * (fused[bid] - fmin) / (fmax - fmin)
                        for bid in fused
                    }
                else:
                    q_values = {bid: 0.5 for bid in fused}  # all-equal edge case
            else:
                q_values = {}
            dpp_order = engine.compute_dpp_topk(
                predicted_cards, _hydrated_lv_result, k=k, q_override=q_values or None
            )
        else:
            # Standalone Topic 04: q derived from max centroid cosine inside compute_dpp_topk
            dpp_order = engine.compute_dpp_topk(predicted_cards, _hydrated_lv_result, k=k)

        _dpp_top10 = dpp_order[:10]  # IMP-10: store DPP top-10 for provenance
        predicted_cards = [card_by_id[bid] for bid in dpp_order if bid in card_by_id]

    # Guard: ensure predicted_cards is exactly top_k_results items at response time.
    # DPP path already narrows to k; non-DPP over-fetch=1 never grows.
    # Defensive slice handles any edge case where over-fetch candidate leaks through.
    predicted_cards = predicted_cards[:RC.get('top_k_results', 20)]

    return predicted_cards, _cosine_top10, _gemini_top10, _dpp_top10

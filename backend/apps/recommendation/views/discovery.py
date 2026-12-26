"""
views/discovery.py — Discovery tab v3.2 endpoints.

GET  /api/v1/discovery/                    — 10-card chunk (Tier-aware FPS + interleave)
POST /api/v1/discovery/feedback/           — record like/dislike into a draft Project
POST /api/v1/discovery/promote-to-taste/  — promote draft likes into a pre-seeded Taste session

v3.2 changes vs v3.1:
  - Draft boards are per-session timestamped (name = 'discovery_YYMMDD_HHMM').
  - feedback/ accepts optional draft_id; returns draft_id in response.
  - promote-to-taste/ accepts optional draft_id; falls back to most-recent draft.
  - Draft boards are visible on the user's profile (normal boards).
"""
import logging
import re
import time
from datetime import timedelta


from django.conf import settings
from django.core.cache import cache
from django.db import connections as _dj_connections
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ..models import Project, AnalysisSession
from .. import engine
from ..caches import (
    get_or_build_discovery_centroids,
    evict_projects_list,
    evict_user_profile_detail,
    evict_project_detail,
)
from ..services.hydration import cache_embedding
from ..services import promote_prefetch
from ..throttles import PromoteToTasteThrottle
from ..taste_start import session_pool, session_selector, swipe_rules
from ..discovery_feed import (  # noqa: F401
    DISCOVERY_DRAFT_PREFIX,
    create_discovery_draft,  # re-exported; tests patch this name
    get_or_create_recent_discovery_draft,
    get_discovery_draft,
    _tier_from_project_rows,
    build_discovery_chunk,
    _liked_id_only as _draft_liked_id_only,
)
from ._shared import _get_profile, _progress

logger = logging.getLogger('apps.recommendation')

RC = settings.RECOMMENDATION

# Building-ID validation constants
_BLD_ID_MAX_LEN = 20
_BLD_ID_RE = re.compile(r'^bld_\d{6}$')

# Rolling cap for draft liked/disliked lists (prevents unbounded JSON growth).
# _DRAFT_DISLIKE_CAP must be >= discovery_dislike_history_window (30) so the
# rolling centroid window in build_discovery_chunk is unaffected.
_DRAFT_LIKE_CAP = 200
_DRAFT_DISLIKE_CAP = 200


# ── Tier → taste_state label ──────────────────────────────────────────────────

_TIER_TO_TASTE_STATE = {1: 'cold', 2: 'single', 3: 'multi'}


# ── DiscoveryFeedView (v3.2) ──────────────────────────────────────────────────

class DiscoveryFeedView(APIView):
    """
    GET /api/v1/discovery/?buffer=id1,id2,...

    Returns a fresh 10-card chunk built with:
      - 3-Tier ratio (cold 0/10 · single 2/8 · multi 4/6)
      - Greedy FPS diversity within each pool
      - Dislike-zone exclusion (rolling recent-N pass centroid, all projects)
      - Micro-interleave [G,L,G,G,L,G,L,G,G,L] pattern

    Query param `buffer`: comma-separated canonical_bld_ids the client already
    holds in its deck — added to the exclude set so we never re-issue them.

    Response:
      {cards: [...10], tier: 1|2|3, taste_state: 'cold'|'single'|'multi'}

    No cursor/offset pagination — the client calls again with its updated buffer
    to fetch the next chunk.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        profile = _get_profile(request)
        if profile is None:
            return Response(
                {'detail': 'unauthenticated'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        # Parse optional buffer param — validate each id and cap total length.
        buffer_param = request.query_params.get('buffer', '')
        chunk_size = RC.get('discovery_chunk_size', 10)
        _buffer_cap = chunk_size * 3  # =30; ignore anything beyond this

        if buffer_param:
            raw_ids = [bid.strip() for bid in buffer_param.split(',') if bid.strip()]
            # Silently drop any item that doesn't match the canonical bld_id format
            # (mirrors _BLD_ID_RE + _BLD_ID_MAX_LEN used in DiscoveryFeedbackView).
            client_buffer_ids = [
                bid for bid in raw_ids
                if len(bid) <= _BLD_ID_MAX_LEN and _BLD_ID_RE.match(bid)
            ][:_buffer_cap]
        else:
            client_buffer_ids = []

        # ── DISCOVERY-TIMING instrument (temporary diagnostic) ────────────────
        _t_req = time.perf_counter()

        # App-open centroid (lazy cache; in-session fixed — not evicted on likes)
        _t = time.perf_counter()
        centroids = get_or_build_discovery_centroids(profile)
        _ms_centroids = (time.perf_counter() - _t) * 1000

        # DISCOVERY-PERF-1: single fetch of recent-cap boards; derive tier +
        # exclude_set (board part) + dislike list from this one queryset result.
        cap = RC.get('discovery_recent_boards_cap', 10)
        _t = time.perf_counter()
        project_rows = list(
            Project.objects.filter(user=profile, is_temp=False)
            .order_by('-created_at')[:cap]
            .values('name', 'liked_ids', 'disliked_ids')
        )
        _ms_projects = (time.perf_counter() - _t) * 1000

        # Tier — computed from the same rows, no extra query.
        tier_info = _tier_from_project_rows(project_rows)
        tier = tier_info['tier']
        taste_state = _TIER_TO_TASTE_STATE.get(tier, 'cold')

        # Build chunk — pass pre-fetched rows so build_discovery_chunk skips
        # its own project query and the duplicate compute_discovery_tier call.
        _t = time.perf_counter()
        cards = build_discovery_chunk(
            profile, centroids,
            client_buffer_ids=client_buffer_ids,
            chunk_size=chunk_size,
            _project_rows=project_rows,
            _tier_info=tier_info,
        )
        _ms_chunk = (time.perf_counter() - _t) * 1000

        logger.debug(
            'DISCOVERY-TIMING profile=%s tier=%s boards=%s | centroids=%.0fms '
            'projects=%.0fms build_chunk=%.0fms | total=%.0fms',
            profile.id, tier, len(project_rows),
            _ms_centroids, _ms_projects, _ms_chunk,
            (time.perf_counter() - _t_req) * 1000,
        )

        return Response({
            'cards': cards,
            'tier': tier,
            'taste_state': taste_state,
        })


# ── DiscoveryFeedbackView (v3.2) ──────────────────────────────────────────────

class DiscoveryFeedbackView(APIView):
    """
    POST /api/v1/discovery/feedback/

    Record a Discovery swipe action into a draft Project.

    Body:
      {
        "canonical_bld_id": "bld_000123",
        "action": "like" | "dislike"   ("pass" accepted as a deprecated alias),
        "draft_id": "<uuid>"   (optional)
      }

    Draft resolution:
      - draft_id given + resolves to a valid discovery draft → use it.
      - draft_id given but invalid / wrong owner / not a draft → create new draft.
      - draft_id omitted → create new draft.

    "like" → append {id, intensity:1.0} to draft.liked_ids (deduped by id).
    "dislike" → append id to draft.disliked_ids (deduped; preserves order; rolling
             dislike_history for centroid computation).

    Response:
      { "draft_id": "<uuid>", "draft_like_count": N, "draft_dislike_count": N }
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        profile = _get_profile(request)
        if profile is None:
            return Response(
                {'detail': 'unauthenticated'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        bld_id = request.data.get('canonical_bld_id', '')
        action = request.data.get('action', '')
        draft_id = request.data.get('draft_id', None)
        tz_offset_minutes = request.data.get('timezone_offset_minutes', 0)
        try:
            tz_offset_minutes = int(tz_offset_minutes)
        except (TypeError, ValueError):
            tz_offset_minutes = 0
        if not (-840 <= tz_offset_minutes <= 840):
            tz_offset_minutes = 0

        # Validate canonical_bld_id
        if not bld_id or not isinstance(bld_id, str):
            return Response(
                {'detail': 'canonical_bld_id required'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        bld_id = bld_id.strip()
        if not bld_id:
            return Response(
                {'detail': 'canonical_bld_id required'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(bld_id) > _BLD_ID_MAX_LEN:
            return Response(
                {'detail': 'canonical_bld_id too long'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not _BLD_ID_RE.match(bld_id):
            return Response(
                {'detail': 'invalid canonical_bld_id format'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Validate action
        # DEPRECATED alias: remove after 2027-01
        # Legacy 'pass' (old frontend during the Vercel/Railway deploy window)
        # is treated exactly as 'dislike'.
        if action == 'pass':
            action = 'dislike'
        if action not in ('like', 'dislike'):
            return Response(
                {'detail': 'action must be "like" or "dislike"'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Verify building exists and is publishable (raw SQL on buildings DB)
        with _dj_connections['buildings'].cursor() as cur:
            cur.execute(
                'SELECT 1 FROM canonical_v2_buildings'
                ' WHERE canonical_bld_id = %s AND is_publishable = true',
                [bld_id],
            )
            if not cur.fetchone():
                return Response(
                    {'detail': 'building not found'},
                    status=status.HTTP_404_NOT_FOUND,
                )

        # Resolve draft: use given draft_id if valid, otherwise create new board.
        draft = None
        if draft_id:
            draft = get_discovery_draft(profile, draft_id)
        if draft is None:
            # missing OR invalid/malformed draft_id -> graceful new draft (author intent),
            # but enforce the guest board-limit so guests can't bypass the 3-board cap.
            # Count only permanent (is_temp=False) boards — temp boards are in-progress
            # taste sessions, not finalized boards, and must not trigger the gate early.
            # Serialised per profile; reuses a draft created moments ago by a
            # concurrent request (the limit never blocks that reuse).
            draft = get_or_create_recent_discovery_draft(
                profile,
                tz_offset_minutes=tz_offset_minutes,
                guest_board_limit=3,
            )
            if draft is None:
                return Response(
                    {'detail': 'verify_required', 'reason': 'board_limit_reached', 'limit': 3},
                    status=status.HTTP_403_FORBIDDEN,
                )

        HARD_CAP = RC.get('discovery_like_hard_cap', 50)
        # Lock the draft row so concurrent updates to the same draft don't lose
        # each other's likes/passes (read-modify-write).
        with transaction.atomic():
            draft = Project.objects.select_for_update().get(pk=draft.pk)
            if action == 'like':
                liked = list(draft.liked_ids or [])
                existing_ids = {
                    (e if isinstance(e, str) else e.get('id', ''))
                    for e in liked
                }
                # Hard cap: do not record a NEW like once the draft is at the cap.
                # (Re-liking an already-liked id is a no-op and stays allowed.)
                if bld_id not in existing_ids and len(liked) < HARD_CAP:
                    liked.append({'id': bld_id, 'intensity': 1.0})
                draft.liked_ids = liked[-_DRAFT_LIKE_CAP:]
                draft.save(update_fields=['liked_ids', 'updated_at'])
            else:  # dislike
                disliked = list(draft.disliked_ids or [])
                if bld_id not in disliked:
                    disliked.append(bld_id)
                draft.disliked_ids = disliked[-_DRAFT_DISLIKE_CAP:]
                draft.save(update_fields=['disliked_ids', 'updated_at'])

        # Evict caches so the profile reflects the new/updated board in real-time.
        evict_projects_list(profile.id)
        evict_user_profile_detail(profile.user.id)
        evict_project_detail(str(draft.project_id))

        # Promote prefetch: once the draft reaches the promote threshold, precompute
        # the taste-seeded pool in a background thread (never awaited, never raises).
        if action == 'like':
            try:
                _seeds = list(dict.fromkeys(_draft_liked_id_only(list(draft.liked_ids or []))))
                if len(_seeds) >= RC.get('discovery_promote_threshold', 10):
                    _excl = [d for d in _draft_liked_id_only(list(draft.disliked_ids or []))
                             if isinstance(d, str)]
                    promote_prefetch.start_prefetch(profile.id, draft.project_id, _seeds, _excl)
            except Exception as exc:
                logger.warning('promote-prefetch: trigger failed (%s)', exc)

        like_cap_reached = len(draft.liked_ids or []) >= HARD_CAP
        return Response({
            'draft_id': str(draft.project_id),
            'draft_like_count': len(draft.liked_ids or []),
            'draft_dislike_count': len(draft.disliked_ids or []),
            'like_cap_reached': like_cap_reached,
        })


# ── DiscoveryPromoteView (v3.2) ───────────────────────────────────────────────

# A promote repeated within this window, before any swipe, is a client retry.
_PROMOTE_RETRY_SECONDS = 60


def _recent_promoted_session(profile, draft, seed_ids):
    """The untouched session a promote of these seeds just created, else None."""
    recent = (
        AnalysisSession.objects
        .filter(
            user=profile, project=draft, status='active',
            phase__in=('exploring', 'analyzing'),
            created_at__gte=timezone.now() - timedelta(seconds=_PROMOTE_RETRY_SECONDS),
        )
        .select_related('project')
        .order_by('-created_at')
    )
    disliked = set(_draft_liked_id_only(list(draft.disliked_ids or [])))
    for session in recent:
        if (session.original_seed_ids == seed_ids
                # the pool was built without the dislikes: one in it is newer than the session
                and disliked.isdisjoint(set(session.pool_ids or []) - set(seed_ids))
                # only promote writes round_offset = seeded likes; unchanged = no swipe
                and (session.original_filters or {}).get('round_offset') == session.current_round
                and not session.swipes.exists()):
            return session
    return None


def _existing_session_response(request, session):
    """The promote response for a retry, rebuilt from the stored session."""
    from ..services import session_service  # local: session_service imports views
    response = session_service.get_session_state(request, session)
    response.status_code = status.HTTP_201_CREATED
    response.data['filter_relaxed'] = session.current_pool_tier > 1   # as first answered
    logger.info('Discovery promote-to-taste: retry, reusing session=%s', session.session_id)
    return response


def _resolve_promote_draft(profile, draft_id):
    """The named draft, else this user's most-recently updated one, else None."""
    draft = None
    if draft_id:
        draft = get_discovery_draft(profile, draft_id)

    if draft is None:
        # Fall back to the most-recently updated draft board for this user.
        draft = (
            Project.objects
            .filter(user=profile, name__startswith=DISCOVERY_DRAFT_PREFIX)
            .order_by('-updated_at')
            .first()
        )
    return draft


def _promote_seed_ids(draft):
    """ALL draft likes (the promote threshold is a minimum gate, not a cap).

    Deduped preserving order so identical building ids are not double-counted.
    """
    all_liked = list(draft.liked_ids or []) if draft else []
    return list(dict.fromkeys(_draft_liked_id_only(all_liked)))


def _fetch_promote_embeddings(draft, seed_ids):
    """Seed and dislike-window embeddings in ONE round-trip: (embeddings, dislike ids)."""
    dis_window = int(RC['taste_v2_dislike_window'])
    dis_ids = [d for d in _draft_liked_id_only(list(draft.disliked_ids or []))
               if isinstance(d, str)][-dis_window:] if dis_window > 0 else []
    return engine.get_pool_embeddings(list(dict.fromkeys(seed_ids + dis_ids))), dis_ids


def _seed_vectors(seed_ids, embeddings):
    """Return (like_vectors, session_like_vectors, pref_vector) from seed embeddings.

    All seeds use round=0 so they share identical recency weight — no decay
    gradient is introduced across the contemporaneous Discovery batch.

    Two parallel lists:
      like_vectors         — old shape {embedding, round} for local MMR computation.
      session_like_vectors — new shape {id, round} written to the session row.
    Embeddings are cached at build time so hydration on first swipe always hits.
    """
    like_vectors = []
    session_like_vectors = []
    pref_vector = []
    for bid in seed_ids:
        emb = embeddings.get(bid)
        if emb is None:
            continue
        emb_list = emb.tolist() if hasattr(emb, 'tolist') else list(emb)
        like_vectors.append({'embedding': emb_list, 'round': 0})
        session_like_vectors.append({'id': bid, 'round': 0})
        cache_embedding(bid, emb_list)   # populate Django cache immediately
        pref_vector = engine.update_preference_vector(pref_vector, emb_list, 'like')
    return like_vectors, session_like_vectors, pref_vector


def _build_promote_pool(profile, draft, seed_ids, pref_vector):
    """Return (pool_ids, pool_tier); pool_ids is empty when nothing matches.

    With a preference vector: HNSW nearest neighbours of the Discovery taste
    vector, MMR-diversified (engine.create_taste_seeded_pool).
    NOTE: create_pool_with_relaxation({}, [], seeds, v_initial=...) does NOT do
    this — with empty filters and hyde_vinitial_enabled=False it returns a
    uniformly random pool before seed injection, ignoring both v_initial and the
    seeds. It is kept only as the fallback (no preference vector, or the HNSW
    query failed).
    """
    pool_ids, current_pool_tier = [], 1
    if pref_vector:
        disliked_raw = _draft_liked_id_only(list(draft.disliked_ids or []))
        exclude = [d for d in disliked_raw if isinstance(d, str)]
        try:
            pool_ids, _ = promote_prefetch.get_pool(
                profile.id, draft.project_id, seed_ids, pref_vector, exclude,
            )
        except Exception as exc:
            logger.warning('promote-to-taste: HNSW seeded pool failed, falling back (%s)', exc)
            pool_ids = []
    if not pool_ids:
        pool_ids, _, current_pool_tier = engine.create_pool_with_relaxation(
            {}, [], seed_ids,
            v_initial=pref_vector if pref_vector else None,
        )
    return pool_ids, current_pool_tier


def _choose_first_cards(pool_ids, pool_scores, seed_ids, like_vectors, dislike_embeddings,
                        session_floor, seeded_count):
    """Return (exposed_ids, served ids) via the taste_v2 selector."""
    pool_embeddings = engine.get_pool_embeddings(pool_ids)

    # Seed likes count as already-exposed; exclude them from pool serving
    exposed_ids = [bid for bid in seed_ids if bid in set(pool_ids)]

    ctx = session_selector.build_ctx(
        pool_scores, [], like_vectors, dislike_embeddings,
        [], session_floor, seeded_count,
    )
    # 3 cards for the response (next + 2 prefetch) + 2 for the first swipe's cache.
    served = []
    temp_exposed = list(exposed_ids)
    for _ in range(5):
        bid, _kind = session_selector.select_next(
            pool_ids, temp_exposed, pool_embeddings, [], ctx)
        if not bid:
            break
        served.append(bid)
        temp_exposed.append(bid)
    if not served:
        non_exposed = [bid for bid in pool_ids if bid not in set(exposed_ids)]
        served = non_exposed[:1] if non_exposed else pool_ids[:1]
    return exposed_ids, served


def _save_promoted_session(profile, draft, seed_ids, *, seeded_count, pref_vector, phase, pool_ids,
                           pool_scores, exposed_ids, like_vectors, current_pool_tier, multimodal_floor):
    """Return (new session, None), or (None, the session a parallel request made).

    The session goes on the draft Project, so the user ends up with ONE board
    holding both the Discovery likes and the new Taste session.
    """
    # taste_v2 marker. round_offset = seeded likes: convergence's minimum-swipe
    # floor counts only swipes made in THIS session (current_round starts at seeded_count).
    original_filters = {
        session_pool.SELECTOR_KEY: session_pool.SELECTOR_V2,
        'taste_tags': [],
        'round_offset': seeded_count,
    }

    with transaction.atomic():
        # Serialise promotes of one draft, then look again: a parallel
        # request may have inserted its session while we computed.
        Project.objects.select_for_update().get(pk=draft.pk)
        existing = _recent_promoted_session(profile, draft, seed_ids)
        if existing is not None:
            return None, existing
        session = AnalysisSession.objects.create(
            user=profile,
            project=draft,
            phase=phase,
            pool_ids=pool_ids,
            pool_scores=pool_scores,
            current_round=seeded_count,
            preference_vector=pref_vector if pref_vector else [],
            exposed_ids=exposed_ids,
            initial_batch=[],   # no fixed start cards: the selector goes straight to match/check
            like_vectors=like_vectors,
            convergence_history=[],
            previous_pref_vector=[],
            original_filters=original_filters,
            original_filter_priority=[],
            original_seed_ids=list(seed_ids),
            current_pool_tier=current_pool_tier,
            v_initial=pref_vector if pref_vector else None,
            original_q_text=None,
            multimodal_floor=multimodal_floor,
        )
    return session, None


def _evict_and_seed_prefetch(profile, project, session, seeded_count, served):
    """Cache upkeep for a new promoted session (mirrors session_service.create_session)."""
    evict_projects_list(profile.id)           # keyed by UserProfile.pk
    evict_user_profile_detail(profile.user.id)  # keyed by User.pk (Django auth user)
    evict_project_detail(str(project.project_id))

    # Seed prefetch cache for first swipe (mirrors session_service F4).
    # Promoted sessions start at current_round=seeded_count, so the first
    # swipe's consumer reads prefetch:{sid}:{seeded_count + 1} (saved_current_round
    # = current_round AFTER the first-swipe increment). Seed that exact key —
    # not :1 — or the first Taste swipe always misses the seeded cache.
    pf_seed = {
        'prefetch_card_id': served[2] if len(served) > 2 else None,
        'prefetch_card_2_id': served[3] if len(served) > 3 else None,
    }
    cache.set(
        f'prefetch:{session.session_id}:{seeded_count + 1}',
        pf_seed,
        timeout=RC.get('async_prefetch_cache_timeout_seconds', 60),
    )


class DiscoveryPromoteView(APIView):
    """
    POST /api/v1/discovery/promote-to-taste/

    Promote a Discovery draft board's likes into a pre-seeded Taste
    AnalysisSession so the K-Means/MMR engine starts already warm.

    Body:
      { "draft_id": "<uuid>"  (optional) }

    Draft resolution:
      - draft_id given + resolves to a valid discovery draft → use it.
      - draft_id omitted or invalid → use the most-recent draft board
        (name startswith 'discovery_', ordered by updated_at desc).
      - No draft exists, or fewer than discovery_promote_threshold (10)
        likes → 400 not_enough_likes.

    Takes ALL liked building ids from the resolved draft (10 is now the
    minimum required, not a cap), fetches their embeddings, and creates a new
    Project + AnalysisSession with:
      - like_vectors pre-seeded from ALL draft likes, each injected at round=0
        (equal recency weight — no decay gradient across the Discovery batch)
      - preference_vector folded from each seed embedding
      - phase = 'analyzing' when seed count >= taste_v2_analyzing_min_likes, else 'exploring'
      - taste_v2 session: original_filters = {selector, taste_tags: [], round_offset: seeded_count},
        initial_batch = [] (the selector goes straight to match/check; no tags => pure
        like-embedding relevance + dislike penalty + check cards)
      - multimodal_floor = RC['k_clusters'] so K-Means multi-centroid runs immediately
      - pool built via engine.create_taste_seeded_pool: HNSW neighbours of the
        preference vector (excluding the draft's passes), MMR-diversified; liked
        seeds injected at score 1.1. Fallback = create_pool_with_relaxation.
      - exposed_ids = seed liked ids (already seen in Discovery)
      - first cards selected via session_selector.select_next (exposed = seed ids)

    Response shape matches POST /api/v1/analysis/sessions/ so the frontend's
    existing applySessionResponse works unchanged:
      { session_id, project_id, session_status,
        next_image, prefetch_image, prefetch_image_2,
        progress, filter_relaxed }

    Retry: the same promote repeated within 60 s, before any swipe, returns the
    session already created (same shape and 201) instead of a second one.

    Errors:
      400 { detail: 'not_enough_likes' } — fewer than 10 draft likes
      403 { detail: 'verify_required', reason: 'board_limit_reached' }
          — guest at the 3-board cap
      429 — more than 20 promotes per minute (PromoteToTasteThrottle)
    """
    permission_classes = [IsAuthenticated]
    throttle_classes = [PromoteToTasteThrottle]

    def post(self, request):
        profile = _get_profile(request)
        if profile is None:
            return Response(
                {'detail': 'unauthenticated'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        draft = _resolve_promote_draft(profile, request.data.get('draft_id', None))
        promote_threshold = RC.get('discovery_promote_threshold', 10)
        multimodal_floor = RC.get('k_clusters', 2)   # need >= k points to form k centroids
        seed_ids = _promote_seed_ids(draft)
        # Also guarantees a draft below: no draft means no seeds.
        if len(seed_ids) < promote_threshold:
            return Response(
                {'detail': 'not_enough_likes'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Guest board-limit gate: promote REUSES the existing draft Project
        # (no net +1 board) — but still check the cap because a guest could
        # reach promote with exactly 3 boards already (the draft being one of
        # them) and we must not allow creation of a new AnalysisSession on a
        # board that would cause confusion.  Count only permanent boards
        # (is_temp=False) — temp boards are in-progress taste sessions that have
        # not yet been finalized; they should not trigger the gate here.
        if profile.is_guest and Project.objects.filter(user=profile, is_temp=False).count() >= 3:
            return Response(
                {'detail': 'verify_required', 'reason': 'board_limit_reached', 'limit': 3},
                status=status.HTTP_403_FORBIDDEN,
            )

        # A retry (client timed out, server finished) skips all computation.
        existing = _recent_promoted_session(profile, draft, seed_ids)
        if existing is not None:
            return _existing_session_response(request, existing)

        embeddings, dis_ids = _fetch_promote_embeddings(draft, seed_ids)
        like_vectors, session_like_vectors, pref_vector = _seed_vectors(seed_ids, embeddings)

        # Determine phase based on how many seeds were successfully embedded.
        # session_floor activates multi-centroid K-Means immediately for analyzing sessions.
        seeded_count = len(like_vectors)
        phase = 'analyzing' if swipe_rules.should_enter_analyzing(seeded_count) else 'exploring'
        session_floor = multimodal_floor if phase == 'analyzing' else None

        pool_ids, current_pool_tier = _build_promote_pool(profile, draft, seed_ids, pref_vector)
        if not pool_ids:
            return Response(
                {'detail': 'No buildings match your criteria'},
                status=status.HTTP_404_NOT_FOUND,
            )

        # No tags -> every tag score is 0 (w_want = 0 => w_tag = 0): the selector ranks
        # by like-embedding relevance + dislike penalty, with check cards mixed in.
        # Scores from the seeded pool are on another scale -> zeros.
        pool_scores = {bid: 0.0 for bid in pool_ids}
        exposed_ids, served = _choose_first_cards(
            pool_ids, pool_scores, seed_ids, like_vectors,
            [embeddings[d] for d in dis_ids if d in embeddings],
            session_floor, seeded_count,
        )

        # First 3 cards for next_image + prefetch
        cards = engine.get_buildings_by_ids(served[:3])
        first_card = cards[0] if len(cards) > 0 else None
        prefetch_card = cards[1] if len(cards) > 1 else None
        prefetch_card_2 = cards[2] if len(cards) > 2 else None

        session, existing = _save_promoted_session(
            profile, draft, seed_ids,
            seeded_count=seeded_count,
            pref_vector=pref_vector,
            phase=phase,
            pool_ids=pool_ids,
            pool_scores=pool_scores,
            exposed_ids=exposed_ids + served[:1],
            like_vectors=session_like_vectors,
            current_pool_tier=current_pool_tier,
            multimodal_floor=session_floor,
        )
        if existing is not None:
            return _existing_session_response(request, existing)

        _evict_and_seed_prefetch(profile, draft, session, seeded_count, served)

        logger.info(
            'Discovery promote-to-taste: session=%s profile=%s seeds=%d phase=%s pool=%d',
            session.session_id, profile.id, seeded_count, phase, len(pool_ids),
        )

        return Response({
            'session_id': str(session.session_id),
            'project_id': str(draft.project_id),
            'session_status': session.status,
            'next_image': first_card,
            'prefetch_image': prefetch_card,
            'prefetch_image_2': prefetch_card_2,
            'progress': _progress(session),
            'filter_relaxed': current_pool_tier > 1,
        }, status=status.HTTP_201_CREATED)

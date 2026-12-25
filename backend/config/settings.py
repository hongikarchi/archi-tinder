import os
import sys
from pathlib import Path
from dotenv import load_dotenv
from datetime import timedelta

BASE_DIR = Path(__file__).resolve().parent.parent
# Guard: skip .env load under pytest — DB config comes from conftest setdefaults
# (plain pytest / local), inline env vars (make test-local), or the CI job env.
# Loading the real .env would overwrite those placeholders and connect to the
# real Neon DB, leaking the password in connection-DSN tracebacks (488 errors).
if 'pytest' not in sys.modules:
    load_dotenv(BASE_DIR / '.env')

SECRET_KEY = os.environ['DJANGO_SECRET_KEY']
DEBUG = os.getenv('DJANGO_DEBUG', 'False') == 'True'
ALLOWED_HOSTS = os.getenv('ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # Third-party
    'rest_framework',
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist',
    'corsheaders',
    # Local
    'apps.accounts',
    'apps.recommendation',
    'apps.profiles',
    'apps.social',
    'apps.contests',
    'apps.notifications',
    'apps.works',
    'apps.messaging',
    'apps.admin_dashboard',
    'apps.feedback',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    # Right after CORS so `total` covers every other middleware. /api/ only; fail-open.
    'config.middleware.ServerTimingMiddleware',
    # PERF-MISC-1: gzip JSON >= 1 KB (never SSE / streaming / /api/v1/auth/*). Listed
    # AFTER ServerTiming (its `total` covers compression) and BEFORE Common/Security
    # so it compresses last on the way out (Django docs: gzip near the top).
    'config.middleware.ApiGZipMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# -- Database --------------------------------------------------------------
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'HOST':     os.environ['DB_HOST'],
        'PORT':     os.getenv('DB_PORT', '5432'),
        'NAME':     os.environ['DB_NAME'],
        'USER':     os.environ['DB_USER'],
        'PASSWORD': os.environ['DB_PASSWORD'],
        # CONN_MAX_AGE / CONN_HEALTH_CHECKS / OPTIONS['pool'] are applied by
        # _apply_db_pooling() below (pool vs persistent-connection modes).
        'TIME_ZONE': None,  # explicit so settings_dict["TIME_ZONE"] never raises on reconnect
        'OPTIONS': {
            'sslmode': os.getenv('DB_SSLMODE', 'require'),
        },
    },
    # Building reference data — Make-DB-owned, read-only. Separate Neon DB.
    # BUILDINGS_DB_* are required: a missing var fails loud at import rather
    # than silently routing building queries to the app DB (which has no
    # canonical_v2_buildings table). MakeWebRouter blocks migrate on this alias.
    'buildings': {
        'ENGINE': 'django.db.backends.postgresql',
        'HOST':     os.environ['BUILDINGS_DB_HOST'],
        'PORT':     os.getenv('BUILDINGS_DB_PORT', '5432'),
        'NAME':     os.environ['BUILDINGS_DB_NAME'],
        'USER':     os.environ['BUILDINGS_DB_USER'],
        'PASSWORD': os.environ['BUILDINGS_DB_PASSWORD'],
        # Connection reuse for this alias is configured by _apply_db_pooling() below
        # (INFRA-PY-2: psycopg 3 pool by default; PERF-CONN-1 persistent connections
        # as the DB_POOL_ENABLED=false fallback). The HNSW startup option below is
        # applied once per physical connect, so pooled/reused connections keep it.
        'TIME_ZONE': None,  # explicit so settings_dict["TIME_ZONE"] never raises on reconnect
        'OPTIONS': {
            'sslmode': os.getenv('BUILDINGS_DB_SSLMODE', 'require'),
        },
    },
}

# pgvector >= 0.8 iterative HNSW scan for the 'buildings' alias ONLY. Without it,
# `WHERE is_publishable AND id NOT IN (...) ORDER BY embedding <=> v LIMIT k`
# only sees the first hnsw.ef_search (40) index candidates BEFORE the filters
# run and can return fewer than k rows. strict_order keeps exact distance order
# and scans on until LIMIT is met (bounded by hnsw.max_scan_tuples, default
# 20000). Set as a libpq startup option => zero extra round trips per query.
# Postgres accepts dotted custom-GUC placeholders at startup even before the
# extension is loaded. Caveat: PgBouncer transaction pooling (the Neon pooler
# endpoint) may reject or ignore startup options -- keep BUILDINGS_DB_HOST on the direct
# endpoint (see docs/database-schema.md). PostgreSQL engines only.
_HNSW_STARTUP_OPTION = '-c hnsw.iterative_scan=strict_order'
if DATABASES['buildings']['ENGINE'].endswith('postgresql'):
    _bldg_options = DATABASES['buildings'].setdefault('OPTIONS', {})
    _existing_pg_options = _bldg_options.get('options', '').strip()
    if _HNSW_STARTUP_OPTION not in _existing_pg_options:
        _bldg_options['options'] = f'{_existing_pg_options} {_HNSW_STARTUP_OPTION}'.strip()

# -- Connection pooling (INFRA-PY-2) ---------------------------------------
# Driver is psycopg 3. Django's built-in psycopg pool (OPTIONS['pool'], needs
# `psycopg[pool]`) replaces PERF-CONN-1's per-thread persistent connections:
# a request/background thread checks a connection out of the per-process pool on
# first DB use and Django returns it at request end (CONN_MAX_AGE = 0) or on
# `connections.close_all()` in a background thread's `finally`. Each gunicorn
# worker owns one pool per alias, so the DB-side cap is
# workers x DB_POOL_MAX_SIZE x aliases (3 x 12 x 2 = 72 << Neon's 901; see
# railway.toml). Django REQUIRES CONN_MAX_AGE == 0 when a pool is configured.
#
# Ops rollback WITHOUT a code deploy: set DB_POOL_ENABLED=false on Railway ->
# both aliases fall back to PERF-CONN-1 persistent connections
# (CONN_MAX_AGE=600). CONN_HEALTH_CHECKS stays on in both modes: with a pool it
# becomes ConnectionPool.check_connection on checkout; without, Django's
# per-request SELECT 1.
# Pool tuning knobs (all optional): DB_POOL_MIN_SIZE (1), DB_POOL_MAX_SIZE (12),
# DB_POOL_TIMEOUT seconds to wait for a free connection (10).


def _env_int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


# PERF-MISC-1: per-worker pre-warm (gunicorn.conf.py post_worker_init ->
# apps/recommendation/prewarm.py). Env PREWARM_ENABLED=false disables it; always off
# under pytest. Not an AppConfig hook, so manage.py / collectstatic never trigger it.
PREWARM_ENABLED = (
    os.getenv('PREWARM_ENABLED', 'true').strip().lower() not in ('0', 'false', 'no', 'off')
    and 'pytest' not in sys.modules
)

DB_POOL_ENABLED = os.getenv('DB_POOL_ENABLED', 'true').strip().lower() not in ('0', 'false', 'no', 'off')
DB_POOL_OPTIONS = {
    'min_size': _env_int('DB_POOL_MIN_SIZE', 1),
    'max_size': _env_int('DB_POOL_MAX_SIZE', 12),
    'timeout': _env_int('DB_POOL_TIMEOUT', 10),
}


def _apply_db_pooling(databases, pool_enabled, pool_options):
    """Set connection-reuse settings on every PostgreSQL alias (mutates in place).

    Non-PostgreSQL aliases (the SQLite test override) are left untouched: they
    have no pool option and SQLite ignores CONN_MAX_AGE semantics we rely on.
    """
    for cfg in databases.values():
        if not cfg['ENGINE'].endswith('postgresql'):
            continue
        cfg['CONN_HEALTH_CHECKS'] = True
        if pool_enabled:
            cfg['CONN_MAX_AGE'] = 0  # Django: pooling doesn't support persistent connections
            cfg.setdefault('OPTIONS', {})['pool'] = dict(pool_options)
        else:
            cfg['CONN_MAX_AGE'] = 600  # PERF-CONN-1 fallback: one persistent conn per thread
            cfg.setdefault('OPTIONS', {}).pop('pool', None)


_apply_db_pooling(DATABASES, DB_POOL_ENABLED, DB_POOL_OPTIONS)

DATABASE_ROUTERS = ['config.db_router.MakeWebRouter']

# -- Auth ------------------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# -- REST Framework --------------------------------------------------------
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'apps.accounts.authentication.CachedJWTAuthentication',
    ),
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
    'DEFAULT_THROTTLE_RATES': {
        # Scoped throttle for the anonymous image-load telemetry beacon.
        # Budget: ~1-2 images/card × 30 swipes/min = 60-90 events/min; 120/min is a safe cap.
        'image_load_telemetry': '120/min',
        # React/unreact write throttle — prevents bulk-reaction abuse (SOC2).
        'reaction_write': '60/min',
        # Social board feed: one feed call per page (infinite scroll) ...
        'people_feed': '60/min',
        # ... plus one lazy report-image call per card (<=30 per page), so a
        # few fast pages stay under the cap while a scraper loop is bounded.
        'people_board_image': '180/min',
        # BACK-CONTEST-2: contest interest toggle.
        'contest_interest': '60/min',
        # NOTE (BACK-THROTTLE-2): entries below whose throttle CLASS also sets a
        # `rate` attr are registry/documentation only — DRF's SimpleRateThrottle
        # reads DEFAULT_THROTTLE_RATES solely when the class omits `rate`, so the
        # class attr is the effective value. Convention: code-pinned rates.
        # Guest auth throttles.
        'guest_login': '3/min',
        'guest_promote': '5/min',
        # AUTH-LOGIN-1: handle+password auth + email-link throttles.
        'register': '10/min',
        'password_login': '10/min',
        'link_email': '5/min',
        # AUTH-CRITICAL: set/change-password brute-force guard (current_password check).
        'set_password': '5/min',
        # FRONT-AVATAR-1: avatar upload is expensive (Pillow + R2 PUT); tight rate.
        'avatar_upload': '10/min',
        # HIGH-THROTTLE-1: LLM-endpoint throttles (audit 2026-07-17) — provider-
        # agnostic; parse path serves settings.LLM_PROVIDER (openai in prod, #290),
        # report/image are Gemini-pinned. Effective values = class attrs in
        # apps/recommendation/throttles.py (see NOTE above).
        'llm_search':       '10/min',
        # Daily cap on paid JEV taste recognitions (registry; effective value = class attr).
        'taste_recognize_day': '200/day',
        'project_recommendations': '30/min',
        'report_generate':  '10/hour',
        'report_image':     '5/hour',
        # Discovery promote-to-taste (registry; effective value = class attr).
        'promote_to_taste': '20/min',
        # MESSAGING (FULL-MESSAGING-1): registry only — effective values are class attrs
        # in apps/messaging/throttling.py (code-pinned).
        'conversation_open': '60/day',
        'message_send':    '30/min',
        'message_read':    '120/min',
        'report':          '10/hour',
        # SNS-FOLLOW-1: follow / unfollow writes (registry; effective value = class attr
        # in apps/social/throttling.py).
        'follow':          '200/day',
        'follow_status':   '60/min',
        # ADMIN-DASH-1: admitted admin-dashboard calls (registry; effective value = class attr
        # in apps/admin_dashboard/throttling.py).
        'admin': '120/min',
        # TASTE-FEEDBACK-1: card/query report writes (registry; effective value = class attr
        # in apps/feedback/throttling.py).
        'feedback': '30/min',
        # Global fallback rates (applied to views that reference these scopes directly).
        'anon': '60/min',
        'user': '300/min',
    },
}

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME':  timedelta(hours=1),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=30),
    'ROTATE_REFRESH_TOKENS':  True,
    'BLACKLIST_AFTER_ROTATION': True,
    # FULL-LOGIN-REDESIGN-1: add is_guest claim to all tokens issued via
    # the standard obtain-pair endpoint (guest + promote endpoints inject
    # the claim directly via RefreshToken.for_user path).
    'TOKEN_OBTAIN_SERIALIZER':
        'apps.accounts.jwt_serializers.CustomTokenObtainPairSerializer',
}

# -- CORS ------------------------------------------------------------------
CORS_ALLOWED_ORIGINS = os.getenv('CORS_ALLOWED_ORIGINS', 'http://localhost:5173,http://localhost:5174').split(',')
CORS_ALLOW_CREDENTIALS = True
# Let browser JS read the Server-Timing header (ServerTimingMiddleware) on cross-origin calls.
CORS_EXPOSE_HEADERS = ['server-timing']

# -- Cache (required for DRF throttling, IMP-5 Gemini context-cache, IMP-8 async prefetch) --
# INFRA-REDIS-1 (2026-05-26): Redis is the prod cache backend so PR 3 (BACK-AUTH-1 JWT user-row cache)
# and PR 4 (PERF-PREFETCH-CHAIN async consume) work across Railway's multi-worker
# Gunicorn (LocMemCache is per-process; bg thread in worker A -> next swipe in worker B
# would always miss). Local dev keeps LocMemCache when REDIS_URL is unset, so devs do
# not need to run a Redis daemon to spin up backend.
# IMP-8 (v1.6 §11.1): async prefetch background thread writes to default cache.
# IMP-5 (v1.5 §11.1): Gemini context-cache resource name stored in default cache.


def _check_async_prefetch_safety(debug: bool, async_prefetch_enabled: bool, redis_url: str) -> None:
    """Cache safety guard (INFRA-REDIS-1 follow-up, 2026-05-26 Codex retest).

    In production (DEBUG=False), if async prefetch is enabled, REDIS_URL MUST be
    set. LocMemCache is per-process; the async prefetch thread writes to worker
    A's cache and the next-swipe consumer in worker B reads its own empty cache.
    The chain silently degrades to zero benefit + wasted thread cost. Fail loud at
    startup instead so ops sees the misconfiguration immediately.

    Extracted as a module-level helper so unit tests can call it directly without
    monkeypatching os.environ or reloading the module (same pattern as
    _build_caches_dict).
    """
    if not debug and async_prefetch_enabled and not redis_url.strip():
        from django.core.exceptions import ImproperlyConfigured
        raise ImproperlyConfigured(
            "async_prefetch_enabled=True in prod requires REDIS_URL. Set it on the "
            "Railway service to ${{Redis.REDIS_URL}}, or disable async prefetch in "
            "RECOMMENDATION['async_prefetch_enabled']."
        )


def _build_caches_dict(redis_url: str) -> dict:
    """Return a CACHES dict for the given redis_url (empty string -> LocMemCache).

    Extracted as a module-level helper so unit tests can call it directly
    without monkeypatching os.environ or reloading the module.
    Connection failures with a configured Redis URL are NOT swallowed -- ops
    team should see them loudly rather than silently falling back to
    LocMemCache, which would cause multi-worker cache incoherence in prod.
    """
    if redis_url:
        return {
            'default': {
                'BACKEND': 'django_redis.cache.RedisCache',
                'LOCATION': redis_url,
                'OPTIONS': {
                    'CLIENT_CLASS': 'django_redis.client.DefaultClient',
                    # Sensible default timeout; matches the implicit 300s default Django
                    # cache TTL -- explicit so reviewers see it.
                    'SOCKET_CONNECT_TIMEOUT': 3,
                    'SOCKET_TIMEOUT': 3,
                },
                # Optional key prefix protects against accidentally sharing keys with
                # another app using the same Redis instance.
                'KEY_PREFIX': 'makeweb',
            }
        }
    return {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            # Default MAX_ENTRIES=300 thrashes with ~150-card pools per session;
            # bump to 2000 (~13 concurrent sessions x 150 building-card payloads).
            'OPTIONS': {'MAX_ENTRIES': 2000},
        }
    }


CACHES = _build_caches_dict(os.getenv('REDIS_URL', '').strip())

# -- Internationalization --------------------------------------------------
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

# -- Static files ----------------------------------------------------------
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STORAGES = {
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# -- Media (user uploads — avatars) ----------------------------------------
# MEDIA_ROOT: local filesystem write target (dev + CI filesystem fallback).
# In prod the R2 branch in apps/accounts/storage.py is active and Django never
# serves from MEDIA_ROOT; the debug-only media-serve in config/urls.py is a no-op.
MEDIA_URL  = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# -- Avatar upload settings ------------------------------------------------
# FRONT-AVATAR-1: R2 env vars — all optional; when ALL four are set the upload
# goes to Cloudflare R2. When any is missing, falls back to local filesystem.
R2_ENDPOINT_URL      = os.getenv('R2_ENDPOINT_URL', '')
R2_ACCESS_KEY_ID     = os.getenv('R2_ACCESS_KEY_ID', '')
R2_SECRET_ACCESS_KEY = os.getenv('R2_SECRET_ACCESS_KEY', '')
R2_REGION            = os.getenv('R2_REGION', 'auto')  # 'auto' = Cloudflare R2; AWS S3 needs its region name
R2_AVATAR_BUCKET     = os.getenv('R2_AVATAR_BUCKET', '')
AVATAR_PUBLIC_BASE_URL = os.getenv('AVATAR_PUBLIC_BASE_URL', '')
R2_WORKS_BUCKET      = os.getenv('R2_WORKS_BUCKET', '')
WORKS_PUBLIC_BASE_URL = os.getenv('WORKS_PUBLIC_BASE_URL', '')
WORKS_R2_ENABLED = all([R2_ENDPOINT_URL, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_WORKS_BUCKET])

# True only when all four R2 vars are set (non-empty).
AVATAR_R2_ENABLED = all([
    R2_ENDPOINT_URL,
    R2_ACCESS_KEY_ID,
    R2_SECRET_ACCESS_KEY,
    R2_AVATAR_BUCKET,
])

# Hard limits — not magic numbers in the view.
AVATAR_MAX_BYTES      = 5 * 1024 * 1024   # 5 MB
AVATAR_MAX_PIXELS     = 25_000_000         # decompression-bomb dimension guard (5000x5000 — ample for any avatar source)
AVATAR_OUTPUT_EDGE    = 512                 # square output side in pixels

# -- Recommendation algorithm constants ------------------------------------
RECOMMENDATION = {
    'bounded_pool_target': 150,      # N: session card pool size (taste_v2: tag-ranked pool page size)
    # Taste-start tag matching: fixed per-axis weights for ranking buildings by recognised tags.
    # score = sum(weight of matched want tags) - factor * sum(weight of matched exclude tags).
    'taste_tag_weights': {
        'use': 3, 'country': 3, 'material': 2, 'style': 2, 'year': 2, 'built': 2,
        'element': 2, 'atmosphere': 1, 'color': 1,
    },
    'taste_exclude_penalty_factor': 1.0,  # exclude tag = penalty (factor x axis weight), never a hard filter
    # taste_v2 -- Taste-start redesign (docs/decisions/2026-10-11-taste-start-redesign.md §5/§8)
    'taste_v2_check_share_one_like': 0.5,       # check-card share with exactly 1 like
    'taste_v2_check_share_consistent': 0.25,    # >=2 likes, mutually similar (3:1 match:check)
    'taste_v2_check_share_inconsistent': 0.5,   # >=2 likes, dissimilar (1:1)
    'taste_v2_consistency_window': 4,           # last N likes used for the consistency test
    'taste_v2_consistent_min_cos': 0.6,         # mean pairwise cosine >= this = consistent
    'taste_v2_skip_streak': 3,                  # trailing skips -> check share >= 0.5
    'taste_v2_skip_streak_hard': 5,             # trailing skips -> all check cards
    'taste_v2_like_saturation': 6,              # likes at which the tag weight bottoms out
    'taste_v2_tag_weight_end': 0.3,             # tag weight at saturation (never 0)
    'taste_v2_dislike_penalty': 0.3,            # penalty x max cosine to recent skips
    'taste_v2_dislike_window': 10,              # recent skips considered
    'taste_v2_check_min_tag_ratio': 0.5,        # check-card band: tag score >= ratio x best remaining
    'taste_v2_analyzing_min_likes': 1,
    'taste_v2_convergence_min_swipes': 8,       # "taste found" needs at least this many swipes
    'taste_v2_pool_refresh_threshold': 20,      # refill the pool when unexposed candidates drop below
    'decay_rate': 0.05,              # gamma -- recency weight decay
    'mmr_penalty': 0.3,              # lambda -- diversity penalty
    'taste_pool_overfetch': 3,       # promote-to-taste pool: HNSW neighbours fetched = overfetch * pool target, MMR-downsampled to target
    'taste_pool_mmr_penalty': 1.0,   # promote-to-taste pool: diversity penalty in the MMR down-sample (measured: 0.3 barely moved pairwise similarity)
    'taste_pool_random_fraction': 0.2,  # promote-to-taste pool: share of uniformly random buildings kept for swipe-phase exploration
    'convergence_threshold': 0.13,   # epsilon -- tuned for convergence inside the 10-swipe target window
    'convergence_window': 3,         # consecutive pref-vector deltas below epsilon required to declare convergence
    'target_swipes': 10,             # product goal: taste should be captured within ~10 swipes
    'convergence_min_recent_likes': 2,  # recent positive evidence required before backend declares convergence
    'k_clusters': 2,                 # K-Means clusters in the multi-modal phase (Phase 2)
    'min_likes_for_multimodal': 11,  # keep the <=10-swipe loop single-centroid; KMeans only after the target window
    'top_k_results': 20,             # buildings returned at session end (Completed: Top-K)
    'like_weight': 0.5,              # kept for pref vector update
    'dislike_weight': -1.0,          # pref-vector update weight for a dislike (like_weight is the positive counterpart)
    'adaptive_k_clustering_enabled': False,  # Topic 06: silhouette-based k selection {1, 2}
    'soft_relevance_enabled':        False,  # Topic 06: softmax over centroid distances vs max
    'gemini_rerank_enabled':         False,  # Topic 02: Gemini setwise rerank at session end
    'mmr_lambda_ramp_enabled':       False,  # Topic 04 (a): per-swipe λ ramp
    'mmr_lambda_ramp_n_ref':         10,     # N_ref for ramp denominator
    'dpp_topk_enabled':              False,  # Topic 04 (b): DPP greedy MAP at session-final top-K
    'dpp_overfetch_multiplier':      3,      # Topic 04 (b): candidate window multiplier when DPP ON (n=k*mult so DPP can MAP-narrow)
    'dpp_alpha':                     1.0,    # Wilhelm-form diversity strength; Optuna search [0.5, 1.0]
    'dpp_singularity_eps':           1e-9,   # Cholesky residual threshold for singularity
    'hyde_vinitial_enabled':         False,  # Topic 03: HyDE V_initial embedding rerank
    'hyde_hf_model':                 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2',  # HF Inference API model that embeds the HyDE visual description (same model as the corpus)
    'hyde_hf_timeout_seconds':       5,      # HF embed call timeout; on timeout V_initial falls back to filters-only
    'hyde_score_weight':             50.0,   # HyDE similarity score additive weight
    # Topic 01: Hybrid Retrieval (RRF) -- Cormack et al. 2009
    'hybrid_retrieval_enabled':      False,  # CRITICAL: default OFF for backward compat
    'hybrid_rrf_k':                  60,     # Cormack 2009 default; uniform fusion 1/(k+rank)
    'hybrid_bm25_dict':              'simple',  # tsvector dictionary; 'simple' = multilingual-safe (no stemming)
    'hybrid_filter_channel_enabled': True,   # True: filter is a 3rd RRF rank channel; False: filter is a predicate gate
    # IMP-7: per-building-id embedding cache (frozenset -> building_id key refactor)
    'pool_precompute_enabled': False,        # Currently gates a no-op: cache is warmed naturally via
                                             # the existing get_pool_embeddings(pool_ids) call in
                                             # SessionCreateView. Reserved for future explicit-warming
                                             # paths (e.g., IMP-8 async background warming).
    'pool_embedding_cache_max_size': 5000,   # IMP-7 FIFO eviction bound; ~5MB max. Bump for larger corpora.
    # IMP-8 (Spec v1.6 §11.1): async prefetch background thread
    'async_prefetch_enabled': True,                    # Re-enabled after PERF-PREFETCH-CHAIN (PR 4 of 4 perf sweep): thread write off-by-one fixed + cache.get consumer wired + Redis backend (INFRA-REDIS-1) provides multi-worker cache coherence.
    'async_prefetch_cache_timeout_seconds': 60,        # Django cache TTL for prefetch entries (seconds)
    # Per-card LRU TTL (PR #22 absorb): cache.get/set under 'bcard:<id>' keys.
    # 3600s default keeps building-card payloads warm across requests without
    # going stale relative to Make DB updates.
    'card_cache_ttl': 3600,
    # Discovery tab v3.1 hyperparameters (10-card chunk + 3-Tier + Draft Board)
    'discovery_chunk_size': 10,
    'discovery_tier2_min_likes': 10,      # tier 2 unlocks once the user has this many Discovery likes
    'discovery_tier3_min_projects': 4,    # tier 3 unlock: boards (projects) required ...
    'discovery_tier3_min_likes': 50,      # ... and total likes required
    'discovery_tier2_local': 2,           # tier 2 chunk mix: cards near the user's taste centroid (local) ...
    'discovery_tier2_global': 8,          # ... vs corpus-wide exploration cards (global), per 10-card chunk
    'discovery_tier3_local': 4,           # tier 3 chunk mix: local ...
    'discovery_tier3_global': 6,          # ... vs global, per 10-card chunk
    'discovery_dislike_history_window': 30,   # most recent dislikes used to build the dislike centroid
    'discovery_dislike_zone_threshold': 0.15,   # pgvector cosine DISTANCE; candidates farther than this from dislike centroid pass
    'discovery_local_sim_radius': 0.55,          # cosine SIM to nearest centroid to count as local/취향
    'discovery_centroid_cache_ttl': 21600,       # 6h — app-session fixed
    'discovery_promote_threshold': 10,    # Discovery likes that unlock the promote-to-taste (analysis) CTA
    'discovery_promote_prefetch_enabled': True,   # precompute the promote taste-seeded pool in a background thread once the draft reaches the promote threshold
    'discovery_promote_prefetch_ttl_seconds': 600,   # how long a prefetched pool stays reusable (exact-key match only)
    'discovery_promote_prefetch_wait_seconds': 5,   # max age of an in-flight prefetch of the same key that promote still waits for (counted from the prefetch's start) before computing itself; compute is ~0.1-0.2 s next to the DB, and wait + cold compute must fit the 30 s client timeout
    'discovery_promote_prefetch_max_concurrent': 2,   # prefetch computations running at once per process; further requests are skipped (promote then computes itself)
    # Search (get_corpus_tag_df / engine.search_by_filters_scored) TF-IDF corpus DF cache TTL (24h)
    'corpus_df_cache_ttl_seconds': 86400,
    'discovery_like_hard_cap': 50,  # Discovery draft hard stop: block likes beyond 50; client redirects to Taste
    # DISCOVERY-PERF-1: scope tier/exclude/dislike/centroid to most-recent N boards (tunable).
    # Older boards' liked/disliked/saved buildings may re-appear in Discovery — intended behaviour.
    'discovery_recent_boards_cap': 10,
    # DISCOVERY candidate fetch: TABLESAMPLE SYSTEM percentage — block-level random
    # sample that avoids a full seq scan of the large canonical_v2_buildings table
    # (VECTOR(384) + JSONB rows). ~2% of ~39k ≈ 780 sampled, ample for the 120-cap FPS.
    'discovery_tablesample_pct': 2.0,
    # DISCOVERY pre-built candidate pool (apps/recommendation/discovery_pool.py): user-independent
    # random sample (ids + embeddings + warmed card cache) built at worker start, so requests skip
    # the heavy embedding/card DB reads. Size = rows kept; ttl = seconds before a background rebuild.
    'discovery_pool_size': 400,
    'discovery_pool_ttl': 1800,
    # LLM-SEARCH-RANK-1: A+BM25 soft-score ranking hyperparameters for engine.search_by_filters_scored.
    # Replaces ORDER BY RANDOM() + 3-tier relaxation ladder with a single ranked CTE.
    # All axes are soft (no hard gate except is_publishable=true).
    'llm_search_topk': 200,               # K: tag-score candidate set before BM25 rerank
    'llm_search_w_bm25': 8.0,             # w_bm25: BM25 contribution weight in final score
    'llm_search_priority_boost': 0.25,    # boost factor for filter_priority ordering
    'llm_search_top_priority_multiplier': 4.0,  # D2: rank-0 axis extra dominance multiplier
    'llm_search_idf_ceiling': 3.0,        # IDF ceiling clamp (rare tags capped at 3x)
    'llm_search_base_weights': {          # per-axis base scoring weights (soft, no hard gate)
        'program': 10.0,          # highest: program type is the strongest signal
        'typology_primary': 6.0,  # building typology (single TEXT, ILIKE)
        'location_country': 5.0,  # country-level geography
        'location_city': 5.0,     # city-level geography
        'material': 4.0,          # material (unnest array ILIKE)
        'style': 4.0,             # architectural style (ILIKE)
        'atmosphere': 3.0,        # mood/atmosphere (new soft axis, ILIKE)
        'color_tone': 2.0,        # color palette (new soft axis, ILIKE)
        # BACK-PARSER-VOCAB-1: architectural_elements (unnest array ILIKE), same
        # weight tier as material -- both are concrete-feature axes, not just mood.
        'architectural_elements': 4.0,
        'year_min': 1.0,          # year range (soft bonus, not exclusion)
        'year_max': 1.0,
    },
    # BACK-LLM-5: taste_facts.py deterministic swipe-fact thresholds for
    # persona report grounding (pattern_paragraph). All facts are computed
    # relative to the SHOWN set (liked ∪ disliked), never a corpus baseline.
    'report_fact_min_shown':      3,     # min cards shown with a feature before it can become a fact
    'report_fact_min_liked':      2,     # min liked cards with a feature before it can become a LIKE fact
    'report_fact_min_ratio':      1.5,   # min smoothed like-rate ratio (feature vs not) for a LIKE fact
    'report_fact_tie_ratio':      0.3,   # ratio candidates within this margin are tie-broken by support (Q37)
    'report_fact_max_likes':      3,     # cap on selected LIKE facts per report
    'report_fact_max_dislikes':   1,     # cap on selected DISLIKE facts per report
    'report_dislike_often':       0.4,   # min disliked/shown rate for a feature to qualify as a DISLIKE fact
    'report_dislike_mostly':      0.8,   # disliked/shown rate at/above which the dislike_word is "mostly" (else "often")
    'report_fact_overlap_max':    0.8,   # drop a candidate fact whose supporting buildings overlap an already-selected fact's by >= this (Q38)
    'report_fact_smoothing':      1,     # Laplace smoothing constant `s` in r=(liked+s)/(shown+2s) -- guards against small-sample flukes (Q36)
    # Tiered pattern grounding (2026-10-25 product decision: the pattern paragraph is always present).
    # Tier 2 reruns the like/dislike selection with these looser thresholds when the strict pass yields no fact.
    'report_fact_relaxed_min_shown': 2,    # Tier 2: min cards shown with a feature
    'report_fact_relaxed_min_liked': 2,    # Tier 2: min liked cards with a feature for a LIKE fact
    'report_fact_relaxed_min_disliked': 2,  # Tier 2: min disliked cards with a feature for a DISLIKE fact (1 swipe-past is not "often")
    'report_fact_relaxed_min_ratio': 1.2,  # Tier 2: min smoothed like-rate ratio for a LIKE fact (dislike uses 1/ratio)
    # Tier 3 (liked composition: "N of your M liked buildings had X"); only used when Tiers 1-2 yield nothing.
    'report_fact_composition_min_with': 2,  # Tier 3: min liked buildings sharing a feature value
    'report_fact_max_composition':  2,      # Tier 3: cap on composition facts per report
    # FULL-PERSONA-SPECTRUM (2026-09-27): axis_scores.py confidence formula --
    # confidence = min(n / axis_confidence_full_n, 1) * max(0, 1 - iqr). n=5
    # liked buildings is treated as "full" confidence (before the iqr penalty).
    'axis_confidence_full_n':     5,
    # T1-c-1: report/generate accepts `client_liked_count`; if the server's distinct liked count is lower,
    # re-read the board's liked ids for up to this many seconds (late swipe writes) before generating anyway.
    # Only the request holding the per-project generation lock waits; concurrent duplicates skip it.
    'report_like_recheck_max_s':     3.0,
    'report_like_recheck_interval_s': 0.5,  # sleep between those re-reads (seconds)
}

_check_async_prefetch_safety(
    DEBUG,
    RECOMMENDATION.get('async_prefetch_enabled', False),
    os.getenv('REDIS_URL', ''),
)

# -- External API keys -----------------------------------------------------
PERF_TIMING_ENABLED = os.environ.get('PERF_TIMING_ENABLED', 'False').lower() == 'true'

# In-app messaging feature flag (D12, docs/decisions/2026-10-02-contact-messaging-design.md).
# Default OFF: every messaging endpoint 404s. Flip via env (restart only, no redeploy).
# Schema/migrations are applied regardless of this flag.
MESSAGING_ENABLED = os.getenv('MESSAGING_ENABLED', 'false').lower() == 'true'

# SNS-FOLLOW-1: one-way user-to-user follow. Default OFF: the follow API 404s.
# Independent of MESSAGING_ENABLED (opening a conversation needs both; block/report
# stay reachable when either is on). Schema/migrations are applied regardless.
FOLLOW_ENABLED = os.getenv('FOLLOW_ENABLED', 'false').lower() == 'true'

# ADMIN-DASH-1: in-app admin dashboard allow-list. Comma-separated emails, stripped +
# lowercased; empty/unset -> empty set -> IsAdminOperator denies everyone. Team members are
# added via the Railway env var (no code change). One of several locks (is_staff + Google
# SocialAccount + not guest are the others) -- see apps/admin_dashboard/permissions.py.
ADMIN_EMAILS = frozenset(
    e.strip().lower() for e in os.getenv('ADMIN_EMAILS', '').split(',') if e.strip()
)
# GitHub REST for the dashboard's deploy/CI panel. Repo is public -> token optional
# (unauth = 60 req/h per egress IP; results are cached 15 min regardless).
GITHUB_REPO  = os.getenv('GITHUB_REPO', 'hongikarchi/archi-tinder')
GITHUB_TOKEN = os.getenv('GITHUB_TOKEN', '')
# External-services panel (ADMIN-DASH-2a). READ-ONLY credentials only; empty = that provider's
# usage block shows "not configured" and no outbound call is made. Never returned or logged.
OPENAI_ADMIN_KEY      = os.getenv('OPENAI_ADMIN_KEY', '')
CLOUDFLARE_API_TOKEN  = os.getenv('CLOUDFLARE_API_TOKEN', '')
CLOUDFLARE_ACCOUNT_ID = os.getenv('CLOUDFLARE_ACCOUNT_ID', '')

# -- External API keys -----------------------------------------------------
GEMINI_API_KEY              = os.getenv('GEMINI_API_KEY', '')
GEMINI_TEXT_MODEL           = os.getenv('GEMINI_TEXT_MODEL', 'gemini-3.1-flash-lite')
GEMINI_TEXT_MODEL_FALLBACK  = os.getenv('GEMINI_TEXT_MODEL_FALLBACK', 'gemini-2.5-flash')
GEMINI_IMAGE_MODEL          = os.getenv('GEMINI_IMAGE_MODEL', 'gemini-3.1-flash-image')
GEMINI_IMAGE_MODEL_FALLBACK = os.getenv('GEMINI_IMAGE_MODEL_FALLBACK', 'gemini-2.5-flash-image')
GEMINI_IMAGE_FORMAT         = os.getenv('GEMINI_IMAGE_FORMAT', 'webp')   # webp|native
# BACK-LLM-PROVIDER-1: A/B provider switch for the TEXT-PARSE path only
# (apps.recommendation.services._gemini). Image generation always uses Gemini
# regardless of this flag (see _get_gemini_client() in _gemini.py).
LLM_PROVIDER      = os.getenv('LLM_PROVIDER', 'gemini')  # gemini|openai
OPENAI_API_KEY    = os.getenv('OPENAI_API_KEY', '')
OPENAI_TEXT_MODEL = os.getenv('OPENAI_TEXT_MODEL', 'gpt-5.6-luna')
# Taste-start tag recognition (TypeSafe "System One" / JEV). Missing key or any
# failure -> apps.recommendation.taste_start falls back to a local dictionary.
TYPESAFE_API_KEY    = os.getenv('TYPESAFE_API_KEY', '')
JEV_API_URL         = 'https://api.typesafe.ai/v1/systemone'
JEV_MODEL           = os.getenv('JEV_MODEL', 'jev-latest')
JEV_TIMEOUT_SECONDS = float(os.getenv('JEV_TIMEOUT_SECONDS', '2.0'))
# Optional reasoning-effort knob; allowlist-validated here so a typo'd env var
# degrades to "not sent" instead of a per-request 400 on the parse path.
_OPENAI_EFFORT_ALLOWED = ('', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')
OPENAI_REASONING_EFFORT = os.getenv('OPENAI_REASONING_EFFORT', '')
if OPENAI_REASONING_EFFORT not in _OPENAI_EFFORT_ALLOWED:
    OPENAI_REASONING_EFFORT = ''
# BACK-LLM-PROVIDER-2: separate A/B provider switch for the IMAGE-GEN path
# (generation.py _gen_native), independent of LLM_PROVIDER above so text/image
# providers mix freely (e.g. LLM_PROVIDER=openai + LLM_IMAGE_PROVIDER=gemini).
LLM_IMAGE_PROVIDER = os.getenv('LLM_IMAGE_PROVIDER', 'gemini')  # gemini|openai
OPENAI_IMAGE_MODEL = os.getenv('OPENAI_IMAGE_MODEL', 'gpt-image-2')
_OPENAI_IMAGE_QUALITY_ALLOWED = ('low', 'medium', 'high')
OPENAI_IMAGE_QUALITY = os.getenv('OPENAI_IMAGE_QUALITY', 'medium')  # low|medium|high
if OPENAI_IMAGE_QUALITY not in _OPENAI_IMAGE_QUALITY_ALLOWED:
    OPENAI_IMAGE_QUALITY = 'medium'
HF_TOKEN          = os.getenv('HF_TOKEN', '')
GOOGLE_CLIENT_ID  = os.getenv('GOOGLE_CLIENT_ID', '')
GOOGLE_CLIENT_SECRET = os.getenv('GOOGLE_CLIENT_SECRET', '')
KAKAO_CLIENT_ID   = os.getenv('KAKAO_CLIENT_ID', '')
KAKAO_CLIENT_SECRET = os.getenv('KAKAO_CLIENT_SECRET', '')
KAKAO_REDIRECT_URIS = [
    u.strip() for u in os.getenv(
        'KAKAO_REDIRECT_URIS', 'http://localhost:5174/auth/kakao/callback',
    ).split(',') if u.strip()
]
NAVER_CLIENT_ID   = os.getenv('NAVER_CLIENT_ID', '')
NAVER_CLIENT_SECRET = os.getenv('NAVER_CLIENT_SECRET', '')

# -- Production security ---------------------------------------------------
if not DEBUG:
    # HTTP headers
    SECURE_BROWSER_XSS_FILTER    = True
    SECURE_CONTENT_TYPE_NOSNIFF  = True
    X_FRAME_OPTIONS              = 'DENY'
    SECURE_HSTS_SECONDS          = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD          = True
    # Cookies (only meaningful if sessions/CSRF are used)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE    = True
    # SECRET_KEY sanity check
    if len(SECRET_KEY) < 50:
        raise RuntimeError('DJANGO_SECRET_KEY is too short for production (min 50 chars)')

# -- Logging ---------------------------------------------------------------
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
    },
    'loggers': {
        'apps': {
            'handlers': ['console'],
            'level': 'DEBUG',
            'propagate': False,
        },
        'perf_timing': {
            'handlers': ['console'],
            'level': 'INFO' if PERF_TIMING_ENABLED else 'WARNING',
            'propagate': False,
        },
    },
}

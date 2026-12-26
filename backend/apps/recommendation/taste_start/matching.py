"""
matching.py -- Rank buildings by recognised taste-start tags (in-process tag sets).

Every tag becomes one boolean SQL expression (EXACT / word-boundary matching,
never ILIKE substring), and buildings get a weighted score:

    score = sum(weight of satisfied want tags) - factor * sum(weight of satisfied exclude tags)

Exclude is a penalty, never a filter. Candidates must satisfy >= 1 want tag.
Ordering is deterministic: score DESC, n_sources DESC, confidence_tier
(T1 > T2 > T3), canonical_bld_id ASC.

All values travel as bind parameters; no tag text is formatted into SQL.

Cache (per worker process): a snapshot of the publishable ids in tie-break order
plus, per tag expression, a bool array of the buildings that satisfy it. Tag SQL
runs only for the snapshot and for expressions not cached yet; ranking is numpy.
After _SNAPSHOT_TTL seconds the next use still gets the old snapshot while one
background thread rebuilds it, so a newly published building is not matched until
then. Unpublished buildings never get out: the picked ids are re-checked by primary
key on every call (the card and embedding caches downstream do not re-check them).
"""
import gc
import logging
import re
import threading
import time

import numpy as np
from django.conf import settings
from django.db import connections

from . import vocab
from .recognizer import make_tag
from .year_rule import current_year

logger = logging.getLogger('apps.recommendation')

# Columns matched with `col = ANY(%s)` (exact value lists).
_ANY_COLUMNS = ('program', 'typology_primary', 'style', 'atmosphere',
                'color_tone', 'location_country')


def scored_tags(tags):
    """Tags that take part in matching. 'unbuilt_ok' constrains nothing -> skipped."""
    return [t for t in tags if not (t.axis == 'built' and t.value == 'unbuilt_ok')]


def _tag_expr(tag, year_now):
    """Return (boolean_sql, params) for one tag. NULL columns evaluate to false."""
    m = tag.match or {}
    parts, params = [], []

    for col in _ANY_COLUMNS:
        if m.get(col):
            parts.append(f'COALESCE({col} = ANY(%s), false)')
            params.append(list(m[col]))

    if m.get('material_visual'):
        parts.append(
            'COALESCE(ARRAY(SELECT lower(x) FROM unnest(material_visual) AS x) && %s::text[], false)')
        params.append([str(v).lower() for v in m['material_visual']])

    if m.get('architectural_elements') or m.get('visual_description_contains'):
        sub = []
        for el in m.get('architectural_elements') or []:
            sub.append('COALESCE(%s = ANY(architectural_elements), false)')
            params.append(el)
        for kw in m.get('visual_description_contains') or []:
            sub.append('COALESCE(visual_description ~* %s, false)')
            params.append(r'\m' + re.escape(kw) + r'\M')
        parts.append('(' + ' OR '.join(sub) + ')')

    if tag.axis == 'year':
        lo, hi = m.get('year_min'), m.get('year_max')
        if lo is None and hi is None:
            return 'false', []
        conds = ['project_year IS NOT NULL']
        if lo is not None:
            conds.append('project_year >= %s')
            params.append(int(lo))
        if hi is not None:
            conds.append('project_year <= %s')
            params.append(int(hi))
        parts.append('(' + ' AND '.join(conds) + ')')

    if tag.axis == 'built':
        if m.get('built') == 'built_only':
            parts.append('(project_year IS NOT NULL AND project_year <= %s)')
            params.append(year_now)
        elif m.get('built') == 'unbuilt_only':
            parts.append('(project_year IS NOT NULL AND project_year > %s)')
            params.append(year_now)

    if not parts:
        return 'false', []
    return '(' + ' OR '.join(parts) + ')', params


def _kw_pattern(kw):
    """Python twin of the SQL word-boundary regex (word start + word end), case-insensitive."""
    return re.compile(r'(?<!\w)(?=\w)' + re.escape(kw) + r'(?<=\w)(?!\w)', re.IGNORECASE)


def explain_tag(tag, row, year_now=None, excerpt_chars=60):
    """Pure-Python twin of `_tag_expr` for ONE building row (a dict of column -> value).

    Returns (matched, matched_via). `matched` equals the boolean `_tag_expr` would
    produce in SQL; `matched_via` lists what satisfied it, e.g.
    {'column': 'architectural_elements', 'value': 'Garden'} or
    {'column': 'visual_description', 'excerpt': '...'}. Keep in lock-step with
    `_tag_expr` (a parity test compares them).
    """
    if year_now is None:
        year_now = current_year()
    m = tag.match or {}
    via = []

    for col in _ANY_COLUMNS:
        if m.get(col) and row.get(col) is not None and row[col] in list(m[col]):
            via.append({'column': col, 'value': row[col]})

    if m.get('material_visual'):
        wanted = {str(v).lower() for v in m['material_visual']}
        hits = [x for x in (row.get('material_visual') or []) if str(x).lower() in wanted]
        if hits:
            via.append({'column': 'material_visual', 'value': hits})

    if m.get('architectural_elements') or m.get('visual_description_contains'):
        elements = row.get('architectural_elements') or []
        for el in m.get('architectural_elements') or []:
            if el in elements:
                via.append({'column': 'architectural_elements', 'value': el})
        desc = row.get('visual_description')
        if desc:
            for kw in m.get('visual_description_contains') or []:
                hit = _kw_pattern(kw).search(desc)
                if hit:
                    lo = max(0, hit.start() - excerpt_chars)
                    hi = min(len(desc), hit.end() + excerpt_chars)
                    via.append({'column': 'visual_description',
                                'excerpt': desc[lo:hi].replace('\n', ' ')})

    year = row.get('project_year')
    if tag.axis == 'year':
        lo, hi = m.get('year_min'), m.get('year_max')
        if ((lo is not None or hi is not None) and year is not None
                and (lo is None or year >= int(lo)) and (hi is None or year <= int(hi))):
            via.append({'column': 'project_year', 'value': year})

    if tag.axis == 'built' and year is not None:
        if ((m.get('built') == 'built_only' and year <= year_now)
                or (m.get('built') == 'unbuilt_only' and year > year_now)):
            via.append({'column': 'project_year', 'value': year})

    return bool(via), via


def has_want_tags(tags):
    return any(t.polarity != 'exclude' for t in scored_tags(tags))


_SNAPSHOT_TTL = 1800        # seconds; same staleness as engine._RANDOM_POOL_TTL
_REFRESH_RETRY = 60          # after a refresh starts, earliest next attempt
_REFRESH_STUCK = 600         # a refresh still running this long after that is given up on
_MAX_TAG_SETS = 400          # year ranges are user-chosen, so the cache is bounded


class _Snapshot:
    def __init__(self, ids):
        self.ids = ids                                  # tie-break order
        self.pos = {b: i for i, b in enumerate(ids)}
        self.sets = {}                                  # key -> (expr, params, bool array)


_lock = threading.Lock()
_state = {'snap': None, 'next_refresh': 0.0, 'refreshing': False}


def clear_tag_set_cache():
    """Drop the snapshot and every tag set (for tests)."""
    with _lock:
        _state.update(snap=None, next_refresh=0.0, refreshing=False)


def _load_snapshot():
    with connections['buildings'].cursor() as cur:
        cur.execute("""
            SELECT canonical_bld_id FROM canonical_v2_buildings
            WHERE is_publishable = true
            ORDER BY n_sources DESC,
                     CASE confidence_tier WHEN 'T1' THEN 1 WHEN 'T2' THEN 2 ELSE 3 END,
                     canonical_bld_id ASC
        """, [])
        return _Snapshot([row[0] for row in cur.fetchall()])


def _fetch_sets(snap, wanted):
    """{key: (expr, params)} -> {key: (expr, params, bool array)}, in one query."""
    # One '0'/'1' string per building, not a column per tag: with 106 columns the fetched
    # rows took over 100 MB. MATERIALIZED, or the WHERE would evaluate every tag again.
    flags = ' || '.join(f"CASE WHEN {expr} THEN '1' ELSE '0' END" for expr, _ in wanted.values())
    sql = f"""
        WITH s AS MATERIALIZED (
            SELECT canonical_bld_id, {flags} AS flags
            FROM canonical_v2_buildings
            WHERE is_publishable = true
        )
        SELECT canonical_bld_id, flags FROM s WHERE strpos(flags, '1') > 0
    """
    at, hits = [], bytearray()
    with connections['buildings'].cursor() as cur:
        cur.execute(sql, [p for _, params in wanted.values() for p in params])
        for bld_id, row in cur:
            if bld_id in snap.pos:                      # else published after the snapshot
                at.append(snap.pos[bld_id])
                hits += row.encode()
    arrays = np.zeros((len(wanted), len(snap.ids)), dtype=bool)
    arrays[:, at] = np.frombuffer(hits, dtype=np.uint8).reshape(-1, len(wanted)).T == ord('1')
    return {key: (*wanted[key], array) for key, array in zip(wanted, arrays)}


def _refresh(old):
    """Background rebuild of `old` with the same tag sets; keeps `old` on failure."""
    try:
        with _lock:
            wanted = {key: entry[:2] for key, entry in old.sets.items()}
        new = _load_snapshot()
        if not new.ids:
            raise RuntimeError('no publishable buildings')
        if wanted:
            new.sets = _fetch_sets(new, wanted)
        with _lock:
            if _state['snap'] is old:
                _state.update(snap=new, next_refresh=time.monotonic() + _SNAPSHOT_TTL)
    except Exception as exc:  # noqa: BLE001 -- the old snapshot stays in service
        logger.warning('tag set refresh failed (%s: %s)', type(exc).__name__, exc)
    finally:
        _state['refreshing'] = False
        connections.close_all()
        # psycopg keeps the result of a query with list parameters (= ANY) in a reference
        # cycle: 6 MB per refresh, until a full collection, which is rare here. Takes 0.1 s.
        gc.collect()


def _start_refresh(old):
    threading.Thread(target=_refresh, args=(old,), name='tag-set-refresh', daemon=True).start()


def _snapshot():
    snap = _state['snap']
    if snap is None:                                    # first load: synchronous
        new = _load_snapshot()
        if not new.ids:                                 # not kept: the next call loads again
            return new
        with _lock:
            if _state['snap'] is None:
                _state.update(snap=new, next_refresh=time.monotonic() + _SNAPSHOT_TTL)
            return _state['snap']
    with _lock:
        now = time.monotonic()
        start = now >= _state['next_refresh'] + (_REFRESH_STUCK if _state['refreshing'] else 0)
        if start:
            _state.update(refreshing=True, next_refresh=now + _REFRESH_RETRY)
    if start:
        try:
            _start_refresh(snap)
        except Exception as exc:  # noqa: BLE001
            _state['refreshing'] = False
            logger.warning('tag set refresher failed to start (%s)', exc)
    return snap


def _tag_sets(snap, tags):
    """One bool array per tag (same order), fetching the missing ones together."""
    year_now = current_year()
    keys, exprs = [], {}
    for tag in tags:
        expr, params = _tag_expr(tag, year_now)
        key = (expr, tuple(tuple(p) if isinstance(p, list) else p for p in params))
        keys.append(key)
        exprs[key] = (expr, params)
    with _lock:
        found = {key: snap.sets[key][2] for key in exprs if key in snap.sets}
    missing = {key: value for key, value in exprs.items() if key not in found}
    if missing:
        fetched = _fetch_sets(snap, missing)
        found.update((key, entry[2]) for key, entry in fetched.items())
        with _lock:
            snap.sets.update(fetched)
            while len(snap.sets) > _MAX_TAG_SETS:
                del snap.sets[next(iter(snap.sets))]    # oldest first
    return [found[key] for key in keys]


def warm_tag_sets():
    """Load the snapshot and every vocabulary tag set except countries (one query per axis)."""
    axes = [[make_tag('use', v, kind='program') for v in vocab.PROGRAM]
            + [make_tag('use', v, kind='typology') for v in vocab.TYPOLOGY]]
    axes += [[make_tag(axis, v) for v in vocab.AXIS_VOCAB[axis]]
             for axis in ('style', 'atmosphere', 'color', 'material', 'element', 'built')]
    snap = _snapshot()
    for tags in axes:
        _tag_sets(snap, scored_tags(tags))


def _scores(tags, sets, size):
    """Weighted score per snapshot position."""
    rc = settings.RECOMMENDATION
    weights = rc['taste_tag_weights']
    factor = float(rc.get('taste_exclude_penalty_factor', 1.0))
    score = np.zeros(size)
    for tag, members in zip(tags, sets):
        w = float(weights.get(tag.axis, 1))
        score[members] += -factor * w if tag.polarity == 'exclude' else w
    # Rounded so float dust cannot break ties; + 0.0 turns -0.0 into 0.0.
    return np.round(score, 9) + 0.0


_SPARE = 10                  # extra ids per re-check, so a few unpublished ones cost no second query


def _first_published(snap, at, limit):
    """The first `limit` positions of `at` whose building is publishable right now."""
    out = []
    for lo in range(0, len(at), limit + _SPARE):
        chunk = at[lo:lo + limit + _SPARE].tolist()
        with connections['buildings'].cursor() as cur:
            cur.execute('SELECT canonical_bld_id FROM canonical_v2_buildings'
                        ' WHERE canonical_bld_id = ANY(%s) AND is_publishable = true',
                        [[snap.ids[p] for p in chunk]])
            live = {row[0] for row in cur.fetchall()}
        out += [p for p in chunk if snap.ids[p] in live]
        if len(out) >= limit:
            break
    return out[:limit]


def _run(tags, exclude_ids, limit):
    scored = scored_tags(tags)
    want_idx = [i for i, t in enumerate(scored) if t.polarity != 'exclude']
    if not want_idx:
        return []
    snap = _snapshot()
    sets = _tag_sets(snap, scored)
    score = _scores(scored, sets, len(snap.ids))
    candidates = np.logical_or.reduce([sets[i] for i in want_idx])
    candidates[[snap.pos[b] for b in exclude_ids if b in snap.pos]] = False
    at = np.flatnonzero(candidates)                     # already in tie-break order
    at = at[np.argsort(-score[at], kind='stable')]

    total = len(want_idx)
    out = []
    for p in _first_published(snap, at, int(limit)):
        matched = [scored[i].key for i in want_idx if sets[i][p]]
        out.append({
            'canonical_bld_id': snap.ids[p],
            'score': float(score[p]),
            'matched_keys': matched,
            'hit': len(matched),
            'total': total,
        })
    return out


def score_ids(tags, ids):
    """Tag score for a given id list: {canonical_bld_id: score}.

    Same scoring as top_matches, but no limit and no ">= 1 want tag" filter.
    Ids not in the snapshot (missing or not publishable) are simply absent.
    No query when there is nothing to score.
    """
    ids = list(ids or [])
    scored = scored_tags(tags)
    if not ids or not scored:
        return {}
    snap = _snapshot()
    score = _scores(scored, _tag_sets(snap, scored), len(snap.ids))
    return {b: float(score[snap.pos[b]]) for b in ids if b in snap.pos}


def top_matches(tags, exclude_ids=(), limit=3):
    """Top `limit` buildings by tag match: [{canonical_bld_id, score, matched_keys, hit, total}]."""
    return _run(tags, exclude_ids, limit)


def ranked_pool(tags, limit=None, exclude_ids=()):
    """Same ordering as top_matches, sized for a session pool (default bounded_pool_target)."""
    if limit is None:
        limit = settings.RECOMMENDATION['bounded_pool_target']
    return [{'canonical_bld_id': r['canonical_bld_id'], 'score': r['score']}
            for r in _run(tags, exclude_ids, limit)]

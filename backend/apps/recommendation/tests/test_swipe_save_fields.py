"""T2-4 (DB-free): the swipe save writes exactly the changed session fields, and
every session attribute the swipe path assigns is a tracked (hence saved) field."""
import inspect
import re
from types import SimpleNamespace

import numpy as np

import apps.recommendation.views  # noqa: F401 -- load views first (services<->views import order)
from apps.recommendation.services import swipe_service as ss
from apps.recommendation.taste_start import session_pool


def _s(**kw):
    base = dict(
        preference_vector=[0.1], current_round=2, exposed_ids=['a'], phase='exploring',
        like_vectors=[], convergence_history=[], previous_pref_vector=[],
        action_card_shown=False, pool_ids=['a', 'b'], pool_scores={'a': 1.0},
        current_pool_tier=1, original_filters={'x': 1}, initial_batch=[])
    base.update(kw)
    return SimpleNamespace(**base)


def test_assigned_session_attributes_are_all_tracked():
    """Source scan: any `session.<attr> =` in the swipe path must be tracked."""
    src = ''.join(inspect.getsource(o) for o in (
        ss.handle_swipe_normal, ss._v2_select_card,
        session_pool.ensure_v2, session_pool.refresh_if_low))
    assigned = set(re.findall(r'\bsession\.(\w+)\s*(?:=(?!=)|\+=)', src))
    assert assigned, 'scan found nothing -- regex out of date'
    assert assigned <= set(ss._SWIPE_TRACKED_FIELDS), assigned - set(ss._SWIPE_TRACKED_FIELDS)


def test_tracked_fields_are_real_model_fields():
    from apps.recommendation.models import AnalysisSession
    names = {f.attname for f in AnalysisSession._meta.concrete_fields}
    assert set(ss._SWIPE_TRACKED_FIELDS) <= names


def test_unchanged_session_yields_no_fields():
    s = _s()
    snap = ss._snapshot_session_fields(s)
    assert ss._changed_session_fields(s, snap) == []


def test_each_single_mutation_is_detected():
    mutate = {
        'preference_vector': [0.2], 'current_round': 3, 'exposed_ids': ['a', 'c'],
        'phase': 'analyzing', 'like_vectors': [{'id': 'a', 'round': 2}],
        'convergence_history': [0.1], 'previous_pref_vector': [1.0],
        'action_card_shown': True, 'pool_ids': ['a', 'b', 'c'],
        'pool_scores': {'a': 1.0, 'c': 2.0}, 'current_pool_tier': 2,
        'original_filters': {'x': 1, 'off_tag': True}, 'initial_batch': ['z'],
    }
    assert set(mutate) == set(ss._SWIPE_TRACKED_FIELDS)
    for name, value in mutate.items():
        s = _s()
        snap = ss._snapshot_session_fields(s)
        setattr(s, name, value)
        assert ss._changed_session_fields(s, snap) == [name]


def test_in_place_mutation_is_detected_via_deepcopy_snapshot():
    s = _s()
    snap = ss._snapshot_session_fields(s)
    s.pool_scores['new'] = 3.0
    s.convergence_history.append(0.2)
    assert set(ss._changed_session_fields(s, snap)) == {'pool_scores', 'convergence_history'}


def test_force_includes_unchanged_fields():
    s = _s()
    snap = ss._snapshot_session_fields(s)
    assert ss._changed_session_fields(s, snap, force={'pool_ids'}) == ['pool_ids']


def test_ndarray_values_count_as_changed_not_crash():
    s = _s(preference_vector=np.zeros(4))
    snap = ss._snapshot_session_fields(s)
    assert 'preference_vector' in ss._changed_session_fields(s, snap)

"""Taste-start step 2: SQL builder, top_matches ordering/hit-total, and views.

No network and no real buildings DB: the cursor and recognize_tags are mocked.
"""
from unittest import mock

import pytest
from django.conf import settings

from apps.recommendation.taste_start import matching
from apps.recommendation.taste_start.recognizer import make_tag

from .matching_fake import FakeBuildings

YEAR = 2026


@pytest.fixture(autouse=True)
def _fixed_year():
    with mock.patch.object(matching, 'current_year', return_value=YEAR):
        yield


def _exprs(*tags):
    params, bools = [], []
    for tag in matching.scored_tags(list(tags)):
        expr, p = matching._tag_expr(tag, YEAR)
        bools.append(expr)
        params.extend(p)
    return params, bools


# -- SQL builder --------------------------------------------------------------
def test_values_are_parameterised_never_in_sql():
    tag = make_tag('country', 'Japan')
    params, bools = _exprs(tag)
    sql = ' '.join(bools)
    assert 'Japan' not in sql
    assert params == [tag.match['location_country']]
    assert bools[0].count('%s') == 1


def test_use_program_and_typology_exact_any():
    p, b = _exprs(make_tag('use', 'Housing', kind='program'))
    assert 'program = ANY(%s)' in b[0] and 'ILIKE' not in b[0].upper()
    assert p == [['Housing']]


def test_warm_atmosphere_lists_two_columns():
    params, bools = _exprs(make_tag('atmosphere', 'Warm'))
    assert 'atmosphere = ANY(%s)' in bools[0]
    assert 'color_tone = ANY(%s)' in bools[0]
    assert ' OR ' in bools[0]
    assert params == [['Warm'], ['Warm']]


def test_industrial_style_two_columns():
    params, bools = _exprs(make_tag('style', 'Industrial'))
    assert 'style = ANY(%s)' in bools[0] and 'atmosphere = ANY(%s)' in bools[0]
    assert params == [['Industrial'], ['Industrial']]


def test_material_uses_overlap_lowercased():
    tag = make_tag('material', 'wood')
    params, bools = _exprs(tag)
    assert '&& %s::text[]' in bools[0]
    assert 'lower(x)' in bools[0]
    assert params[0] == [v.lower() for v in tag.match['material_visual']]
    assert 'wood' in params[0]


def test_element_tag_or_word_boundary_regex():
    params, bools = _exprs(make_tag('element', 'Courtyard'))
    assert '%s = ANY(architectural_elements)' in bools[0]
    assert 'visual_description ~* %s' in bools[0]
    assert params == ['Courtyard', r'\mcourtyard\M']


def test_element_regex_escapes_keyword():
    tag = make_tag('element', 'Courtyard')
    tag.match['visual_description_contains'] = ['a.b (c)']
    params, _ = _exprs(tag)
    assert params[1] == r'\ma\.b\ \(c\)\M'


@pytest.mark.parametrize('rng,frag,params', [
    ((2010, 2019), ['project_year >= %s', 'project_year <= %s'], [2010, 2019]),
    ((2000, None), ['project_year >= %s'], [2000]),
    ((None, 1950), ['project_year <= %s'], [1950]),
])
def test_year_ranges_incl_open_ends(rng, frag, params):
    p, b = _exprs(make_tag('year', rng))
    assert 'project_year IS NOT NULL' in b[0]
    for f in frag:
        assert f in b[0]
    assert p == params
    if rng[0] is None:
        assert '>=' not in b[0]
    if rng[1] is None:
        assert '<=' not in b[0]


def test_built_only_and_unbuilt_only():
    p, b = _exprs(make_tag('built', 'built_only'))
    assert 'project_year <= %s' in b[0] and 'IS NOT NULL' in b[0] and p == [YEAR]
    p, b = _exprs(make_tag('built', 'unbuilt_only'))
    assert 'project_year > %s' in b[0] and 'IS NOT NULL' in b[0] and p == [YEAR]


def test_unbuilt_ok_is_not_scored():
    assert matching.scored_tags([make_tag('built', 'unbuilt_ok')]) == []


# -- ranking ------------------------------------------------------------------
JP = 'Japan'
IDS = ['b1', 'b2', 'b3', 'b4', 'b5']       # snapshot (tie-break) order


@pytest.fixture
def fake():
    """Japan = b2 b4 b5, Housing = b4, brick = b4 b1."""
    db = FakeBuildings(IDS, {JP: ['b5', 'b4', 'b2'], 'Housing': ['b4'], 'brick': ['b4', 'b1']})
    with mock.patch.object(matching, 'connections', db):
        yield db


def _jp():
    return make_tag('country', JP)


def _use():
    return make_tag('use', 'Housing', kind='program')


def _brick(polarity='exclude'):
    return make_tag('material', 'brick', polarity=polarity)


def _ids(out):
    return [o['canonical_bld_id'] for o in out]


def _w(axis):
    return float(settings.RECOMMENDATION['taste_tag_weights'][axis])


def test_ranking_ties_penalty_and_keys(fake):
    out = matching.top_matches([_use(), _jp(), _brick()], limit=10)
    # b4 = use + country - brick = 4; b2/b5 = country = 3 (tie -> snapshot order).
    assert _ids(out) == ['b4', 'b2', 'b5']
    assert out[0]['score'] == _w('use') + _w('country') - _w('material')
    assert out[0]['hit'] == 2 and out[0]['total'] == 2
    assert out[0]['matched_keys'] == [('use', 'Housing'), ('country', JP)]
    assert out[1] == {'canonical_bld_id': 'b2', 'score': _w('country'),
                      'matched_keys': [('country', JP)], 'hit': 1, 'total': 2}
    assert type(out[0]['score']) is float


def test_exclude_penalty_factor_applies(fake, settings):
    settings.RECOMMENDATION = dict(settings.RECOMMENDATION, taste_exclude_penalty_factor=2.0)
    assert matching.score_ids([_brick()], ['b1']) == {'b1': -4.0}


def test_exclude_ids_and_limit(fake):
    assert _ids(matching.top_matches([_jp()], exclude_ids=['b2', 'gone'], limit=1)) == ['b4']


def test_queries_are_parameterised_and_gated(fake):
    matching.top_matches([_use(), _jp(), _brick()])
    (snap_sql, snap_params), (sql, params) = fake.calls
    assert snap_params == []
    assert 'is_publishable = true' in snap_sql and 'is_publishable = true' in sql
    assert sql.count('%s') == len(params)
    assert JP not in sql and 'brick' not in sql
    assert all(isinstance(p, list) for p in params)


def test_order_clause_is_deterministic_tiebreak(fake):
    matching.top_matches([_jp()])
    flat = ' '.join(fake.calls[0][0].split())
    assert ('ORDER BY n_sources DESC, CASE confidence_tier WHEN \'T1\' THEN 1 '
            'WHEN \'T2\' THEN 2 ELSE 3 END, canonical_bld_id ASC') in flat


def test_no_want_tags_runs_no_query(fake):
    assert matching.top_matches([_brick()]) == [] and fake.calls == []


def test_ranked_pool_default_limit_and_shape(fake):
    assert matching.ranked_pool([_use()]) == [{'canonical_bld_id': 'b4', 'score': _w('use')}]
    fake.ids = [f'x{i:04d}' for i in range(settings.RECOMMENDATION['bounded_pool_target'] + 5)]
    fake.members = {JP: fake.ids}
    matching.clear_tag_set_cache()
    assert len(matching.ranked_pool([_jp()])) == settings.RECOMMENDATION['bounded_pool_target']


def test_duplicate_tag_counts_twice(fake):
    assert matching.score_ids([_jp(), _jp()], ['b2']) == {'b2': 2 * _w('country')}


# -- publish re-check ---------------------------------------------------------
def test_unpublished_since_snapshot_is_replaced_by_the_next(fake):
    assert _ids(matching.top_matches([_jp()], limit=2)) == ['b2', 'b4']
    fake.unpublished = {'b2'}                   # snapshot still lists it
    seen = len(fake.calls)
    assert _ids(matching.top_matches([_jp()], limit=2)) == ['b4', 'b5']
    assert _ids(matching.ranked_pool([_jp()], limit=2)) == ['b4', 'b5']
    assert len(fake.calls) == seen              # no tag scan again


def test_recheck_continues_past_a_chunk_of_unpublished(fake):
    fake.ids = [f'x{i:02d}' for i in range(40)]
    fake.members = {JP: fake.ids}
    fake.unpublished = set(fake.ids[:15])
    assert _ids(matching.top_matches([_jp()], limit=3)) == ['x15', 'x16', 'x17']
    assert [len(c) for c in fake.checks] == [13, 13]


def test_recheck_is_one_query_and_can_run_out(fake):
    fake.unpublished = {'b2', 'b4', 'b5'}
    assert matching.top_matches([_jp()]) == []
    assert fake.checks == [['b2', 'b4', 'b5']]


# -- cache --------------------------------------------------------------------
def test_same_tags_issue_no_second_query(fake):
    first = matching.top_matches([_jp()])
    seen = len(fake.calls)
    assert matching.top_matches([_jp()]) == first
    assert len(fake.calls) == seen


def test_new_tag_fetches_only_that_one(fake):
    matching.top_matches([_jp()])
    seen = len(fake.calls)
    matching.top_matches([_jp(), _use()])
    assert len(fake.calls) == seen + 1
    sql, params = fake.calls[-1]
    assert params == [['Housing']] and ' AS t1' not in sql


def test_several_tags_come_from_one_scan_as_one_value_per_building(fake):
    fake.members[JP].append('new')              # published after the snapshot
    snap = matching._snapshot()
    use, jp, brick = matching._tag_sets(snap, [_use(), _jp(), _brick()])
    assert use.tolist() == [False, False, False, True, False]
    assert jp.tolist() == [False, True, False, True, True]
    assert brick.tolist() == [True, False, False, True, False]
    assert use.dtype == bool
    assert len(fake.calls) == 2 and fake.calls[-1][0].count('FROM canonical_v2_buildings') == 1
    assert fake.fetchall()[0] == ('b1', '001')


def test_id_published_after_snapshot_is_ignored(fake):
    fake.members[JP].append('new')
    assert _ids(matching.top_matches([_jp()], limit=10)) == ['b2', 'b4', 'b5']


def test_set_limit_evicts_oldest(fake):
    with mock.patch.object(matching, '_MAX_TAG_SETS', 2):
        out = matching.top_matches([_jp(), _use(), _brick('want')], limit=10)
        assert _ids(out)[0] == 'b4' and len(matching._state['snap'].sets) == 2
        seen = len(fake.calls)
        matching.top_matches([_jp()])          # evicted -> fetched again
        assert len(fake.calls) == seen + 1


@pytest.fixture
def clock():
    """Manual time + captured refresh bodies (no real thread)."""
    state = {'now': 1000.0, 'started': []}
    with mock.patch.object(matching.time, 'monotonic', side_effect=lambda: state['now']), \
            mock.patch.object(matching, '_start_refresh', side_effect=state['started'].append):
        yield state


def test_expired_snapshot_is_served_and_refreshed_once(fake, clock):
    assert _ids(matching.top_matches([_jp()])) == ['b2', 'b4', 'b5']
    fake.members[JP] = ['b3']
    clock['now'] += matching._SNAPSHOT_TTL
    seen = len(fake.calls)
    assert _ids(matching.top_matches([_jp()])) == ['b2', 'b4', 'b5']       # stale
    assert _ids(matching.top_matches([_jp()])) == ['b2', 'b4', 'b5']
    assert len(clock['started']) == 1 and len(fake.calls) == seen
    matching._refresh(clock['started'][0])
    assert fake.closed
    assert all(isinstance(p, list) for p in fake.calls[-1][1])            # psycopg needs lists
    seen = len(fake.calls)
    assert _ids(matching.top_matches([_jp()])) == ['b3']
    assert len(fake.calls) == seen and len(clock['started']) == 1


def test_failing_refresh_keeps_snapshot_and_backs_off(fake, clock):
    matching.top_matches([_jp()])
    clock['now'] += matching._SNAPSHOT_TTL
    matching.top_matches([_jp()])
    fake.fail = True
    matching._refresh(clock['started'][0])
    fake.fail = False
    assert _ids(matching.top_matches([_jp()])) == ['b2', 'b4', 'b5']
    clock['now'] += matching._REFRESH_RETRY - 1
    matching.top_matches([_jp()])
    assert len(clock['started']) == 1
    clock['now'] += 1
    matching.top_matches([_jp()])
    assert len(clock['started']) == 2


def test_empty_refresh_keeps_snapshot_and_retries_after_a_minute(fake, clock):
    matching.top_matches([_jp()])
    clock['now'] += matching._SNAPSHOT_TTL
    matching.top_matches([_jp()])
    good, fake.ids = fake.ids, []
    matching._refresh(clock['started'][0])
    fake.ids = good
    assert _ids(matching.top_matches([_jp()])) == ['b2', 'b4', 'b5']
    assert len(clock['started']) == 1
    clock['now'] += matching._REFRESH_RETRY
    matching.top_matches([_jp()])
    assert len(clock['started']) == 2


def test_empty_first_load_is_not_kept(fake):
    good, fake.ids = fake.ids, []
    assert matching.top_matches([_jp()]) == []
    fake.ids = good
    assert _ids(matching.top_matches([_jp()])) == ['b2', 'b4', 'b5']


def test_hung_refresh_is_given_up_on(fake, clock):
    matching.top_matches([_jp()])
    clock['now'] += matching._SNAPSHOT_TTL
    matching.top_matches([_jp()])               # started, never finishes
    clock['now'] += matching._REFRESH_RETRY + matching._REFRESH_STUCK - 1
    matching.top_matches([_jp()])
    assert len(clock['started']) == 1
    clock['now'] += 1
    matching.top_matches([_jp()])
    assert len(clock['started']) == 2


def test_warm_tag_sets_covers_the_vocabulary(fake):
    matching.warm_tag_sets()
    assert len(fake.calls) == 8               # snapshot + 7 axes
    seen = len(fake.calls)
    matching.top_matches([_use(), _brick(), make_tag('element', 'Courtyard'),
                          make_tag('built', 'built_only')])
    assert len(fake.calls) == seen


# -- views --------------------------------------------------------------------
RECOGNIZE = '/api/v1/taste/recognize/'
CARDS = '/api/v1/taste/cards/'


def _card(i):
    return {'canonical_bld_id': i, 'name': f'n-{i}'}


def _matches(*ids):
    return [{'canonical_bld_id': i, 'score': 3.0, 'matched_keys': [('country', 'Japan')],
             'hit': 1, 'total': 1} for i in ids]


class _Client:
    """DB-free client: force-authenticates an unsaved user through the real URL conf."""

    def __init__(self, authed):
        from rest_framework.test import APIClient
        self.c = APIClient()
        if authed:
            from django.contrib.auth.models import User
            self.c.force_authenticate(user=User(id=987654, username='taste-test'))

    def post(self, *a, **kw):
        return self.c.post(*a, **kw)


@pytest.fixture
def api_client():
    return _Client(False)


@pytest.fixture
def auth_client():
    from django.core.cache import cache
    cache.clear()
    return _Client(True)


class TestViews:
    def test_auth_required(self, api_client):
        assert api_client.post(RECOGNIZE, {'text': 'x'}, format='json').status_code in (401, 403)
        assert api_client.post(CARDS, {'tags': []}, format='json').status_code in (401, 403)

    @pytest.mark.parametrize('body', [
        {}, {'text': ''}, {'text': 5}, {'text': 'x' * 501},
        {'text': 'a', 'exclude_ids': 'x'}, {'text': 'a', 'exclude_ids': [1]},
        {'text': 'a', 'exclude_ids': ['b'] * 101},
    ])
    def test_recognize_400(self, auth_client, body):
        with mock.patch('apps.recommendation.views.taste_start.recognize_tags') as rec:
            r = auth_client.post(RECOGNIZE, body, format='json')
        assert r.status_code == 400
        rec.assert_not_called()

    @pytest.mark.parametrize('body', [
        {}, {'tags': 'x'}, {'tags': [{'axis': 'use'}]}, {'tags': [], 'exclude_ids': [3]},
    ])
    def test_cards_400(self, auth_client, body):
        assert auth_client.post(CARDS, body, format='json').status_code == 400

    def test_recognize_shape_and_order(self, auth_client):
        from apps.recommendation.taste_start import RecognitionResult
        tags = [make_tag('country', 'Japan')]
        res = RecognitionResult(tags=tags, source='jev', raw_probabilities={'a': 1})
        with mock.patch('apps.recommendation.views.taste_start.recognize_tags', return_value=res), \
                mock.patch('apps.recommendation.views.taste_start.matching.top_matches',
                           return_value=_matches('b2', 'a1', 'c3')) as tm, \
                mock.patch('apps.recommendation.views.taste_start.engine.get_buildings_by_ids',
                           return_value=[_card('a1'), _card('b2'), _card('c3')]):
            r = auth_client.post(RECOGNIZE, {'text': '일본', 'exclude_ids': ['z']}, format='json')
        assert r.status_code == 200
        body = r.json()
        assert body['source'] == 'jev'
        assert body['tags'][0]['axis'] == 'country'
        assert [c['card']['canonical_bld_id'] for c in body['cards']] == ['b2', 'a1', 'c3']
        assert body['cards'][0]['hit'] == 1 and body['cards'][0]['total'] == 1
        assert body['cards'][0]['matched_keys'] == [['country', 'Japan']]
        assert tm.call_args.kwargs['exclude_ids'] == ['z']

    def test_cards_endpoint_no_jev(self, auth_client):
        tag = make_tag('country', 'Japan').to_dict()
        with mock.patch('apps.recommendation.views.taste_start.recognize_tags') as rec, \
                mock.patch('apps.recommendation.views.taste_start.matching.top_matches',
                           return_value=_matches('a1')), \
                mock.patch('apps.recommendation.views.taste_start.engine.get_buildings_by_ids',
                           return_value=[_card('a1')]):
            r = auth_client.post(CARDS, {'tags': [tag]}, format='json')
        assert r.status_code == 200 and len(r.json()['cards']) == 1
        rec.assert_not_called()

    def test_no_want_tags_falls_back_to_diverse_random(self, auth_client):
        with mock.patch('apps.recommendation.views.taste_start.engine.get_diverse_random',
                        return_value=[_card('a1'), _card('b2'), _card('c3'), _card('d4')]) as dr:
            r = auth_client.post(CARDS, {'tags': [], 'exclude_ids': ['a1']}, format='json')
        assert r.status_code == 200
        cards = r.json()['cards']
        assert [c['card']['canonical_bld_id'] for c in cards] == ['b2', 'c3', 'd4']
        assert all(c['hit'] == 0 and c['total'] == 0 for c in cards)
        assert dr.call_args.kwargs['n'] == 4

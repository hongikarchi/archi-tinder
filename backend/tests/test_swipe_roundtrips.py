"""
test_swipe_roundtrips.py -- T2-4: fewer DB round trips on POST swipes/ without
changing results.

  1. Session save writes only changed fields; nothing mutated is lost.
  2. One session read per swipe (ownership/404 folded into the locked read).
  3. Duplicate idempotency_key is answered by the SwipeEvent unique constraint
     (no EXISTS pre-check) with an unchanged payload and no side effects.
"""
import re
import uuid
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

import apps.recommendation.views  # noqa: F401 -- load views first (services<->views import order)
from apps.recommendation.models import AnalysisSession, Project, SwipeEvent
from apps.recommendation.services import swipe_service
from tests.test_swipe import _apply_patches, _create_session, _stop_patches

_VIEW = 'apps.recommendation.views.swipe'


def _post(auth_client, session_id, bid='B00001', action='like', key='k1', **extra):
    payload = {'canonical_bld_id': bid, 'action': action, 'idempotency_key': key}
    payload.update(extra)
    patchers = _apply_patches()
    try:
        return auth_client.post(
            f'/api/v1/analysis/sessions/{session_id}/swipes/', payload, format='json')
    finally:
        _stop_patches(patchers)


def _session_updates(ctx):
    return [
        q['sql'] for q in ctx.captured_queries
        if q['sql'].lstrip().upper().startswith('UPDATE') and 'analysissession' in q['sql']
    ]


@pytest.mark.django_db
class TestSessionSavePersistsEveryMutation:

    def test_in_memory_session_equals_db_row_after_each_swipe(self, auth_client, user_profile):
        """Fails if any field mutated during a swipe is not in the save's update_fields."""
        project, session_id = _create_session(auth_client, user_profile, 'Persist All')
        captured = []
        real = swipe_service.handle_swipe_normal

        def spy(*a, **kw):
            res = real(*a, **kw)
            if isinstance(res, dict):
                captured.append(res['session'])
            return res

        plan = [('B00001', 'like'), ('B00002', 'dislike'), ('B00003', 'like'),
                ('B00004', 'like'), ('B00005', 'dislike'), ('B00006', 'like')]
        with patch(f'{_VIEW}.handle_swipe_normal', side_effect=spy):
            for i, (bid, action) in enumerate(plan):
                assert _post(auth_client, session_id, bid, action, f'persist_{i}').status_code == 200
                mem = captured[-1]
                db = AnalysisSession.objects.get(pk=session_id)
                for f in AnalysisSession._meta.concrete_fields:
                    assert getattr(mem, f.attname) == getattr(db, f.attname), (
                        f'swipe {i}: field {f.attname} mutated in memory but not persisted')

    def test_pool_columns_not_written_when_pool_not_refreshed(self, auth_client, user_profile):
        project, session_id = _create_session(auth_client, user_profile, 'No Pool Write')
        with patch('apps.recommendation.taste_start.session_pool.refresh_if_low',
                   return_value=False):
            with CaptureQueriesContext(connection) as ctx:
                assert _post(auth_client, session_id, 'B00001', 'like', 'np_1').status_code == 200
        updates = _session_updates(ctx)
        assert updates, 'expected one session UPDATE'
        for sql in updates:
            assert '"pool_ids"' not in sql and '"pool_scores"' not in sql
        assert any('"exposed_ids"' in s and '"current_round"' in s for s in updates)


@pytest.mark.django_db
class TestSingleSessionRead:

    def test_one_session_select_per_swipe(self, auth_client, user_profile):
        project, session_id = _create_session(auth_client, user_profile, 'One Read')
        with CaptureQueriesContext(connection) as ctx:
            assert _post(auth_client, session_id, 'B00001', 'like', 'one_1').status_code == 200
        selects = [
            q['sql'] for q in ctx.captured_queries
            if q['sql'].lstrip().upper().startswith('SELECT')
            and re.search(r'FROM "[a-z_]*analysissession"', q['sql'])
        ]
        assert len(selects) == 1, selects

    def test_other_users_session_is_404(self, auth_client, user_profile):
        from django.contrib.auth.models import User
        from apps.accounts.models import UserProfile
        other = UserProfile.objects.create(
            user=User.objects.create_user(username='other', email='o@test.com', password='x'),
            display_name='Other', handle='Other')
        project = Project.objects.create(user=other, name='Theirs', filters={})
        theirs = AnalysisSession.objects.create(user=other, project=project)
        resp = _post(auth_client, theirs.session_id, 'B00001', 'like', 'own_1')
        assert resp.status_code == 404
        assert resp.json() == {'detail': 'Session not found'}

    def test_unknown_session_is_404(self, auth_client, user_profile):
        resp = _post(auth_client, uuid.uuid4(), 'B00001', 'like', 'own_2')
        assert resp.status_code == 404
        assert resp.json() == {'detail': 'Session not found'}

    def test_completed_session_is_400_before_validation(self, auth_client, user_profile):
        project, session_id = _create_session(auth_client, user_profile, 'Completed')
        AnalysisSession.objects.filter(pk=session_id).update(status='completed')
        resp = _post(auth_client, session_id, 'B00001', 'bogus', 'done_1')
        assert resp.status_code == 400
        assert resp.json() == {'detail': 'Session already completed'}


@pytest.mark.django_db
class TestDuplicateViaUniqueConstraint:

    def test_duplicate_has_no_exists_precheck_and_no_side_effects(self, auth_client, user_profile):
        project, session_id = _create_session(auth_client, user_profile, 'Dup Constraint')
        first = _post(auth_client, session_id, 'B00001', 'like', 'dup_1')
        assert first.status_code == 200
        before = AnalysisSession.objects.get(pk=session_id)
        liked_before = list(Project.objects.get(pk=project.pk).liked_ids)

        with CaptureQueriesContext(connection) as ctx:
            dup = _post(auth_client, session_id, 'B00001', 'like', 'dup_1')
        assert dup.status_code == 200
        body = dup.json()
        assert body['detail'] == 'duplicate'
        assert body['accepted'] is True and body['can_continue'] is False
        assert body['next_image'] is None and body['confidence'] is None
        assert body['progress']['current_round'] == before.current_round

        after = AnalysisSession.objects.get(pk=session_id)
        for f in AnalysisSession._meta.concrete_fields:
            assert getattr(after, f.attname) == getattr(before, f.attname), f.attname
        assert Project.objects.get(pk=project.pk).liked_ids == liked_before
        assert SwipeEvent.objects.filter(session_id=session_id, idempotency_key='dup_1').count() == 1
        assert not _session_updates(ctx)
        assert not any('EXISTS' in q['sql'].upper() and 'swipeevent' in q['sql']
                       for q in ctx.captured_queries)

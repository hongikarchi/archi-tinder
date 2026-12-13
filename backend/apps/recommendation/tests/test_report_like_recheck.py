"""
test_report_like_recheck.py -- T1-c-1: server-side liked-count check for
POST projects/<id>/report/generate/ (optional `client_liked_count`).

time.sleep / time.monotonic are patched in the view module so no test waits.
"""
import itertools
from unittest.mock import patch

import pytest
from django.core.cache import cache

from apps.recommendation.models import Project
from apps.recommendation.report_signature import is_report_stale, liked_signature

V = 'apps.recommendation.views.reports'


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


def _project(user_profile, ids, **kw):
    return Project.objects.create(
        user=user_profile, name='B', liked_ids=[{'id': i, 'intensity': 1.0} for i in ids], **kw,
    )


def _post(client, project, body):
    return client.post(f'/api/v1/projects/{project.project_id}/report/generate/', body, format='json')


def _patches(fake_clock=None, sleep=None):
    ctx = [
        patch('apps.recommendation.services.generate_persona_report',
              return_value={'summary': 'r'}),
        patch(f'{V}.compute_axis_scores', return_value={'form': 0.1}),
        patch(f'{V}.evict_projects_list'),
        patch(f'{V}.evict_project_detail'),
        patch(f'{V}.evict_user_profile_detail'),
    ]
    return ctx


class _Clock:
    """Fake monotonic that advances 0.5 per call."""
    def __init__(self):
        self._c = itertools.count()

    def __call__(self):
        return next(self._c) * 0.5


@pytest.mark.django_db
class TestClientLikedCount:

    def test_equal_count_no_wait(self, auth_client, user_profile):
        project = _project(user_profile, ['B001', 'B002'])
        p = _patches()
        with p[0] as gen, p[1], p[2], p[3], p[4], patch(f'{V}.time.sleep') as sleep:
            resp = _post(auth_client, project, {'client_liked_count': 2})
        assert resp.status_code == 200
        sleep.assert_not_called()
        gen.assert_called_once()
        assert 'like_count_mismatch' not in resp.json()

    def test_server_catches_up_within_window(self, auth_client, user_profile):
        project = _project(user_profile, ['B001'])

        def late_like(_s):
            Project.objects.filter(pk=project.pk).update(
                liked_ids=[{'id': 'B001', 'intensity': 1.0}, {'id': 'B002', 'intensity': 1.0}],
            )

        p = _patches()
        with p[0] as gen, p[1], p[2], p[3], p[4], \
                patch(f'{V}.time.sleep', side_effect=late_like) as sleep, \
                patch(f'{V}.time.monotonic', _Clock()):
            resp = _post(auth_client, project, {'client_liked_count': 2})
        assert resp.status_code == 200
        sleep.assert_called_once()
        assert gen.call_args[0][0] == ['B001', 'B002']
        assert 'like_count_mismatch' not in resp.json()
        project.refresh_from_db()
        assert project.final_report['source_count'] == 2
        assert not is_report_stale(project.final_report, project.liked_ids)

    def test_never_catches_up_generates_then_late_like_is_stale(self, auth_client, user_profile):
        project = _project(user_profile, ['B001'])
        p = _patches()
        with p[0] as gen, p[1], p[2], p[3], p[4], \
                patch(f'{V}.time.sleep') as sleep, \
                patch(f'{V}.time.monotonic', _Clock()):
            resp = _post(auth_client, project, {'client_liked_count': 2})
        assert resp.status_code == 200
        assert resp.json()['like_count_mismatch'] is True
        assert sleep.call_count >= 1
        assert gen.call_args[0][0] == ['B001']
        project.refresh_from_db()
        assert not is_report_stale(project.final_report, project.liked_ids)

        # The missing like arrives afterwards -> stored report is stale.
        Project.objects.filter(pk=project.pk).update(
            liked_ids=[{'id': 'B001', 'intensity': 1.0}, {'id': 'B002', 'intensity': 1.0}],
        )
        project.refresh_from_db()
        assert is_report_stale(project.final_report, project.liked_ids)

    @pytest.mark.parametrize('body', [{}, {'client_liked_count': None},
                                      {'client_liked_count': 'x'}, {'client_liked_count': True},
                                      {'client_liked_count': -1}])
    def test_missing_or_invalid_field_unchanged(self, auth_client, user_profile, body):
        project = _project(user_profile, ['B001'])
        p = _patches()
        with p[0] as gen, p[1], p[2], p[3], p[4], patch(f'{V}.time.sleep') as sleep:
            resp = _post(auth_client, project, body)
        assert resp.status_code == 200
        sleep.assert_not_called()
        gen.assert_called_once()
        assert set(resp.json()) == {'final_report', 'axis_scores'}

    def test_first_generation_passes_disliked_ids(self, auth_client, user_profile):
        """First generation (regenerate absent) feeds disliked_ids like regeneration does."""
        project = _project(user_profile, ['B001'], disliked_ids=['D001', 'D002'])
        p = _patches()
        with p[0] as gen, p[1], p[2], p[3], p[4]:
            resp = _post(auth_client, project, {})
        assert resp.status_code == 200
        assert gen.call_args[0][1] == ['D001', 'D002']

    def test_duplicate_request_does_not_run_the_recheck_wait(self, auth_client, user_profile):
        project = _project(user_profile, ['B001'])
        cache.set(f'report_generate_lock:{project.project_id}', 'leader', 60)
        with patch(f'{V}.REPORT_WAIT_BUDGET', 0), patch(f'{V}.time.sleep') as sleep, \
                patch('apps.recommendation.services.generate_persona_report') as gen:
            resp = _post(auth_client, project, {'client_liked_count': 5})
        assert resp.status_code == 202
        sleep.assert_not_called()
        gen.assert_not_called()

    def test_behind_follower_accepts_leader_report_of_later_likes(self, auth_client, user_profile):
        project = _project(user_profile, ['B001'])
        lock = f'report_generate_lock:{project.project_id}'
        cache.set(lock, 'leader', 60)
        both = [{'id': 'B001', 'intensity': 1.0}, {'id': 'B002', 'intensity': 1.0}]

        def leader_finishes(_s):
            Project.objects.filter(pk=project.pk).update(liked_ids=both, final_report={
                'summary': 'r', 'generation_id': 'g2',
                'source_signature': liked_signature(['B001', 'B002']),
            })
            cache.delete(lock)

        with patch(f'{V}.time.sleep', side_effect=leader_finishes):
            resp = _post(auth_client, project, {'client_liked_count': 2})
        assert resp.status_code == 200
        assert resp.json()['final_report']['generation_id'] == 'g2'

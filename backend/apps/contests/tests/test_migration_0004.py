"""
test_migration_0004.py -- published_at backfill (published rows <- created_at) and reverse.
"""
from datetime import timedelta

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

BEFORE = [('contests', '0003_contest_published_has_source')]
AFTER = [('contests', '0004_contest_apply_start_published_at')]


def _migrate(target):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(target)
    return executor.loader.project_state(target).apps


@pytest.mark.django_db(transaction=True)
def test_backfill_and_reverse():
    try:
        old_apps = _migrate(BEFORE)
        Contest = old_apps.get_model('contests', 'Contest')
        deadline = timezone.now() + timedelta(days=5)
        pub = Contest.objects.create(
            title='pub', organizer='o', source_url='https://example.com/',
            submission_deadline=deadline, status='published')
        pend = Contest.objects.create(
            title='pend', organizer='o', submission_deadline=deadline, status='pending')

        new_apps = _migrate(AFTER)
        Contest = new_apps.get_model('contests', 'Contest')
        pub_row = Contest.objects.get(pk=pub.pk)
        assert pub_row.published_at == pub_row.created_at
        assert Contest.objects.get(pk=pend.pk).published_at is None
        assert pub_row.apply_start_at is None

        _migrate(BEFORE)  # reverse runs clear_published_at, then drops the columns
    finally:
        _migrate(AFTER)

"""
test_published_at.py -- Contest.published_at = first publish time, every write path.
"""
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.contests.models import Contest

OFFICIAL = 'https://example.com/official'


def _contest(**kw):
    defaults = dict(
        title='C', organizer='Org', source_url=OFFICIAL,
        submission_deadline=timezone.now() + timedelta(days=10),
        status=Contest.STATUS_PENDING,
    )
    defaults.update(kw)
    return Contest(**defaults)


def _saved(**kw):
    c = _contest(**kw)
    c.save()
    return c


def _stored(c):
    return Contest.objects.filter(pk=c.pk).values_list('published_at', flat=True).get()


@pytest.mark.django_db
class TestSave:
    def test_create_published_sets(self):
        c = _saved(status=Contest.STATUS_PUBLISHED)
        assert c.published_at is not None
        assert _stored(c) == c.published_at

    def test_create_pending_and_hidden_leave_null(self):
        assert _stored(_saved()) is None
        assert _stored(_saved(status=Contest.STATUS_HIDDEN)) is None

    def test_explicit_value_kept(self):
        when = timezone.now() - timedelta(days=30)
        c = _saved(status=Contest.STATUS_PUBLISHED, published_at=when)
        assert _stored(c) == when

    def test_update_fields_save_writes_published_at(self):
        c = _saved()
        c.status = Contest.STATUS_PUBLISHED
        c.save(update_fields=['status'])
        assert _stored(c) is not None

    def test_republish_keeps_first_time(self):
        c = _saved(status=Contest.STATUS_PUBLISHED)
        first = _stored(c)
        c.status = Contest.STATUS_HIDDEN
        c.save()
        c.status = Contest.STATUS_PUBLISHED
        c.save()
        assert _stored(c) == first

    def test_stale_instance_does_not_reset(self):
        c = _saved()
        stale = Contest.objects.get(pk=c.pk)
        c.status = Contest.STATUS_PUBLISHED
        c.save()
        first = _stored(c)
        stale.status = Contest.STATUS_PUBLISHED
        stale.save(update_fields=['status'])
        assert _stored(c) == first
        stale.title = 'renamed'
        stale.save()  # full save of a stale NULL must not clear it
        assert _stored(c) == first


@pytest.mark.django_db
class TestQuerySetUpdate:
    def test_update_publish_sets_only_null_rows(self):
        old = timezone.now() - timedelta(days=5)
        fresh = _saved()
        before = _saved(status=Contest.STATUS_PUBLISHED, published_at=old)
        Contest.objects.filter(pk=before.pk).update(status=Contest.STATUS_HIDDEN)
        Contest.objects.filter(pk__in=[fresh.pk, before.pk]).update(
            status=Contest.STATUS_PUBLISHED)
        assert _stored(fresh) is not None
        assert _stored(before) == old

    def test_update_explicit_value_never_overwrites(self):
        old = timezone.now() - timedelta(days=5)
        c = _saved(status=Contest.STATUS_PUBLISHED, published_at=old)
        Contest.objects.filter(pk=c.pk).update(published_at=timezone.now())
        Contest.objects.filter(pk=c.pk).update(published_at=None)
        Contest.objects.filter(pk=c.pk).update(status=Contest.STATUS_PUBLISHED, published_at=None)
        assert _stored(c) == old

    def test_update_publish_with_none_still_sets(self):
        c = _saved()
        Contest.objects.filter(pk=c.pk).update(status=Contest.STATUS_PUBLISHED, published_at=None)
        assert _stored(c) is not None

    def test_update_non_publish_does_not_set(self):
        c = _saved()
        Contest.objects.filter(pk=c.pk).update(status=Contest.STATUS_HIDDEN)
        Contest.objects.filter(pk=c.pk).update(title='x')
        assert _stored(c) is None


@pytest.mark.django_db
class TestBulk:
    def test_bulk_create_published_sets(self):
        rows = Contest.objects.bulk_create([
            _contest(title='a', status=Contest.STATUS_PUBLISHED),
            _contest(title='b'),
        ])
        a, b = (Contest.objects.get(title=t) for t in ('a', 'b'))
        assert a.published_at is not None
        assert b.published_at is None
        assert rows[0].published_at is not None

    def test_bulk_create_upsert_stamps_and_keeps(self):
        old = timezone.now() - timedelta(days=5)
        was_pending = _saved(import_key='k1')
        was_published = _saved(import_key='k2', status=Contest.STATUS_PUBLISHED, published_at=old)
        Contest.objects.filter(pk=was_published.pk).update(status=Contest.STATUS_HIDDEN)
        Contest.objects.bulk_create(
            [
                _contest(import_key='k1', status=Contest.STATUS_PUBLISHED),
                _contest(import_key='k2', status=Contest.STATUS_PUBLISHED),
                _contest(import_key='k3', status=Contest.STATUS_PUBLISHED),
            ],
            update_conflicts=True, unique_fields=['import_key'],
            update_fields=['status', 'source_url'],
        )
        assert _stored(was_pending) is not None
        assert _stored(was_published) == old
        assert Contest.objects.get(import_key='k3').published_at is not None

    def test_bulk_create_upsert_rejects_published_at(self):
        with pytest.raises(ValidationError) as exc:
            Contest.objects.bulk_create(
                [_contest(import_key='k1', status=Contest.STATUS_PUBLISHED)],
                update_conflicts=True, unique_fields=['import_key'],
                update_fields=['status', 'source_url', 'published_at'],
            )
        assert 'published_at' in exc.value.error_dict

    def test_bulk_update_rejects_published_at(self):
        c = _saved(status=Contest.STATUS_PUBLISHED)
        c.published_at = None
        with pytest.raises(ValidationError) as exc:
            Contest.objects.bulk_update([c], ['published_at'])
        assert 'published_at' in exc.value.error_dict
        assert _stored(c) is not None

    def test_bulk_update_publish_sets_and_keeps(self):
        old = timezone.now() - timedelta(days=5)
        fresh = _saved(title='fresh')
        kept = _saved(title='kept', status=Contest.STATUS_PUBLISHED, published_at=old)
        Contest.objects.filter(pk=kept.pk).update(status=Contest.STATUS_HIDDEN)
        objs = list(Contest.objects.filter(pk__in=[fresh.pk, kept.pk]))
        for o in objs:
            o.status = Contest.STATUS_PUBLISHED
        Contest.objects.bulk_update(objs, ['status'])
        assert _stored(fresh) is not None
        assert _stored(kept) == old

"""Edge cases of apps.pagination.paginate_queryset (no database needed)."""
from types import SimpleNamespace

import pytest

from apps.pagination import paginate_queryset


class _FakeQuerySet:
    def __init__(self, size):
        self.rows = list(range(size))
        self.calls = []

    def count(self):
        self.calls.append('count')
        return len(self.rows)

    def __getitem__(self, window):
        self.calls.append('slice')
        return self.rows[window]


def _paginate(params, size=30):
    qs = _FakeQuerySet(size)
    request = SimpleNamespace(query_params=params)
    items, meta = paginate_queryset(qs, request, default_size=10, max_size=20)
    assert qs.calls == ['count', 'slice']
    return items, meta


@pytest.mark.parametrize('raw, page', [(None, 1), ('0', 1), ('-3', 1), ('abc', 1), ('2', 2)])
def test_page_values(raw, page):
    params = {} if raw is None else {'page': raw}
    assert _paginate(params)[1]['page'] == page


@pytest.mark.parametrize('raw, page_size', [
    (None, 10), ('0', 1), ('-3', 1), ('abc', 10), ('', 10), ('9999', 20), ('5', 5),
])
def test_page_size_values(raw, page_size):
    params = {} if raw is None else {'page_size': raw}
    items, meta = _paginate(params)
    assert meta['page_size'] == page_size
    assert len(items) == page_size


@pytest.mark.parametrize('page, items, has_more', [
    ('2', list(range(10, 20)), True),
    ('3', list(range(20, 30)), False),
    ('4', [], False),
])
def test_items_and_meta(page, items, has_more):
    got, meta = _paginate({'page': page})
    assert got == items
    assert list(meta.items()) == [
        ('page', int(page)), ('page_size', 10), ('has_more', has_more), ('total', 30),
    ]

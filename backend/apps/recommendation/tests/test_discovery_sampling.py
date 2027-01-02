"""The Discovery samples reach the whole buildings table, also its end, where new buildings are (#687)."""
import os
from unittest.mock import patch

import pytest
from django.conf import settings
from django.db import connection

from apps.recommendation import discovery_feed, discovery_pool
from tests.database import ON_POSTGRES

pytestmark = [
    pytest.mark.skipif(os.environ.get(ON_POSTGRES) != '1', reason='needs TABLESAMPLE'),
    pytest.mark.django_db,
]


@pytest.mark.parametrize('draw', [
    lambda: discovery_feed._fetch_candidates([], None, 15),
    discovery_pool.build_pool,
], ids=['feed', 'pool'])
def test_sample_is_drawn_from_the_whole_table(draw, monkeypatch):
    monkeypatch.setitem(settings.RECOMMENDATION, 'discovery_pool_size', 120)
    # About 500 of the 1,000 rows are sampled for 120 places, so the limit has much to cut off.
    monkeypatch.setitem(settings.RECOMMENDATION, 'discovery_tablesample_pct', 50.0)
    for module in (discovery_feed, discovery_pool):
        monkeypatch.setattr(module, '_dj_connections', {'buildings': connection})
    with connection.cursor() as cur:
        # The filler spreads the rows over some 200 pages: TABLESAMPLE SYSTEM picks whole pages.
        cur.execute("""
            CREATE TABLE canonical_v2_buildings AS
            SELECT 'bld_' || lpad(i::text, 6, '0') AS canonical_bld_id, true AS is_publishable,
                   '[1,2]' AS embedding, repeat('x', 1500) AS filler
            FROM generate_series(1, 1000) AS i""")
    with patch('apps.recommendation.engine.get_buildings_by_ids'):
        ids = [row['canonical_bld_id'] for row in draw()]
    assert len(ids) == 120
    # The last 40 % of the rows give about 48 of the 120; cut off in table order they give none.
    assert sum(i > 'bld_000600' for i in ids) > 20

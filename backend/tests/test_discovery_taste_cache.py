"""
test_discovery_taste_cache.py — unit tests for recommendation.caches.

Tests:
- test_evict_clears_cache — evict_taste(profile_id) removes the cache entry.
"""
import numpy as np
import pytest

from django.core.cache import cache


@pytest.fixture(autouse=True)
def _clear_cache():
    """Clear the Django cache before and after every test."""
    cache.clear()
    yield
    cache.clear()


def _fake_vec():
    """Return a reproducible float64 ndarray (384,) shaped like a taste vector."""
    rng = np.random.default_rng(0)
    v = rng.standard_normal(384)
    return v / np.linalg.norm(v)


# ---------------------------------------------------------------------------
# Eviction: evict_taste clears the cache entry
# ---------------------------------------------------------------------------

def test_evict_clears_cache():
    """evict_taste(profile_id) removes the taste key from the cache."""
    from apps.recommendation.caches import evict_taste, _taste_key

    profile_id = 7
    pre_vec = _fake_vec().astype(np.float32)

    cache.set(_taste_key(profile_id), pre_vec.tobytes(), 300)
    assert cache.get(_taste_key(profile_id)) is not None, 'Pre-condition: cache should have entry'

    evict_taste(profile_id)

    assert cache.get(_taste_key(profile_id)) is None, 'Post-evict: cache entry should be gone'

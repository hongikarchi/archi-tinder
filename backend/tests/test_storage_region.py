"""R2_REGION: 'auto' unless set (Cloudflare R2, as on Railway); on AWS S3 the bucket's region."""
import runpy
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import override_settings

from apps.accounts.storage import _delete_r2, _store_r2
from apps.works.storage import generate_presigned_put
from config import settings as settings_module

STORE = {
    'R2_ENDPOINT_URL': 'https://store.example.com', 'R2_ACCESS_KEY_ID': 'key', 'R2_SECRET_ACCESS_KEY': 'secret',
    'R2_AVATAR_BUCKET': 'avatars', 'R2_WORKS_BUCKET': 'works', 'WORKS_R2_ENABLED': True,
}


@pytest.mark.parametrize('env, region', [(None, 'auto'), ('ap-northeast-2', 'ap-northeast-2')])
def test_region_reaches_every_client(monkeypatch, env, region):
    if env:
        monkeypatch.setenv('R2_REGION', env)
    else:
        monkeypatch.delenv('R2_REGION', raising=False)
    from_env = runpy.run_path(settings_module.__file__)['R2_REGION']
    assert from_env == region

    with override_settings(R2_REGION=from_env, **STORE):
        with patch('boto3.client') as client:
            _store_r2(b'x', 'avatars/x.webp')
            _delete_r2('avatars/x.webp')
        assert [c.kwargs['region_name'] for c in client.call_args_list] == [region, region]

        # Signed locally by the real boto3: the region is part of the signature.
        url = generate_presigned_put('works/1/x.webp', 'image/webp')['url']
    assert parse_qs(urlsplit(url).query)['X-Amz-Credential'][0].split('/')[2] == region

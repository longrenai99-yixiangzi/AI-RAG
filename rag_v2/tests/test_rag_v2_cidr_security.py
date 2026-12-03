import os
from dataclasses import replace
from types import SimpleNamespace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault('RAG_V2_SKIP_DEFAULT_APP', '1')

from rag_v2 import config
from rag_v2 import server


@pytest.fixture
def guarded_app(tmp_path, monkeypatch):
    monkeypatch.setattr(config, '_user_environment_value', lambda name: None)
    monkeypatch.setenv('RAG_API_KEY', 'LOCAL_TEST_ONLY')
    monkeypatch.setattr(server, 'HybridRetriever', lambda settings, models: SimpleNamespace(_docs=[], _vectors=None))
    settings = replace(config.Settings.load(data_dir=tmp_path), allowed_cidrs='10.0.0.0/8',
                       trusted_proxy_cidrs='127.0.0.1/32', admin_default_password='synthetic-admin',
                       user_default_password='synthetic-user')
    return server.create_app(settings, model_manager=object(), llm_client=object())


def test_untrusted_client_cannot_forge_forwarded_address(guarded_app):
    with TestClient(guarded_app, client=('203.0.113.10', 40000)) as client:
        assert client.get('/health').status_code == 403
        assert client.get('/health', headers={'X-Forwarded-For': '10.0.0.10'}).status_code == 403


def test_direct_internal_client_ignores_untrusted_forwarded_header(guarded_app):
    with TestClient(guarded_app, client=('10.1.2.3', 40000)) as client:
        assert client.get('/health', headers={'X-Forwarded-For': '8.8.8.8'}).status_code == 200


def test_trusted_proxy_checks_rightmost_untrusted_address(guarded_app):
    with TestClient(guarded_app, client=('127.0.0.1', 40000)) as client:
        assert client.get('/health', headers={'X-Forwarded-For': '10.0.0.10'}).status_code == 200
        assert client.get('/health', headers={'X-Forwarded-For': '8.8.8.8'}).status_code == 403
        assert client.get('/health', headers={'X-Forwarded-For': '10.0.0.10, 203.0.113.10'}).status_code == 403
        assert client.get('/health', headers={'X-Forwarded-For': 'not-an-ip'}).status_code == 403


def test_packaged_launchers_disable_server_proxy_rewriting():
    root = Path(__file__).resolve().parents[1]
    assert '--no-proxy-headers' in (root / 'start_v2.cmd').read_text(encoding='utf-8')
    assert '--no-proxy-headers' in (root / 'deploy/Dockerfile').read_text(encoding='utf-8')

from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.trial.candidate_platform import create_candidate_app


def test_candidate_app_exposes_local_state_but_keeps_management_closed(tmp_path, monkeypatch):
    from app.trial import source_progress

    monkeypatch.setattr(source_progress, 'processing_progress', lambda *_: {'items': []})
    candidate = SimpleNamespace(candidate_hash='a' * 64, records=[], manifest={},
                                sources=lambda **_: {'total': 0, 'items': []})
    app = create_candidate_app(tmp_path / 'state.json', candidate, administrator_enabled=False)
    with TestClient(app) as client:
        state = client.get('/api/platform/state')
        assert state.status_code == 200
        assert state.json()['runtime']['ready'] is True
        assert state.json()['runtime']['model_http_enabled'] is False
        denied = client.post('/api/platform/sources', json={}, headers={'X-Platform-Request': '1'})
        assert denied.status_code == 403

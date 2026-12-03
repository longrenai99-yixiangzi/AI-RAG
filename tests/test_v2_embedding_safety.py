import numpy as np
import pytest

from rag_v2 import patch_embeddings_incremental as module


def test_embedding_adapter_uses_explicit_endpoint_without_network(monkeypatch):
    seen = {}
    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {'data': [{'index': 0, 'embedding': [3.0, 4.0]}]}
    class Client:
        def __init__(self, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def post(self, url, json):
            seen.update(url=url, payload=json)
            return Response()
    monkeypatch.setattr(module.httpx, 'Client', Client)
    vector = module.embed_batch(['synthetic'], url='http://example.invalid/embeddings', model='synthetic')
    assert seen['url'] == 'http://example.invalid/embeddings'
    assert seen['payload'] == {'input': ['synthetic'], 'model': 'synthetic'}
    assert np.allclose(vector[0], [0.6, 0.8], atol=0.001)


def test_new_matrix_never_overwrites_existing_output(tmp_path):
    out = tmp_path / 'vectors.npy'
    out.write_bytes(b'existing')
    with pytest.raises(FileExistsError):
        module.write_new_matrix(out, np.ones((1, 2), dtype=np.float16))
    assert out.read_bytes() == b'existing'
    assert (tmp_path / 'vectors.npy.tmp').is_file()


def test_new_matrix_can_be_created(tmp_path):
    out = tmp_path / 'vectors.npy'
    values = np.asarray([[1.0, 0.0]], dtype=np.float16)
    module.write_new_matrix(out, values)
    assert np.array_equal(np.load(out), values)
    assert not (tmp_path / 'vectors.npy.tmp').exists()

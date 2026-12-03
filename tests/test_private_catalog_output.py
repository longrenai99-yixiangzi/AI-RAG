import json
from types import SimpleNamespace

import pytest

from rag_v2.scripts import sync_knowledge_contract as v2_sync
from scripts import sync_knowledge_contract as legacy_sync


@pytest.mark.parametrize(('module', 'variable'), [(v2_sync, 'RAG_V2_CATALOG_OUTPUT'), (legacy_sync, 'RAG_CATALOG_OUTPUT')])
def test_catalog_output_is_private_and_never_overwrites(module, variable, tmp_path, monkeypatch):
    monkeypatch.setenv('RAG_VAULT_PATH', str(tmp_path))
    monkeypatch.setattr(module, 'build_snapshot', lambda _: {'records': [], 'summary': {}})
    if module is legacy_sync:
        monkeypatch.setattr(module.Settings, 'load', lambda: SimpleNamespace(vault_root=tmp_path))
    monkeypatch.delenv(variable, raising=False)
    with pytest.raises(RuntimeError, match=variable):
        module.main()
    monkeypatch.setenv(variable, str(module.ROOT / 'forbidden.json'))
    with pytest.raises(ValueError, match='outside the repository'):
        module.main()
    output = tmp_path / 'catalog.json'
    monkeypatch.setenv(variable, str(output))
    module.main()
    assert json.loads(output.read_text(encoding='utf-8'))['records'] == []
    with pytest.raises(FileExistsError):
        module.main()

import importlib


def test_import_does_not_override_process_accelerator_or_require_private_inputs(monkeypatch):
    monkeypatch.delenv('RAG_PRIVATE_PROJECT_MARKERS', raising=False)
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '7')
    monkeypatch.setenv('HF_HUB_OFFLINE', '0')
    module = importlib.import_module('scripts.run_source_completion_trial')
    importlib.reload(module)
    assert __import__('os').environ['CUDA_VISIBLE_DEVICES'] == '7'
    assert __import__('os').environ['HF_HUB_OFFLINE'] == '0'

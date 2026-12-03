import hashlib
import json
import os
import subprocess
import sys


def test_alternate_base_stops_before_workflow(tmp_path):
    values = {'m0080': '120', 'm0078': '3'}
    config = tmp_path / 'private.json'
    config.write_text(json.dumps(values), encoding='utf-8')
    env = os.environ.copy()
    env['RAG_PRIVATE_PROJECT_MARKERS'] = str(config)
    env['RAG_PRIVATE_PROJECT_MARKERS_SHA256'] = hashlib.sha256(config.read_bytes()).hexdigest()
    env['RAG_V2_REVIEW_WIKI_DIR'] = str(tmp_path)
    env['RAG_API_KEY'] = 'LOCAL_TEST_ONLY'
    result = subprocess.run([sys.executable, '-m', 'rag_v2.ingest_drawing_review_cards', '--allow-any-base'],
                            env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode != 0
    assert 'Alternate baselines are disabled' in result.stderr
    assert not list(tmp_path.glob('*.sqlite'))
    assert not list(tmp_path.glob('*.npy'))

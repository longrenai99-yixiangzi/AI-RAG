"""Generate the V2 frontend catalog from an explicitly configured local vault."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.sync_knowledge_contract import build_snapshot


def load_technical_topics(path: Path) -> list[dict]:
    topics = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(topics, list) or any(
        not isinstance(item, dict) or not isinstance(item.get('name'), str) or not item['name'].strip()
        or type(item.get('sourceCount')) is not int or item['sourceCount'] < 0 for item in topics
    ):
        raise ValueError('Invalid private technical topics')
    if len({item['name'] for item in topics}) != len(topics):
        raise ValueError('Duplicate private technical topic')
    return [{'name': item['name'], 'sourceCount': item['sourceCount']} for item in topics]


def main() -> None:
    vault = os.environ.get('RAG_VAULT_PATH')
    if not vault:
        raise RuntimeError('RAG_VAULT_PATH must be explicitly configured')
    output = os.environ.get('RAG_V2_CATALOG_OUTPUT')
    if not output:
        raise RuntimeError('RAG_V2_CATALOG_OUTPUT must point to a new private file outside the repository')
    target = Path(output)
    if not target.is_absolute() or target.resolve().is_relative_to(ROOT.resolve()):
        raise ValueError('Private catalog output must be absolute and outside the repository')
    if target.exists():
        raise FileExistsError('Private catalog output already exists')
    snapshot = build_snapshot(Path(vault))
    topics_path = os.environ.get('RAG_V2_TECH_TOPICS')
    if topics_path:
        snapshot['technical_topics'] = load_technical_topics(Path(topics_path))
    with target.open('x', encoding='utf-8') as stream:
        json.dump(snapshot, stream, ensure_ascii=False, separators=(',', ':'))
    print(json.dumps(snapshot['summary'], ensure_ascii=False))


if __name__ == '__main__':
    main()

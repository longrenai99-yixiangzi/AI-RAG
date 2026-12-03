import json

import pytest

from rag_v2.scripts.sync_knowledge_contract import load_technical_topics


def test_technical_topics_use_explicit_local_data(tmp_path):
    path = tmp_path / 'topics.json'
    data = [{'name': '示例分类', 'sourceCount': 2, 'ignored': 'not exported'}]
    path.write_text(json.dumps(data), encoding='utf-8')
    assert load_technical_topics(path) == [{'name': '示例分类', 'sourceCount': 2}]


@pytest.mark.parametrize('data', [
    [{'name': 'x', 'sourceCount': -1}],
    [{'name': 'x', 'sourceCount': True}],
    [{'name': 'x', 'sourceCount': 1}, {'name': 'x', 'sourceCount': 2}],
])
def test_invalid_technical_topics_are_rejected(tmp_path, data):
    path = tmp_path / 'topics.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(ValueError):
        load_technical_topics(path)

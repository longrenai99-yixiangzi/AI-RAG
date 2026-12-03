import json

import pytest

from app.answer_engine.llm.grounded_concise import render_concise


def test_concise_answer_requires_an_exact_bound_quote():
    text = '协调会应记录责任人。'
    units = [{'unit_id': 'U1', 'source_id': 'S1', 'text': text, 'file_name': '合成制度.md', 'location': 'P1', 'context_unit_id': None}]
    citations = [{'citation_id': 'S1', 'source_id': 'S1', 'source_path': 'synthetic/demo.md', 'file_name': '合成制度.md', 'excerpt': text, 'answer_usage': 'PRIMARY'}]

    def reply(quote):
        return json.dumps({'status': 'ANSWERED', 'claims': [{'text': quote, 'evidence_ids': ['U1'], 'support_quotes': [quote]}], 'gaps': []}, ensure_ascii=False)

    assert render_concise(reply(text), units, citations, '协调会如何记录？')['answer_status'] == 'MODEL_CONCISE_DRAFT'
    with pytest.raises(ValueError):
        render_concise(reply('协调会不必记录责任人。'), units, citations, '协调会如何记录？')

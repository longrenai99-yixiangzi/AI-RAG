from types import SimpleNamespace

import pytest

from app.retrieval.reranker_provider import BGERerankerProvider


def test_oversized_pair_fails_before_scoring(tmp_path):
    calls = []
    provider = BGERerankerProvider(tmp_path, max_length=8)
    provider.model = SimpleNamespace(
        tokenizer=lambda question, passage, **kwargs: {'input_ids': list(range(len(passage)))},
        compute_score=lambda pairs, **kwargs: calls.append(pairs) or [1.0],
    )
    assert provider.score('q', ['short']) == [1.0]
    with pytest.raises(ValueError, match='explicit token budget'):
        provider.score('q', ['x' * 9])
    assert calls == [[['q', 'short']]]

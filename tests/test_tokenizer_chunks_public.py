import pytest

from app.chunker import tokenizer_bounded_chunks
from app.domain import Chunk


class CharacterTokenizer:
    def num_special_tokens_to_add(self, pair=False):
        return 2

    def encode(self, text, add_special_tokens=True):
        return [0] * (len(text) + (2 if add_special_tokens else 0))

    def __call__(self, text, **kwargs):
        return {'offset_mapping': [(i, i + 1) for i in range(len(text))]}


def test_split_preserves_complete_original_and_token_budget():
    text = '甲乙丙丁。戊己庚辛。'
    chunk = Chunk('C1', 'D1', 0, 'synthetic.md', 'synthetic.md', text, '', {})
    result = tokenizer_bounded_chunks([chunk], CharacterTokenizer(), max_tokens=8)
    assert ''.join(item.text for item in result) == text
    assert all(item.location['encoding_token_count'] <= 8 for item in result)
    assert [(item.location['encoding_char_start'], item.location['encoding_char_end']) for item in result] == [(0, 5), (5, 10)]


def test_empty_offsets_do_not_silently_discard_text():
    class BrokenTokenizer(CharacterTokenizer):
        def __call__(self, text, **kwargs):
            return {'offset_mapping': []}

    chunk = Chunk('C1', 'D1', 0, 'synthetic.md', 'synthetic.md', 'abcdefghi', '', {})
    with pytest.raises(ValueError, match='no usable offsets'):
        tokenizer_bounded_chunks([chunk], BrokenTokenizer(), max_tokens=8)


def test_special_tokens_cannot_consume_the_entire_budget():
    chunk = Chunk('C1', 'D1', 0, 'synthetic.md', 'synthetic.md', 'abc', '', {})
    with pytest.raises(ValueError, match='no room for content'):
        tokenizer_bounded_chunks([chunk], CharacterTokenizer(), max_tokens=2)

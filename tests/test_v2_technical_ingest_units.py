from rag_v2.ingest_tech_md_zip import PHONE_RE, chunk_markdown, parse_yaml_frontmatter


def test_frontmatter_is_separate_from_body():
    fields, body = parse_yaml_frontmatter('---\ntitle: 示例\nyear: 2026\n---\n正文')
    assert fields == {'title': '示例', 'year': '2026'}
    assert body == '正文'


def test_long_markdown_keeps_expected_overlap():
    body = '甲' * 900 + '乙' * 100
    chunks = chunk_markdown(body, '示例')
    assert len(chunks) == 2
    assert chunks[0]['text'] == '甲' * 900
    assert chunks[1]['text'] == '甲' * 120 + '乙' * 100


def test_phone_pattern_does_not_match_inside_longer_numbers():
    phone = '138' + '0000' + '0000'
    assert PHONE_RE.sub('[masked]', phone) == '[masked]'
    assert PHONE_RE.sub('[masked]', '9' + phone) == '9' + phone

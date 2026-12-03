import hashlib

from app.retrieval.named_source_scope import named_titles, resolve_named_scope


def test_named_scope_checks_exact_version_and_original_bytes(tmp_path):
    source = tmp_path / 'demo.pdf'
    source.write_bytes(b'synthetic source')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    documents = {'D1': {'file_name': 'demo.pdf', 'source_path': str(source), 'source_version': digest}}
    assert resolve_named_scope('《demo.pdf》的内容？', documents)['status'] == 'NAMED_SOURCE_VERSION_MATCHED'
    source.write_bytes(b'changed synthetic source')
    assert resolve_named_scope('《demo.pdf》的内容？', documents)['status'] == 'SOURCE_SCOPE_MISSING'


def test_named_scope_does_not_silently_pick_a_version(tmp_path):
    first = tmp_path / 'first' / 'demo.pdf'
    second = tmp_path / 'second' / 'demo.pdf'
    first.parent.mkdir(); second.parent.mkdir()
    first.write_bytes(b'version one'); second.write_bytes(b'version two')
    documents = {str(i): {'file_name': 'demo.pdf', 'source_path': str(p), 'source_version': hashlib.sha256(p.read_bytes()).hexdigest()} for i, p in enumerate((first, second))}
    assert resolve_named_scope('《demo.pdf》的内容？', documents)['status'] == 'CONFLICTING_EVIDENCE'
    assert named_titles('《目录《示例》文件》内容') == ['目录《示例》文件']

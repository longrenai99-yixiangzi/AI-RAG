"""Base-index named selectors cannot see incremental sources; complete them here.

`resolve_named_scope` only searches the base candidate catalog. An ACTIVE
incremental job is not part of that catalog, so asking about a document that
really is in the library still returns "Named document is not in this candidate
catalog" and the answer layer downgrades the only correct card to background.

This module resolves the selector against ACTIVE incremental jobs instead. It
stays silent unless exactly one 《》 title matches exactly one ACTIVE job, so a
question that resolves in the base catalog is never touched.
"""

from app.retrieval.named_source_scope import file_key, named_titles, path_key

import re


def _stem(name):
    return file_key(name, stem=True)


def _tail(name):
    """后缀比对用的尾串：去掉文件名末尾的分隔符与括号，`…使用说明-.pdf` 才能对上《使用说明》。"""
    value = _stem(name)
    return re.sub(r'[-—_·、.．,，:：;；()（）\[\]【】\s]+$', '', value)


def resolve(question, jobs, records):
    titles = named_titles(question)
    if not titles or len(titles) != 1:
        return None
    key = _tail(titles[0])
    if not key:
        return None
    active = [j for j in jobs if j.get('status') == 'ACTIVE' and j.get('file_name') and j.get('sha256')]
    hits = [j for j in active if _stem(j['file_name']) == _stem(titles[0])]
    if not hits:
        # v8 F-B3：《使用说明》这类简称是全名的后缀，等号匹配永远命不中，导致整册进不了候选。
        # 只在唯一命中时补齐，多份同后缀一律不动。
        hits = [j for j in active if key and _tail(j['file_name']).endswith(key)]
    if len(hits) != 1:
        return None
    job = hits[0]
    paths = sorted({
        path_key(r['source_path'])
        for r in records
        if r.get('source_id') == job.get('source_id') and r.get('source_path')
    })
    if not paths:
        return None
    return {
        'status': 'NAMED_SOURCE_VERSION_MATCHED',
        'allowed_paths': paths,
        'bindings': [{
            'title': titles[0],
            'source_version': job['sha256'],
            'available_paths': paths,
            'unavailable_paths': [],
        }],
        'scope_layer': 'INCREMENTAL_ACTIVE_JOB',
        'source_id': job['source_id'],
        'file_name': job['file_name'],
    }

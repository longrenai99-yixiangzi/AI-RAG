from __future__ import annotations

import math
import re
import uuid

from .domain import Chunk, SourceBlock


def estimate_tokens(text: str) -> int:
    """A conservative local estimate; no tokenizer download is needed for chunking."""
    cjk = len(re.findall(r"[\u3400-\u9fff]", text))
    latin_words = re.findall(r"[A-Za-z0-9_./:-]+", text)
    latin = sum(max(1, math.ceil(len(word) / 4)) for word in latin_words)
    punctuation = len(re.findall(r"[，。；：、,.!?;:]", text)) // 3
    return max(1, cjk + latin + punctuation)


def _split_oversized_unit(text: str, max_tokens: int) -> list[str]:
    if estimate_tokens(text) <= max_tokens:
        return [text]
    parts = [part.strip() for part in re.split(r"(?<=[。！？；.!?;])", text) if part.strip()]
    if len(parts) <= 1:
        parts = [text[i : i + 1_600] for i in range(0, len(text), 1_600)]

    result: list[str] = []
    current: list[str] = []
    for part in parts:
        if current and estimate_tokens("\n".join(current + [part])) > max_tokens:
            result.append("\n".join(current))
            current = []
        if estimate_tokens(part) > max_tokens:
            result.extend(_split_oversized_unit(part[: len(part) // 2], max_tokens))
            result.extend(_split_oversized_unit(part[len(part) // 2 :], max_tokens))
        else:
            current.append(part)
    if current:
        result.append("\n".join(current))
    return result


def _tail_within_budget(parts: list[str], budget: int) -> list[str]:
    tail: list[str] = []
    for part in reversed(parts):
        if estimate_tokens("\n".join([part, *tail])) > budget:
            break
        tail.insert(0, part)
    return tail


def split_text(
    text: str, target_tokens: int = 450, max_tokens: int = 800, overlap_tokens: int = 80
) -> list[str]:
    """Split on paragraph/sentence boundaries while retaining a small local overlap."""
    text = text.strip()
    if not text:
        return []
    units = [
        piece
        for paragraph in re.split(r"\n\s*\n", text)
        for piece in _split_oversized_unit(paragraph.strip(), max_tokens)
        if piece.strip()
    ]
    chunks: list[str] = []
    current: list[str] = []
    for unit in units:
        candidate = "\n\n".join([*current, unit])
        if current and estimate_tokens(candidate) > target_tokens:
            chunks.append("\n\n".join(current))
            current = _tail_within_budget(current, overlap_tokens)
        if current and estimate_tokens("\n\n".join([*current, unit])) > max_tokens:
            chunks.append("\n\n".join(current))
            current = []
        current.append(unit)
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def chunk_blocks(blocks: list[SourceBlock]) -> list[Chunk]:
    chunks: list[Chunk] = []
    ordinal = 0
    for block_number, block in enumerate(blocks):
        for part_number, text in enumerate(split_text(block.text)):
            chunk_id = str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"{block.document_id}|{block_number}|{part_number}|{block.heading_path}|{text[:120]}",
                )
            )
            chunks.append(
                Chunk(
                    chunk_id=chunk_id,
                    document_id=block.document_id,
                    ordinal=ordinal,
                    source_path=block.source_path,
                    file_name=block.file_name,
                    text=text,
                    heading_path=block.heading_path,
                    location=block.location or {},
                )
            )
            ordinal += 1
    return chunks


def tokenizer_bounded_chunks(chunks,tokenizer,max_tokens=1024):
    """Split only over-budget inputs, keeping exact spans and their parent location."""
    from dataclasses import replace
    import uuid,re
    result=[]
    special=tokenizer.num_special_tokens_to_add(pair=False)
    if max_tokens<=special:raise ValueError("Token budget has no room for content")
    for chunk in chunks:
        if len(tokenizer.encode(chunk.text,add_special_tokens=True))<=max_tokens:
            result.append(replace(chunk,ordinal=len(result)));continue
        start=0
        while start<len(chunk.text):
            tail=chunk.text[start:]
            offsets=tokenizer(tail,add_special_tokens=False,return_offsets_mapping=True)['offset_mapping']
            offsets=[(a,b) for a,b in offsets if b>a]
            if not offsets:raise ValueError("Tokenizer returned no usable offsets for remaining text")
            count=min(len(offsets),max_tokens-special)
            end=offsets[count-1][1]
            boundaries=[m.end() for m in re.finditer(r'[。！？；;\n]',tail[:end]) if m.end()>end//2]
            if count<len(offsets) and boundaries:end=boundaries[-1]
            while len(tokenizer.encode(tail[:end],add_special_tokens=True))>max_tokens:
                earlier=[b for a,b in offsets if b<end]
                if not earlier:raise ValueError('A single token span exceeds the encoding budget')
                end=earlier[-1]
            if end<=0:raise ValueError('Encoding split made no progress')
            text=tail[:end]
            location={**(chunk.location or {}),'encoding_parent_chunk_id':chunk.chunk_id,
                      'encoding_char_start':start,'encoding_char_end':start+end,'encoding_split':'EXACT_TOKEN_BUDGET'}
            key=str(uuid.uuid5(uuid.NAMESPACE_URL,chunk.chunk_id+'|'+str(start)+'|'+str(start+end)))
            result.append(replace(chunk,chunk_id=key,ordinal=len(result),text=text,location=location));start+=end
    assert all(len(tokenizer.encode(c.text,add_special_tokens=True))<=max_tokens for c in result)
    import hashlib
    return [replace(c,location={**c.location,'encoding_token_count':len(tokenizer.encode(c.text,add_special_tokens=True)),
            'encoding_input_sha256':hashlib.sha256(c.text.encode()).hexdigest(),'encoding_max_tokens':max_tokens,
            'encoding_input_format':'CHUNK_TEXT_NO_HEADING'}) for c in result]

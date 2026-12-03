"""Administrative workflow using approved local inputs."""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rag_v2.private_inputs import configured_path

from rag_v2.ingest import parse_file_to_chunks  # noqa: E402

WIKI_DIR = configured_path('RAG_V2_REVIEW_WIKI_DIR')


def split_frontmatter(raw: str) -> tuple[dict, str]:
    if not raw.startswith("---"):
        return {}, raw
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return {}, raw
    meta: dict[str, str] = {}
    for line in parts[1].splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, parts[2].lstrip("\n")


def main() -> None:
    files = sorted(WIKI_DIR.glob("PL*_图审风险预判卡.md"))
    index = WIKI_DIR / "INDEX.md"
    targets = files + ([index] if index.exists() else [])
    total = 0
    for p in targets:
        raw = p.read_text(encoding="utf-8")
        meta, body = split_frontmatter(raw)
        tmpdir = Path(tempfile.mkdtemp())
        tmp = tmpdir / p.name
        tmp.write_text(body, encoding="utf-8")
        chunks = parse_file_to_chunks(tmp)
        total += len(chunks)
        lens = [len(c["text"]) for c in chunks]
        print(f"{p.name}")
        print(f"  product_line={meta.get('product_line','-')} year_hint={meta.get('year_hint','-')} "
              f"records={meta.get('record_count','-')} projects={meta.get('project_count','-')}")
        print(f"  chunks={len(chunks)} total_chars={sum(lens)} max={max(lens) if lens else 0} "
              f"min={min(lens) if lens else 0}")
        for i, c in enumerate(chunks):
            print(f"    [{i}] kind={c['kind']:6s} len={len(c['text']):5d} heading={c['heading_path'][:44]}")
    print(f"\nTOTAL_CHUNKS = {total}")


if __name__ == "__main__":
    main()

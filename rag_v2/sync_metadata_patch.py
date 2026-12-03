"""Export and idempotently apply document-level metadata patches by source_id.

Does NOT touch chunks, embeddings.f16.npy, or extra remote documents.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

PATCH_FIELDS = [
    "asset_scope",
    "product_line",
    "product_lines_json",
    "management_domain",
    "tag_confidence",
    "tag_reason",
    "is_active",
    "exclude_reason",
    "effective_status",
    "year_hint",
    "display_name",
]

COLUMN_DEFS = {
    "asset_scope": "TEXT DEFAULT ''",
    "product_line": "TEXT DEFAULT ''",
    "product_lines_json": "TEXT DEFAULT '[]'",
    "management_domain": "TEXT DEFAULT '设计管理'",
    "tag_confidence": "TEXT DEFAULT ''",
    "tag_reason": "TEXT DEFAULT ''",
    "is_active": "INTEGER DEFAULT 1",
    "exclude_reason": "TEXT DEFAULT ''",
    "effective_status": "TEXT DEFAULT '待核'",
}


def export_patch(db_path: Path, patch_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
        sel = ["source_id"] + [f for f in PATCH_FIELDS if f in cols]
        rows = conn.execute(
            f"SELECT {', '.join(sel)} FROM documents WHERE source_id NOT LIKE 'DR_CARD_%'"
        ).fetchall()
        records = [dict(r) for r in rows]
    finally:
        conn.close()
    patch_path.parent.mkdir(parents=True, exist_ok=True)
    with patch_path.open("x", encoding="utf-8") as stream:
        json.dump(records, stream, ensure_ascii=False, indent=2)
    print(f"EXPORTED_PATCH: {len(records)} records -> {patch_path}")


def apply_patch(db_path: Path, patch_path: Path) -> None:
    records = json.loads(patch_path.read_text(encoding="utf-8"))
    if not isinstance(records, list) or any(
        not isinstance(rec, dict) or not isinstance(rec.get("source_id"), str) or not rec["source_id"]
        or not any(field in rec for field in PATCH_FIELDS) for rec in records
    ):
        raise ValueError("Invalid metadata patch record")
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
        for col, col_def in COLUMN_DEFS.items():
            if col not in existing:
                conn.execute(f"ALTER TABLE documents ADD COLUMN {col} {col_def}")

        updated = 0
        missing = 0
        for rec in records:
            sid = rec["source_id"]
            sets = [f"{f} = ?" for f in PATCH_FIELDS if f in rec]
            vals = [rec[f] for f in PATCH_FIELDS if f in rec]
            vals.append(sid)
            rc = conn.execute(
                f"UPDATE documents SET {', '.join(sets)} WHERE source_id = ?",
                tuple(vals),
            ).rowcount
            if rc:
                updated += rc
            else:
                missing += 1
        conn.commit()
        print(f"APPLIED_PATCH: updated={updated}, skipped_missing={missing}")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Export or apply source_id metadata patch.")
    parser.add_argument("--export-from", type=Path, default=None)
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--patch", type=Path, required=True)
    args = parser.parse_args()
    if args.export_from is not None:
        export_patch(args.export_from, args.patch)
    elif args.db is not None:
        apply_patch(args.db, args.patch)
    else:
        raise SystemExit("Specify --export-from or --db")


if __name__ == "__main__":
    main()

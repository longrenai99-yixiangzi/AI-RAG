#!/bin/bash
# Historical one-off workflow; not a substitute for an independently reviewed rollout and rollback plan.
set -euo pipefail
: "${RAG_DEPLOY_ROOT:?Set the project root}"
: "${RAG_DEPLOY_SERVICE:?Set the service name}"
: "${RAG_DEPLOY_NEW_CORPUS:?Set the new corpus path}"
: "${RAG_DEPLOY_CARD_BACKUP:?Set the private card backup path}"
: "${RAG_DEPLOY_PYTHON:?Set the Python interpreter}"
: "${RAG_DEPLOY_BASELINE_VECTOR:?Set the baseline vector file}"
: "${RAG_DEPLOY_STAGE_VECTOR:?Set a new vector staging path}"
: "${RAG_DEPLOY_SPLIT:?Set the verified baseline row count}"
: "${RAG_DEPLOY_EMBED_URL:?Set the authorized embedding endpoint}"
if [[ "${RAG_DEPLOY_APPROVED:-}" != "yes" ]]; then echo "Deployment approval required" >&2; exit 1; fi
[[ "$RAG_DEPLOY_SPLIT" =~ ^[0-9]+$ ]] || { echo "Invalid split" >&2; exit 1; }
[[ -f "$RAG_DEPLOY_NEW_CORPUS" && -f "$RAG_DEPLOY_CARD_BACKUP" && -f "$RAG_DEPLOY_BASELINE_VECTOR" && -x "$RAG_DEPLOY_PYTHON" ]] || { echo "Required input missing" >&2; exit 1; }
[[ ! -e "$RAG_DEPLOY_STAGE_VECTOR" && ! -L "$RAG_DEPLOY_STAGE_VECTOR" ]] || { echo "Staged output already exists" >&2; exit 1; }
export RAG_DEPLOY_ROOT RAG_DEPLOY_CARD_BACKUP
cd "$RAG_DEPLOY_ROOT/rag_v2"
[[ "$(cd "$(dirname "$RAG_DEPLOY_STAGE_VECTOR")" && pwd -P)" == "$(cd data && pwd -P)" ]] || { echo "Vector staging must be in data directory" >&2; exit 1; }

echo "===== [1/6] 停止服务 ====="
systemctl stop -- "$RAG_DEPLOY_SERVICE"
sleep 1

echo "===== [2/6] 切换语料 ====="
cp -- "$RAG_DEPLOY_NEW_CORPUS" data/corpus.sqlite
ls -lh data/corpus.sqlite

echo "===== [3/6] 恢复已撤销的测试知识卡（沿用原 source_id/evidence_id，零向量占位）====="
"$RAG_DEPLOY_PYTHON" - <<'PY'
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.environ["RAG_DEPLOY_ROOT"])
from rag_v2.export_from_r25 import tokenize_for_fts

rec = json.load(open(os.environ["RAG_DEPLOY_CARD_BACKUP"], encoding="utf-8"))
d, k = rec["document"], rec["chunk"]

conn = sqlite3.connect("data/corpus.sqlite")
if conn.execute("SELECT 1 FROM documents WHERE source_id=?", (d["source_id"],)).fetchone():
    print("  已存在，跳过")
else:
    new_row = conn.execute("SELECT COALESCE(MAX(row_idx),-1)+1 FROM chunks").fetchone()[0]
    conn.execute(
        "INSERT INTO documents (source_id,document_id,file_name,display_name,file_type,rel_path,"
        "original_path_hint,source_version,doc_type,project_hint,year_hint,chunk_count,product_line,"
        "product_lines_json,management_domain,tag_confidence,tag_reason,asset_scope,is_active,"
        "exclude_reason,effective_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (d["source_id"], d["document_id"], d["file_name"], d["display_name"], d["file_type"],
         d["rel_path"], d["original_path_hint"], d["source_version"], d["doc_type"], d["project_hint"],
         d["year_hint"], 1, d.get("product_line", ""), d.get("product_lines_json", "[]"),
         d.get("management_domain", "设计管理"), d.get("tag_confidence", ""), d.get("tag_reason", ""),
         d.get("asset_scope", ""), 1, "", "历史有效参考"),
    )
    conn.execute(
        "INSERT INTO chunks (row_idx,evidence_id,source_id,document_id,file_name,display_name,"
        "heading_path,section_id,parent_id,table_id,chunk_kind,text,display_location,page_num,"
        "location_json,ordinal,has_vec) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (new_row, k["evidence_id"], k["source_id"], k["document_id"], k["file_name"], k["display_name"],
         k["heading_path"], k["section_id"], k["parent_id"], k["table_id"], k["chunk_kind"], k["text"],
         k["display_location"], k["page_num"], k["location_json"], k["ordinal"], 0),
    )
    conn.execute(
        "INSERT INTO chunks_fts (row_idx,title_tokens,heading_tokens,body_tokens) VALUES (?,?,?,?)",
        (new_row, tokenize_for_fts(k["display_name"]), tokenize_for_fts(k["heading_path"]),
         tokenize_for_fts(k["text"])),
    )
    conn.commit()
    print(f"  已恢复到 row_idx={new_row}（has_vec=0，不参与向量检索）")

print("  documents =", conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
print("  chunks    =", conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
print("  chunks_fts=", conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0])
print("  drawing_review_opinions =",
      conn.execute("SELECT COUNT(*) FROM drawing_review_opinions").fetchone()[0])
conn.close()
PY

echo "===== [4/6] 增量补算向量（复用 4096 维基线，仅编码新增）====="
"$RAG_DEPLOY_PYTHON" patch_embeddings_incremental.py \
  --db data/corpus.sqlite --out "$RAG_DEPLOY_STAGE_VECTOR" \
  --baseline "$RAG_DEPLOY_BASELINE_VECTOR" --split "$RAG_DEPLOY_SPLIT" \
  --embed-url "$RAG_DEPLOY_EMBED_URL"
mv -- "$RAG_DEPLOY_STAGE_VECTOR" data/embeddings.f16.npy

echo "===== [5/6] 启动服务 ====="
systemctl start -- "$RAG_DEPLOY_SERVICE"

echo "===== [6/6] 健康检查 ====="
for i in $(seq 1 20); do
  code=$(curl -s -o /dev/null -w "%{http_code}" -m 3 http://127.0.0.1:8899/health || true)
  if [ "$code" = "200" ]; then break; fi
  sleep 2
done
systemctl is-active -- "$RAG_DEPLOY_SERVICE"
curl -s -m 10 http://127.0.0.1:8899/health
echo

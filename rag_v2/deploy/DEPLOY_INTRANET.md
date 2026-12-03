# 设计管理知识库 RAG v2 · Linux 内网服务器 Docker 部署指南

## 1. 服务器目录结构

建议在内网服务器创建目录 `/opt/design-kb/`：

```text
/opt/design-kb/
├─ models/                  # 本地向量与重排模型（bge-m3、bge-reranker-v2-m3，只读挂载）
└─ rag_v2/                  # rag_v2 代码与可移植 data/
   ├─ data/                 # corpus.sqlite + embeddings.f16.npy + app.sqlite
   └─ deploy/
      ├─ .env               # 从 .env.example 复制并填写 RAG_API_KEY 与初始密码
      ├─ Dockerfile
      └─ docker-compose.yml
```

## 2. 传输文件到内网服务器（在 Windows 本机 PowerShell 执行）

```powershell
# 先设置 RAG_PROJECT_ROOT 为本机项目目录
$env:RAG_PROJECT_ROOT = Read-Host "本机项目目录"

# 1) 在服务器建目录
ssh <user>@<server_ip> "mkdir -p /opt/design-kb/rag_v2 /opt/design-kb/models"

# 2) 上传 rag_v2（含 data/）
scp -r "$env:RAG_PROJECT_ROOT\rag_v2" <user>@<server_ip>:/opt/design-kb/

# 3) 上传本地模型（首次部署需传，约数 GB；后续更新语料无需重传模型）
scp -r "$env:RAG_PROJECT_ROOT\models\bge-m3" <user>@<server_ip>:/opt/design-kb/models/
scp -r "$env:RAG_PROJECT_ROOT\models\bge-reranker-v2-m3" <user>@<server_ip>:/opt/design-kb/models/
```

## 3. 配置与启动（在内网服务器执行）

```bash
cd /opt/design-kb/rag_v2/deploy
cp .env.example .env
# 编辑 .env，填入 RAG_API_KEY、RAG_V2_ADMIN_PASSWORD、RAG_V2_USER_PASSWORD
nano .env

docker compose up -d --build
docker compose logs -f
```

## 4. 验收检查

```bash
curl -s http://127.0.0.1:8899/health
# 同事在内网浏览器访问：http://<server_ip>:8899/ai
```

## 5. 后续增量更新语料（离线同步通道）

本机导出须指定尚不存在的隔离目录，随后核对语料、向量和清单。以下同步与服务重启只是示意，实际操作须先完成备份、回退方案和单独授权：

```powershell
python -m rag_v2.export_from_r25 --output-dir <new-export-directory>
# 核验并获准后，再按另行批准的发布方案同步文件和重启服务。
```

## 6. 访问与初始账号

首次创建账号前，须在本机 `.env` 设置管理员和普通用户密码；没有固定默认密码。已有账号不会因留空初始密码而重建。

`RAG_V2_ALLOWED_CIDRS` 控制访问网段。仅在使用反向代理时，将直接代理的地址填入 `RAG_V2_TRUSTED_PROXY_CIDRS`；代理必须正确追加访问来源。非受信代理的转发头会被忽略。启动服务时保持 `--no-proxy-headers`，由应用按受信代理配置处理转发链。

公开源码不含本机数据、模型和 API 凭据；将数据传到其他机器前应单独核验授权和目标范围。

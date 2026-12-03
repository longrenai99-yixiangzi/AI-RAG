# 企业知识库前端 V0.1

按《企业知识库前端搭建方案 V0.1》实现的独立知识框架前端原型。

## 当前范围

- React + TypeScript + Vite；
- 首页、知识框架页、知识空间、知识节点、专题知识、知识来源；
- 3 个一级板块：设计管理、技术管理、科技管理；
- 3 个横向专题：EPC、价值创造、AI；
- 知识框架、知识空间和来源页面可使用 `src/data/mock` 中的合成数据；真实资料需在本机配置。
- “AI问答”页面已接入 Internal Trial 的 `/api/v2/query`、`/api/v2/feedback` 和反馈闭环接口；不接入复杂权限。

## 启动

```powershell
cd <项目目录>\rag_v2\ui
npm install
npm run dev
```

独立开发模式默认访问：`http://127.0.0.1:5173/`。

当前已构建并挂载到 Internal Trial Service：

```text
http://127.0.0.1:8010/knowledge-os
```

批量验收工作台：

```text
http://127.0.0.1:8010/batch
```

工作台支持本机文件夹选择上传、来源目录只读预览、批量批准进入 Shadow、自动生成结构化验收题、批量回归和异常清单。浏览器文件夹上传后会自动批准进入 Shadow、生成验收题并批量回归；服务器路径仍需手动点击一次批准。批处理数据只写入 `data/shadow/batch_workflow`，不自动发布正式知识。

原来的 Trial 问答页保留在：

```text
http://127.0.0.1:8010/trial
```

## 验证

```powershell
npm run build
```

## 数据边界

知识节点、专题、覆盖度、缺口、增长、热门内容与资料来源仍主要为 V0.1 Mock 数据；AI问答和反馈闭环使用真实 Internal Trial API。

公开源码中的目录占位文件不含实际资料。需要从本机资料生成目录时，设置 `RAG_VAULT_PATH` 并将 `RAG_V2_CATALOG_OUTPUT` 指向仓库外一个尚不存在的绝对文件路径；构建时读取该文件，生成器不会覆盖已有文件。生成目录包含本机路径及资料名称，应留在受控环境，不要提交或上传。

单独运行 `scripts/sync_knowledge_contract.py` 时，使用 `RAG_CATALOG_OUTPUT` 指定仓库外的新文件。此提交只包含前端和目录读取依赖；后端代码与完整部署验证仍在后续批次。

“总体施组”样板是否可用取决于本机资料和服务配置。

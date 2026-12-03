# 本机私有配置辅助代码

本批提交包含私有配置读取辅助代码及合成测试。项目完整代码仍在整理中，本批不代表完整迁移或发布。

- `app.private_business_literals` 按文本的 UTF-8 SHA-256 读取本机字典；缺少配置、缺项或内容不匹配时停止。
- `app.private_project_markers` 从 `RAG_PRIVATE_PROJECT_MARKERS` 指定的本机字典读取项目标记，并用 `RAG_PRIVATE_PROJECT_MARKERS_SHA256` 核验整个文件；可选择在未配置时禁用专属匹配，或者要求配置后才运行。
- `app.private_gold_path` 允许通过环境变量指定本机题集路径。
- `app.private_candidate_inputs` 校验本机候选选择与映射的基本结构。

私有文件通过各脚本对应的环境变量在本机指定，不应放入公开仓库。配置内容缓存于当前进程；更换内容后应重启相关进程并重新校验。这里的代码和合成测试不包含项目原文、真实问答、模型权重或密钥。

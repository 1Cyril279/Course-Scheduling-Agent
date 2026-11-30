# AI 数据整理助手

## 业务边界

AI 数据整理助手是导入暂存区之前的受控数据整理器。它可以理解自然语言、办公文件、图片和扫描 PDF，但不能直接修改教师、学生、课程或规则表。模型输出必须通过 `ImportSchemaRegistry` 和现有 `ImportBatch` 校验，最终提交仍需人工确认。

```text
文件/文字 → 本地解析/OCR → 外发告知 → AI 结构化
→ 澄清/人工修正 → 确定性校验 → 标准 Excel
→ ImportWorkspace → 人工原子提交
```

## 供应商

内置 DeepSeek、Kimi、OpenRouter 预设，并支持 OpenAI Chat Completions 兼容服务。预设只包含官方入口，不永久绑定模型名称；模型通过 `/models` 发现并由用户确认。

- 学校共享配置仅系统管理员可维护。
- 教务管理员和年级排课员可使用共享配置，并维护自己的私有配置。
- API Key、自定义授权头和代理凭据以 AES-GCM 加密保存，API 只返回末四位提示。
- 已创建任务保存不含密钥的供应商快照，默认配置变更不会污染历史任务。
- 自定义地址接受任意主机，包括回环、私网与校内明文 HTTP 部署，不需要任何主机白名单。
  地址仅做格式校验：必须为 HTTP/HTTPS，且不得内嵌用户名或密码。

生产环境必须提供独立的 32 字节 URL-safe Base64 主密钥：

```bash
python -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

将结果配置为 `AI_CREDENTIAL_MASTER_KEY`。轮换密钥前必须实现旧版本密钥的解密迁移，不能直接替换后重启。

## 文件与 OCR

支持 TXT、Markdown、CSV、XLSX、DOCX、PDF、PNG、JPEG 和 WebP。API 检查扩展名、文件签名、压缩比例、解压总量、图片像素和任务总大小。Office 文档与文本 PDF 在本地解析；图片和扫描 PDF 由 `ai-worker` 中固定版本的 PaddleOCR/PP-StructureV3 处理。

OCR 模型在镜像构建阶段预热。生产请求不得依赖运行时下载模型。OCR 结果记录页码、来源和置信度；低置信字段在前端高亮，但仍以人工判断为准。

## 隐私与提示注入

本地解析完成后检测学号、身份证号和带标签的学生姓名。检测到敏感信息时，任务进入 `awaiting_consent`，记录供应商、模型、文件哈希、确认人和确认时间；确认前不会调用模型。

文档内容始终作为不可信数据发送：

- 系统提示与资料内容分离；
- 禁止工具调用、网页访问和执行文档内指令；
- 仅接受版本化结构化响应；
- 不保存完整提示或原始模型响应到日志和审计；
- 上游错误只保留稳定错误码和脱敏摘要。

## 任务与恢复

`AIConversionJob`、`AIJobEvent` 和 Outbox 是权威状态。Redis 仅投递。任务可以安全重复领取；同一用户的创建请求使用 `Idempotency-Key` 去重。模型不会透明切换供应商，失败后必须由用户明确重新选择，以保证结果可追踪。

混合数据生成多个 `ImportBatch` 并归入一个 `ImportWorkspace`。工作区校验同时查看数据库事实与同工作区暂存数据，按注册表依赖顺序提交；任一批次失败时事务整体回滚。


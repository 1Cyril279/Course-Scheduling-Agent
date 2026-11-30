# 部署与运维手册

## 本地与容器启动

本地快速开发使用 SQLite、同步后台任务和本地文件存储：

```bash
cp .env.example .env
make install
make dev
```

本地完整容器联调用 `docker compose up --build`，入口为 `http://localhost:8080`。
正式部署使用独立的 `deploy/compose.production.yml`，HTTPS、运行账号与迁移账号分离、初始化、备份和隔离恢复步骤见 [生产部署手册](production-deployment.md)。开发 Compose 不应直接用于服务器上线。

## 上线检查

- 执行 `alembic upgrade head`，确认所有学校表已启用并强制 RLS。
- 执行 `python scripts/audit_data.py`，要求所有学校的 `ok` 均为 `true`。
- 执行 `make check` 和固定黄金数据集求解回归。
- 将 `SEED_DEMO` 设为 `false`，修改初始管理员密码。
- 验证 API、通用 Worker、求解 Worker、Beat、Redis、PostgreSQL 和对象存储健康状态。
- 验证 AI Worker 已预装 OCR 模型，不会在用户请求中下载模型。
- 对 DeepSeek、Kimi 或 OpenRouter 测试账号执行模型发现和无敏感内容的连接测试。
- 验证跨校访问、CSRF、发布权限和导出下载权限。
- 核对教师账号绑定、年级权限范围和已发布版本生效区间。
- 设置文件保留周期，日志中禁止记录完整学生名单。

## 备份与恢复

每日执行 PostgreSQL 全量备份并持续归档 WAL；对象存储启用版本化或等价快照。每季度进行隔离环境恢复演练：

1. 恢复数据库到指定时间点。
2. 恢复对象存储并核对文件索引。
3. 抽查已发布版本、输入快照、规则版本、审计和导出下载。
4. 重放待处理 Outbox，确认不会创建重复课表版本或重复文件。

## 故障处置

- Redis 丢失：恢复 Redis 后启动 Outbox Publisher；PostgreSQL 中 `pending` 消息会重新投递。
- 求解 Worker 崩溃：Celery 的 late acknowledgement 会重新领取；已完成任务因状态检查不会重复生成版本。
- 导出失败：保留已发布状态，重试对应导出任务。
- API 重启：SSE 客户端重连后从 PostgreSQL `JobEvent` 读取权威进度。
- 版本冲突：客户端刷新版本和差异，不允许静默覆盖。
- AI 上游限流：任务保留在 PostgreSQL，按退避策略重试；不得自动切换供应商。
- OCR Worker 不可用：文本文件仍可处理；图片和扫描件返回明确错误，不转发未经 OCR 的二进制内容。
- AI 密钥异常：停用配置并完成密钥轮换；日志中不得打印请求头或配置对象。

## 至少一次投递与幂等

Celery 模式下 API 只写 Outbox，只有 Outbox Publisher 可以向 Celery 投递；本地模式也通过
同一分发层执行并回写消息状态。发布器可能在“任务已投递、消息尚未标记完成”时崩溃，因此
重复投递是正常情况。排课、AI 和导出 Worker 必须先原子领取业务任务；HTTP 写操作按
学校、用户、操作和 `Idempotency-Key` 保存请求摘要。相同键和相同请求返回原资源，相同键
配不同请求体返回 409。

## 数据审计

`python scripts/audit_data.py` 是只读检查（校验报告在事务末回滚），报告跨学校或跨学期
引用、失效规则、已发布日期重叠、不可发布草稿、异常历史发布版本和未绑定教师账号。命令
发现问题时以非零状态退出，适合纳入发布流水线。

迁移基线是冻结的 SQLite/PostgreSQL DDL 快照，不导入实时 `Base.metadata`。兼容迁移仅用于
升级早期开发数据库；正式发布后的任何新迁移都必须使用显式 Alembic 操作，禁止修改历史
迁移语义。

## 可观测性

`/api/metrics` 暴露 HTTP 请求次数和延迟。日志上下文应贯穿 `trace_id`、`user_id`、`school_id`、`job_id` 和 `schedule_version_id`。部署平台应补充 PostgreSQL、Redis、Celery 队列、Worker CPU/内存、AI/OCR 排队时间、Token 用量、上游错误分类、首次可行解时间、取消延迟和导出成功率告警。

## 依赖安全

CI 对 Python 依赖和前端生产依赖执行安全扫描。OpenAPI 类型生成器仅在受信任的本地契约上作为开发工具运行，不进入 Web 生产镜像；任何开发依赖例外都应记录、定期复查并在上游提供兼容修复后升级。

# 单机内网 HTTPS 部署与恢复


## 配置准备

在项目根目录执行，先创建供预检/备份脚本使用的宿主虚拟环境；应用由 Docker 运行。环境文件和证书放到源码目录之外：

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements.lock
mkdir -p /srv/scheduler/tls /srv/scheduler/backups
chmod 700 /srv/scheduler /srv/scheduler/tls /srv/scheduler/backups
cp deploy/production.env.example /srv/scheduler/production.env
chmod 600 /srv/scheduler/production.env
```

由运维填写 `SERVER_NAME`、绝对路径 `TLS_DIR`、PostgreSQL 17 / Redis 7 / MinIO 的实际镜像及 `@sha256:…` 摘要。摘要应从选定并审核的镜像取得，不能填写示例摘要。每项密钥独立生成，可用 `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`，不要复用、提交版本库或把完整环境配置输出到工单。数据库与 Redis 的密码仅用 URL 安全字符，避免连接串解析和 Compose 插值问题。`OBJECT_STORAGE_ACCESS_KEY` 使用独立账号标识。`BOOTSTRAP_ADMIN_PASSWORD` 是配置安全门槛值，初始管理员密码由初始化命令单独输入，不自动读取该环境变量。

证书文件名为 `fullchain.pem` 和 `privkey.pem`，私钥权限 600；证书须覆盖实际域名且处于有效期内。首次上线默认求解 Worker 并发 1、CP-SAT 线程 2，修改线程数前测量 CPU/内存峰值。

```bash
.venv/bin/python -m scripts.production_preflight --env /srv/scheduler/production.env
docker compose --env-file /srv/scheduler/production.env -p scheduler-production \
  -f deploy/compose.production.yml config --quiet
docker compose --env-file /srv/scheduler/production.env -p scheduler-production \
  -f deploy/compose.production.yml build
```

预检验证环境文件权限、独立密钥、镜像摘要、证书域名/有效期/密钥匹配；它不能证明容器已启动。Python 锁文件分别为 `requirements.lock` 和 `deploy/ocr-runtime.lock`，OCR 使用 Python 3.11，API 使用 Python 3.13。升级依赖需要分别解析并构建这两个镜像，不要用 API 锁文件替换 OCR 锁文件。

OCR 锁同时固定 Linux x86_64 / CPython 3.11 的 146 个 wheel SHA256。构建会校验文件，校验失败必须重新从官方源获取并核对，不能删除哈希绕过。OCR 的 pip 缓存位于 BuildKit 缓存挂载，避免网络中断后重新下载所有已校验文件；缓存不进入镜像。需要使用学校已核验的离线 wheel 仓库时，可在构建传入 `--build-arg PIP_FIND_LINKS=<仓库地址> --build-arg PIP_NO_INDEX=1`；该仓库也必须包含构建所需的 setuptools wheel。默认仍从 PyPI 获取。

Compose 明确将 OCR Worker 设为 `linux/amd64`。锁定 Paddle 版本的 oneDNN 路径在实际版面推理中出现 PIR 属性兼容错误，适配器使用普通 CPU 引擎、两个推理线程；不要直接恢复默认 oneDNN 配置。模型初始化成功还需继续验证图片推理。

`OCR_PROFILE=cpu` 为默认：使用 PP-DocLayout-S 和 PP-OCRv5 mobile 文字模型，保留表格识别，关闭专用公式识别和区域大模型。`OCR_PROFILE=accurate` 使用原完整模型，适合复杂版面和公式；本机原生 ARM 单页探针峰值约 9.1 GiB，启用前必须在实际机器验收容量及资料识别质量。两种配置的模型均预载到镜像，构建和运行从同一 `ocr_profiles.py` 读取选型。`OCR_USE_DOC_UNWARPING=true` 可开启弯曲拍照文档矫正，默认按平面资料识别。

生产 Worker 直接读取镜像内模型，不挂载 `/root/.paddlex` 缓存卷，防止旧卷遮住升级后的模型。已有 `paddle_models` 卷不会自动删除，停止旧 Worker 后按新 Compose 重建即可；模型版本随发布镜像归档保留。

### MinIO 镜像不可获取时

2026-10-08 实际探测中，原 MinIO 公开镜像返回鉴权失败。仓库已归档，官方最新社区源码为 [2025-10-15 版本](https://github.com/minio/minio/releases/tag/RELEASE.2025-10-15T17-29-55Z)。新增 `deploy/minio.Dockerfile` 从官方源码构建，固定源码 SHA256 并保留许可证，供隔离验收及已有 MinIO 运维方案使用：

```bash
docker build -f deploy/minio.Dockerfile -t <学校镜像仓库>/scheduler-minio:20251015 .
docker push <学校镜像仓库>/scheduler-minio:20251015
docker image inspect <学校镜像仓库>/scheduler-minio:20251015 --format '{{json .RepoDigests}}'
```

将返回的完整仓库名及摘要填入 `MINIO_IMAGE`。不得改用来源不明的镜像或跳过摘要检查。源码构建解决镜像获取问题，但不提供持续的上游安全维护；正式存储选型需要明确维护责任。备份恢复必须保留相同存储格式和镜像版本。

### 可重复的 HTTPS 业务验收

在独立学校 UUID 下完成初始化，保持该测试学校为空，然后运行：

```bash
.venv/bin/python -m scripts.verify_https_deployment \
  --url https://<验收域名> --ca /path/to/trusted-ca.pem \
  --school-id <空测试学校UUID> --username <测试管理员> \
  --password-file /path/to/test-admin-password \
  --output output/https-acceptance --allow-test-writes
```

密码文件必须属于当前用户且权限为 600。脚本创建验收学期和少量合成资料，首次改密后更新该私有密码文件，验证 Secure/HttpOnly Cookie、超过 1 MiB 的导入、代理 413 JSON、真实队列排课、交换课程、发布及 Excel/PDF 内容，并保存不含密码的验收报告。禁止指定正式业务学校；脚本发现已有学期会停止。证书验证始终开启，`--ca` 应为对应根证书或测试证书。AI/OCR 与故障、备份演练另行执行。

## 首次启动和管理员初始化

```bash
docker compose --env-file /srv/scheduler/production.env -p scheduler-production \
  -f deploy/compose.production.yml up -d --wait
```

启动依赖顺序为数据库健康 → 管理角色配置 → Alembic 迁移；对象存储初始化成功后启动应用与 Worker，API 就绪后启动 HTTPS Web。外部只发布 443，API、数据库、Redis、MinIO 无宿主端口。Compose `--wait` 遇到错误时检查 `ps -a` 和对应服务日志，修复后重新启动；禁止跳过迁移强行开 API。

创建一个稳定的学校 UUID，妥善保存，后续重复初始化须使用相同 UUID、学校名称和管理员用户名。使用交互方式输入密码，避免出现在命令行/进程列表里：

```bash
docker compose --env-file /srv/scheduler/production.env -p scheduler-production \
  -f deploy/compose.production.yml run --rm bootstrap \
  --school-id <学校UUID> --school-name '<学校名称>' --admin-username <管理员用户名>
```

密码至少 12 字符，命令会二次确认。自动化场景可通过权限 600 且属于容器当前用户的只读挂载文件传入 `--password-file`，不能把密码作为命令参数。初始化仅创建学校、内置角色和管理员；无示例课表、师生数据。重复执行不会重置已有密码，学校名称或管理员冲突会拒绝并回滚。初始登录必须改密，完成后从总览的初始化表单建立学期，再导入资料；已有学校可使用导航栏“新建学期”。学期日期必须有序，至少选择一个教学日。年级排课员不能创建全校学期。

用浏览器访问学校 HTTPS 域名确认登录；终端的信任链应由学校正确配置。不要长期使用 `curl -k` 作为验收。

## 数据库权限和升级

`scheduler_root` 仅用于角色设置、备份和恢复，`scheduler_migrator` 持有表结构且不绕过 FORCE RLS，`scheduler_app` 为仅业务 DML 的运行账号。运行账号禁止 superuser、BYPASSRLS 和 schema CREATE，迁移标记只读。学校上下文按事务设置，跨提交重新绑定，连接归还池后清除。

```bash
docker compose --env-file /srv/scheduler/production.env -p scheduler-production \
  -f deploy/compose.production.yml run --rm --no-deps api \
  python -m scripts.verify_postgres_rls
```

这个探针使用应用账号验证双校读写、无学校上下文、DDL 权限和连接池复用，最终回滚全部探针数据。不要用数据库超级管理员账号跑此检查。

升级至 0014 前必须停止旧 Web/API/Beat/Worker，先保存一致性备份，再构建新镜像并运行迁移，最后恢复服务。0014 将遗留运行任务的执行令牌清空并标记到期，新 Worker 可恢复；保留学校、账号、密码、课表、确认记录。旧 Worker 不得与新租约协议混跑。已有 PostgreSQL 部署还须由角色配置脚本将表所有权交给迁移账号；不能继续用历史超级管理员连接作为应用 DATABASE_URL。

## 任务恢复和可观察性

执行租约 120 秒、心跳 15 秒、扫描间隔 30 秒，每轮最多 3 次领取。Outbox 投递和恢复状态在同一事务保存，发布后丢失的消息也有数据库投递期限。人工重试开启新轮次，旧轮次消息和旧执行令牌不能写入新结果。AI 新输入/外发确认重新计轮；待答复、待确认、取消和业务数据错误不会自动恢复。供应商连接失败、限流、HTTP 5xx 和基础设施连接异常可恢复；达到上限后需要授权用户人工重试。

页面显示“正在恢复”，可重试失败显示“重试处理”。重试接口检查原资源权限、CSRF、修订号和 Idempotency-Key；409 表示状态已变，界面刷新。排课失败可重试但不会自动发布课表；AI 整理仍保留外发同意和人工确认门槛。

- `/api/health`：进程存活；`/api/ready`：数据库、迁移、运行角色、Redis、S3；依赖失败返回 503 和布尔结果。
- Worker/Beat Redis 心跳 15 秒一次，60 秒过期，对应容器 healthcheck 检查心跳。
- `/api/metrics` 的 `scheduler_job_recoveries_total` 从已提交的数据库恢复记录统计各任务种类次数，API/Worker 重启不丢失；`scheduler_job_recovery_metrics_available=0` 表示采集失败，此时不伪造零计数。恢复备份会使计数回到备份时间点；保留 Outbox 历史时该指标才可连续累计。
- 导出执行令牌进入对象路径，只有当前有效结果绑定下载；每日清理超过 14 天且无数据库引用的导出对象，已完成下载保留。
- Nginx 请求体上限 60 MiB，AI 文件总量上限 50 MiB；代理超限返回可读 JSON 413。

容器日志限制为每容器 5×10 MiB。Docker 标记 unhealthy 本身不会重启正在运行的进程；运维需监测依赖、心跳、恢复次数、磁盘余量和任务失败数并处理告警。

## 浏览器安全与更新

生产入口设置 CSP、HSTS、禁止嵌入和 MIME 嗅探安全头。API 响应使用 `Cache-Control: no-store`，入口 HTML 每次重新验证，带哈希的静态资源缓存一年。生产关闭 `/api/docs` 和 `/api/openapi.json`。页面文件加载失败时显示“重新加载页面”，避免跨版本停留或暂时断网造成白屏。

登录接口按客户端 IP 限流：每分钟 60 次，突发额度 30，超限返回可读 JSON 429；其他 API 不计入该限流桶。学校大量终端共用出口 IP 时应结合实际登录量调整模板参数，再执行 `nginx -t`。这里的客户端是直连 Nginx 的终端；若再加一层代理，应明确受信任代理范围并配置真实 IP，禁止无条件信任请求头中的客户端地址。

Nginx 通过 Docker 内置 DNS 每 5 秒重新解析 API 服务，容器升级后地址改变可恢复访问。PDF 导出嵌入随项目分发的 OFL 中文字体，阅读器无需额外安装中文字体包；字体来源、许可证及校验值在 `backend/assets/fonts/`。

CI 检查全部 npm 依赖和 API/OCR 两份 Python 锁文件的已知漏洞。升级依赖后仍需跑单元测试、真实浏览器与部署验收；审计为零只代表扫描时已知漏洞库无命中。

## 一致性备份

每日由服务器运维调度运行以下命令，保存最近 14 天；它会停止入口与写入进程，Worker 优雅退出预算最长 35 分钟，随后停止 MinIO 完整归档，备份完恢复服务。因此应安排维护窗口，并验证宿主磁盘足够。目录必须不存在：

```bash
.venv/bin/python -m scripts.backup_production \
  --env /srv/scheduler/production.env --project scheduler-production \
  --destination /srv/scheduler/backups/2026-10-08 --allow-downtime
```

备份包含 PostgreSQL custom dump、MinIO 数据卷、环境密钥、TLS 证书、应用镜像 ID 及校验清单，备份文件权限 600、目录 700；同父目录只删除同项目且具有备份清单的超期备份。同时保存该版本的 API/Web/AI 镜像归档或不可变镜像仓库引用；恢复会检查本地应用镜像 ID 与备份是否一致。必须将备份加密转存到另一台机器，并通过恢复抽查验证可用性。AI 凭据主密钥丢失会导致历史供应商凭据无法解密；仅保存数据库 dump 不够。失败备份目录不能当作完整备份使用，应保留日志后清理或更换目标目录重跑。

可采用 `deploy/systemd/scheduler-backup.service` 和 `.timer`：先将服务中的源码路径 `/srv/scheduler/app` 改成实际部署路径，安装好该目录的 Python 依赖，确认维护时段后复制到 `/etc/systemd/system/`，执行 `systemctl daemon-reload`、`systemctl enable --now scheduler-backup.timer`。模板每天服务器本地时间 02:00 执行；`Persistent=false` 避免开机时补跑导致非维护时段停机。使用 `systemctl list-timers` 和 `journalctl -u scheduler-backup.service` 检查调度和结果；计时器模板尚未安装到目标服务器。

## 隔离恢复与切换

恢复必须指定全新的 `scheduler-restore-*` 项目名及不存在的目录，发现已有同名前缀卷会拒绝覆盖；校验失败会停止。恢复只启动数据依赖，不占用生产 443，不启动 Worker、Beat 或 AI 外发。

```bash
.venv/bin/python -m scripts.restore_production \
  --backup /srv/scheduler/backups/2026-10-08 \
  --project scheduler-restore-20261008 --directory /srv/scheduler/restore-20261008
```

完成后，通过隔离项目执行 RLS 和数据审计，抽查学校、账号、课表版本、作息、外发同意及导出文件。审计命令以学校上下文逐校执行：

```bash
docker compose --env-file /srv/scheduler/restore-20261008/production.env \
  -p scheduler-restore-20261008 -f deploy/compose.production.yml \
  run --rm --no-deps api python -m scripts.audit_data
```

这个 `run --no-deps` 只执行审计程序；不要在隔离恢复验证前执行全量 `up`。若需浏览器验收，先制作独立 Compose override、独立 HTTPS 端口/域名，并关闭 Beat/Worker，确认不会接收生产流量。正式切换是单独的运维操作：停生产写入、确认选中的备份时间点和数据差异、最终备份、变更入口，再按新部署规格启动。发生结构变化时不能只回退镜像；使用经过验证的备份恢复到匹配版本。

## 服务器验收清单

1. 从空卷构建所有镜像，初始化与重复/冲突初始化、首次改密、真实应用角色 RLS。
2. HTTPS 下导入 → AI 外发同意/整理 → 排课 → 手工调课 → 发布 → xlsx/PDF 下载，核对文件内容。
3. 50 MiB 内文件通过代理；超限 413 可读；DB/Redis/MinIO 中断时 ready 为 503，恢复后为 200。
4. 对实际排课、OCR/AI 和导出任务逐个 kill Worker，观察租约到期后恢复、取消不复活、上限与人工重试、无重复课表/消息/导出绑定。
5. 长任务持续心跳不被抢占；旧 Worker 的关联写入被拒绝。专用测试 Redis 可运行 `python -m scripts.verify_worker_recovery --redis-url <专用RedisURL>` 验证共享协议；这是临时 SQLite 与合成负载的真实 Celery 探针，不能替代实际容器业务验收。
6. 每日备份与隔离恢复至少完整演练一次，核对数据库和对象文件，并记录耗时、停机窗口及恢复时间目标。

只有这些服务器验收项通过后，才能标记“正式生产验收通过”。

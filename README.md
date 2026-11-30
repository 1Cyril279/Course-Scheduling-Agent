# Course-Scheduling-Agent

[English](README.en.md) · [MIT License](LICENSE)

面向中国高中的约束排课与 AI 资料整理系统。支持行政班、选科教学班和「3+1+2」走班，从数据导入、求解和人工调课，到版本发布及 Excel / PDF 导出。

[快速启动](#快速启动) · [使用教程](#使用教程) · [生产部署](#生产部署) · [技术栈与架构](#技术栈与架构) · [开发与验证](#开发与验证)

![课表工作台中的周课表、对象列表和调课检查面板](docs/screenshots/workbench.png)

*课表工作台实拍。本文截图来自本地运行的系统，使用合成数据。*

## 快速启动

需要 **Python 3.13 或 3.14、Node.js 22.12+ 和 npm**。启动脚本适用于 macOS 和 Linux，Windows 可在 WSL2 中运行。

```bash
git clone https://github.com/1Cyril279/Course-Scheduling-Agent.git
cd Course-Scheduling-Agent
./start-local.sh --no-open
```

打开终端输出的地址，通常为 `http://127.0.0.1:5173`。API 默认监听 `127.0.0.1:8000`，开发环境可打开 `/api/docs`。端口冲突时脚本会顺延，以终端显示为准。按 Ctrl+C 停止服务。

第一次运行会安装依赖、迁移 SQLite 数据库并创建一个小型示例学期。用 **`admin` / `admin123`** 登录本地演示。首次建库前可通过 `LOCAL_ADMIN_PASSWORD` 指定另一密码，已有数据库的账号不会因此重置。默认数据保存在项目下的 `scheduler-dev.db` 和 `storage/`。如需独立演示，可通过 `LOCAL_DATABASE_URL` 和 `LOCAL_STORAGE_ROOT` 指定新位置。

## 使用教程

### 1. 用内置数据跑一遍

在顶部选择示例学期，打开 **自动排课**。通过排课前检查后，选择年级或可用范围，点击 **开始排课**。求解完成后选择 **打开课表工作台**。这一流程不需要模型账号或 API Key。

工作台可按行政班、教学班、教师或教室查看课程。结果中同时显示课时覆盖、硬冲突和软偏好。完整可行的方案允许进入调课和发布流程。遇到不可发布草稿时，按结果中的原因检查课时、资源和规则，再重新求解。

### 2. 设置学期、作息和规则

从 **总览** 的初始化表单或顶部 **新建学期** 设置日期与教学日。在 **约束设置** 中检查可排节次、连堂边界和规则，在 **排课数据** 中维护科目、课程需求及师资、教室等资源。

- **硬约束**覆盖教师、班级、学生、教室的同时占用，以及禁止时段、容量和同步走班等规则。
- **软偏好**用于表达课程希望安排或避开的时段，可结合课程重要性配置。系统记录未满足项，发布前可以审阅取舍。
- 新的排课任务使用该学期当前已发布的作息。既有版本引用创建时的作息快照。

相关配置与字段见[作息与课程策略](docs/schedule-configuration.md)和[规则目录](docs/rule-catalog.md)。

### 3. 导入 CSV 或 Excel

在 **数据导入** 选择导入类型，上传 `.csv` 或 `.xlsx`，点击 **上传并检查**。对照预览核对字段映射，修正错误后重新检查。理解待确认项后，点击 **确认正式导入**，再到 **排课数据** 核对新增和更新记录。

仓库提供七张合成 CSV。建议用隔离环境做全校导入，因为快速启动已放入少量演示记录。全校核验工具使用独立数据库，按下列依赖顺序导入，详细字段与核验命令见[示例数据](examples/README.md)。

| 顺序 | 数据 | 文件 |
| --- | --- | --- |
| 1 | 教师及可排容量 | `teachers.csv` |
| 2 | 教室及容量 | `rooms.csv` |
| 3 | 行政班 | `admin_classes.csv` |
| 4 | 学生与选科 | `students.csv` |
| 5 | 教学班与同步走班组 | `teaching_classes.csv` |
| 6 | 教学班成员 | `teaching_class_memberships.csv` |
| 7 | 周课时与课程需求 | `course_requirements.csv` |

![学生与选科 CSV 已导入，界面显示提交结果](docs/screenshots/import-roster.png)

*浏览器测试提交 1,761 条合成学生记录后的导入页。*

### 4. 可选使用 AI 整理资料

1. 打开 **AI 接入配置**，选择供应商或自定义协议，填写端点、模型和凭据。支持预设及自定义端点。模型目录可用时可执行模型发现，也可按供应商文档手填模型名。
2. 打开 **AI 对话排课**，填写范围、课程、教师和其他已知约束，按需添加资料。表格、Word、文本 PDF 等可在本地解析。图片和扫描件需要配置 OCR。
3. 逐轮补充缺失或矛盾的信息，查看来源、待解决问题和结构化计划。如界面提示资料外发，先核对供应商、模型与待发送内容，再决定是否同意。
4. 确认计划后，系统走校验和排课流程生成未发布草稿。最终发布仍在版本中心操作。

协议、文件类型、外发确认与 OCR 细节见 [AI 资料整理说明](docs/ai-intake.md)。

### 5. 调课、局部重排与发布

1. 在工作台选择一节课，拖动或通过 **调课** 指定目标节次。预检会显示冲突和影响，确认后执行。可锁定固定课时并撤销支持撤销的人工操作。
2. 需要算法重新安排时，打开 **局部重排**，选择对象范围和保留方式。执行后查看基础版本与派生版本的差异，并核对范围外课时。
3. 处理硬冲突、课时缺口及待确认的软偏好。切换到 **版本发布**，选中版本并设置生效日期和结束日期，点击 **检查并发布**。
4. 在同页选择 **Excel** 或 **PDF**，等待导出任务完成后下载。修改已发布课表时，从既有版本派生新草稿。教师账号的查看与导出范围由角色和档案绑定决定。

![工作台的局部重排弹窗，显示范围、保留方式和影响](docs/screenshots/replan-preview.png)

*局部重排预览。确认范围和保留方式后再运行求解。*

![版本中心中的已发布状态和导出操作](docs/screenshots/publish-export.png)

*在版本中心完成发布后，可生成 Excel 或 PDF 文件。*

更多操作规则见[协同调课](docs/collaborative-scheduling.md)、[账号管理](docs/account-management.md)和[权限矩阵](docs/permissions.md)。

## 生产部署

生产 Compose 面向**单机 HTTPS**。建议在 Linux x86-64 主机部署，OCR Worker 使用 `linux/amd64`。准备 Docker Engine、支持 `up --wait` 的 Compose v2、Python 3.13、一个可解析的域名、域名匹配的证书，以及供镜像构建和备份使用的磁盘空间。宿主只需对计划服务的网络开放 **443**。

> **部署验证状态** · `v0.1.0` 的 GitHub Actions 在 `npm audit` 报告依赖漏洞后停止，镜像构建作业被跳过。以下为现有部署模板的使用步骤。接入学校数据前，应更新并复核依赖，并在目标主机完成部署验收。 [CI 记录](https://github.com/1Cyril279/Course-Scheduling-Agent/actions/runs/46423338147)

### 1. 准备独立配置和证书

在源码根目录执行。以下示例假设当前运维账号可以通过 `sudo` 创建 `/srv/scheduler`。

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements.lock

sudo install -d -m 700 -o "$(id -u)" -g "$(id -g)" \
  /srv/scheduler /srv/scheduler/tls /srv/scheduler/backups
if [ ! -e /srv/scheduler/production.env ]; then
  install -m 600 deploy/production.env.example /srv/scheduler/production.env
fi
```

编辑 `/srv/scheduler/production.env`，至少完成以下配置。模板里的占位值必须换成实际值。

| 配置 | 填写方式 |
| --- | --- |
| `SERVER_NAME`、`TLS_DIR` | 填实际域名及 `/srv/scheduler/tls`。将 `fullchain.pem` 和 `privkey.pem` 放入该目录，私钥权限为 600。 |
| `POSTGRES_IMAGE`、`REDIS_IMAGE`、`MINIO_IMAGE` | 使用已审查且可拉取的 PostgreSQL 17、Redis 7、MinIO 镜像，以 `registry/image@sha256:…` 固定摘要。 |
| 数据库、Redis、应用与对象存储凭据 | 每项独立生成。用于连接串的密码使用 URL 安全字符，例如单独执行 `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`。 |
| `AI_CREDENTIAL_MASTER_KEY` | 单独生成 32 字节 URL-safe Base64 密钥，用于加密 AI 供应商凭据。与生产备份一起安全保存。 |
| `BOOTSTRAP_ADMIN_PASSWORD` | 独立的生产配置校验值。真正的首位管理员密码在初始化命令中交互设置。 |

生成 AI 凭据密钥：

```bash
python3 -c 'import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'
```

镜像来源、证书验收及 OCR 构建说明见[生产部署与恢复手册](docs/production-deployment.md)。OCR 使用独立的 Python 3.11 锁文件和预载模型，API 镜像使用 Python 3.13。

### 2. 预检、构建和启动

以下命令在同一个 Bash 会话、源码根目录运行。

```bash
.venv/bin/python -m scripts.production_preflight --env /srv/scheduler/production.env

compose() {
  docker compose --env-file /srv/scheduler/production.env \
    -p scheduler-production -f deploy/compose.production.yml "$@"
}

compose config --quiet
compose build
compose up -d --wait
compose ps -a
```

Compose 先配置数据库角色并运行迁移、初始化对象存储，再启动 API、任务进程和 HTTPS Web。若启动失败，先看 `compose ps -a`，再按失败服务执行 `compose logs --tail=100 服务名`。

### 3. 初始化学校和首位管理员

使用稳定的学校 UUID，运维端保存后供重复初始化与恢复核对使用。下方 UUID 和学校名是命令示例，部署时替换。

```bash
compose run --rm bootstrap \
  --school-id 9bb7fc52-77b2-4f65-8d8c-d47872b299a6 \
  --school-name '示例高中' \
  --admin-username school-admin
```

按提示输入至少 12 字符的密码。访问学校 HTTPS 域名，用该账号登录并完成首次改密。生产环境从空学校开始，随后创建学期、发布作息并导入业务资料。

### 4. 验证和维护

```bash
curl --fail --show-error https://scheduler.school.internal/api/health
curl --fail --show-error https://scheduler.school.internal/api/ready
compose run --rm --no-deps api python -m scripts.verify_postgres_rls
```

替换上述域名，并配置可信 CA。存活由 `/api/health` 检查，`/api/ready` 检查数据库、迁移、Redis 与对象存储等依赖。用独立测试学校做一次导入、排课、调课、发布和下载的 HTTPS 验收，再检查实际需要的 AI/OCR 路径。

备份应包含 PostgreSQL、对象存储、环境和 TLS、匹配版本的镜像，并在隔离项目中演练恢复。仓库提供 `scripts.backup_production`、`scripts.restore_production` 与 systemd 定时器模板。备份需要维护窗口，升级前先备份并确认 Worker 与迁移的顺序。具体命令、停机范围及恢复验收见[生产部署与恢复手册](docs/production-deployment.md)。

下方命令演示先备份后做隔离恢复。备份目录、恢复目录和恢复项目名均应未被使用。

```bash
backup_id="$(date -u +%Y%m%dT%H%M%SZ)"
backup_dir="/srv/scheduler/backups/$backup_id"

.venv/bin/python -m scripts.backup_production \
  --env /srv/scheduler/production.env --project scheduler-production \
  --destination "$backup_dir" --allow-downtime

.venv/bin/python -m scripts.restore_production \
  --backup "$backup_dir" --project "scheduler-restore-${backup_id,,}" \
  --directory "/srv/scheduler/restore-$backup_id"
```

## 技术栈与架构

| 层 | 技术 | 职责 |
| --- | --- | --- |
| Web | React、TypeScript、Vite、TanStack Query、dnd-kit | 数据导入、周课表、拖放调课、版本和导出界面 |
| API 与数据 | FastAPI、Pydantic、SQLAlchemy、Alembic | OpenAPI、请求校验、事务和数据库迁移 |
| 求解 | Google OR-Tools CP-SAT、独立校验器 | 约束建模、软偏好优化和结果复核 |
| 队列 | Celery、Redis、事务 Outbox | 求解、AI 和导出任务的投递与恢复 |
| 存储 | SQLite（本地）、PostgreSQL（生产）、S3 / MinIO | 业务状态、学校隔离、上传和导出文件 |
| 文档与 AI | openpyxl、python-docx、pypdf、ReportLab、PaddleOCR | 表格与文档解析、PDF 生成、OCR 和供应商适配 |
| 部署与测试 | Docker Compose、Nginx、GitHub Actions、pytest、Vitest、Playwright | HTTPS 入口、构建、工程检查和浏览器工作流 |

```mermaid
flowchart LR
    W["React Web"] --> A["FastAPI"]
    A --> P[("PostgreSQL")]
    A --> O["事务 Outbox"]
    O --> Q[("Redis / Celery")]
    Q --> S["求解 Worker"]
    Q --> I["AI / OCR Worker"]
    Q --> E["通用 Worker / 导出"]
    S --> V["CP-SAT → 独立校验"]
    I --> F[("S3 / MinIO")]
    E --> F
    A -. "SSE 进度" .-> W
```

后端采用模块化单体与独立 Worker。数据库保存业务事实与任务状态，Redis 负责队列传输。本地演示用 SQLite、文件目录和进程内任务执行。生产使用 PostgreSQL RLS 加上应用层权限。AI 输入经过结构化与确认，排课求解使用固定输入快照，课表发布前再次独立校验。

| 路径 | 内容 |
| --- | --- |
| `apps/web`、`apps/api`、`apps/worker` | 前端、API 与任务入口 |
| `backend/modules`、`backend/services`、`backend/solver` | 领域、业务用例、求解与校验 |
| `contracts/openapi`、`migrations` | OpenAPI 与数据库迁移 |
| `tests`、`national_benchmark`、`examples` | 自动化测试、基准和合成数据 |
| `deploy`、`scripts` | 部署配置、运行与维护工具 |

进一步阅读[架构说明](docs/architecture/overview.md)。

## 开发与验证

```bash
make install
make check
make contract
python3 examples/audit_school_data.py
.venv/bin/python -m scripts.verify_full_school --imports-only
.venv/bin/python -m national_benchmark.run small output/benchmark-small
```

`make check` 运行 Ruff、mypy、后端测试、前端测试及生产构建。修改 API 后重新执行 `make contract` 并提交生成文件。基准命令要求输出目录事先不存在。

```bash
cd apps/web
npx playwright install chromium
npm run e2e -- --project=chromium
```

安装对应浏览器后可将项目改为 `firefox` 或 `webkit`。端到端测试使用隔离数据库，详细说明见[测试策略](docs/testing.md)。仓库的规模示例来自合成负载，本地功能与浏览器测试通过后，生产仍以目标服务器验收结果为准。

### 常见问题

| 现象 | 检查 |
| --- | --- |
| 页面无法访问 | 使用启动脚本输出的端口，查看 API 和前端日志。 |
| 上传后不能提交 | 检查文件格式、字段映射和阻断项。若使用旧版中文 CSV，可显式选择 GB18030 再检查。 |
| 开始排课按钮不可用 | 检查学期、范围、已发布作息、课程需求、教师容量及是否有仍在运行的任务。 |
| 有草稿但不能发布 | 在工作台修复硬冲突和课时缺口，审阅软偏好，并检查生效区间。 |
| AI 无法使用 | 检查端点、协议、模型名、凭据和外发确认。带扫描件时查看 OCR Worker。 |
| 生产健康或就绪失败 | 用 `compose ps -a` 与日志定位角色配置、迁移、对象存储或服务依赖。 |

## 许可证

项目代码与文档采用 [MIT License](LICENSE)，版权声明见许可证文件。Noto Sans SC 和依赖的许可见[第三方声明](THIRD_PARTY_NOTICES.md)。贡献方式见[贡献指南](CONTRIBUTING.md)。

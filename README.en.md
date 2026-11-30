# Course-Scheduling-Agent

[简体中文](README.md) · [MIT License](LICENSE)

Constraint-based timetabling and AI-assisted data intake for Chinese high schools. The system supports homerooms, elective teaching groups, and the 3+1+2 subject-selection model. It covers data import, timetable generation, manual adjustments, publishing, and Excel / PDF export.

[Quick start](#quick-start) · [User guide](#user-guide) · [Production deployment](#production-deployment) · [Technology and architecture](#technology-and-architecture) · [Development and testing](#development-and-testing)

![Weekly timetable, object list, and lesson inspector in the workbench](docs/screenshots/workbench.png)

*The timetable workbench. Screenshots in this guide show the running application with synthetic data. The interface is in Chinese, so this guide includes the original menu and button labels.*

## Quick start

Install **Python 3.13 or 3.14, Node.js 22.12+, and npm**. The launcher runs on macOS and Linux. On Windows, use WSL2.

```bash
git clone https://github.com/1Cyril279/Course-Scheduling-Agent.git
cd Course-Scheduling-Agent
./start-local.sh --no-open
```

Open the address printed in the terminal, usually `http://127.0.0.1:5173`. The API normally listens on `127.0.0.1:8000` and serves development API documentation at `/api/docs`. If either port is busy, the launcher selects the next free port. Press Ctrl+C to stop both services.

The first run installs dependencies, migrates the SQLite database, and seeds a small demo term. Sign in as **`admin` / `admin123`** for the local demo. Set `LOCAL_ADMIN_PASSWORD` before the first launch to choose a different password. An existing account keeps its password. Data is saved to `scheduler-dev.db` and `storage/` by default. Use `LOCAL_DATABASE_URL` and `LOCAL_STORAGE_ROOT` to run an isolated demo.

## User guide

### 1. Generate a timetable from the demo

Select the seeded term at the top of the page and open **Automatic Scheduling (自动排课)**. Once the readiness checks pass, select the available scope and click **Start Scheduling (开始排课)**. When the job finishes, click **Open Timetable Workbench (打开课表工作台)**. This workflow works without a model account or API key.

The workbench shows lessons by homeroom, teaching group, teacher, or room. Review lesson coverage, hard conflicts, and soft preferences. A complete feasible draft can proceed to adjustment and publishing. If a draft is marked incomplete, review the reported data or constraint issues and run the solver again.

### 2. Configure a term, bell schedule, and rules

Create a term from the **Overview (总览)** setup form or **New Term (新建学期)** in the navigation. Set its dates and teaching days. Use **Constraints (约束设置)** to review schedulable periods, double-period boundaries, and rules. Maintain subjects, course requirements, teachers, and rooms in **Scheduling Data (排课数据)**.

- **Hard constraints** cover simultaneous use of teachers, classes, students, and rooms, as well as forbidden periods, capacities, and synchronized elective groups.
- **Soft preferences** express desirable or undesirable times and can be weighted by course importance. Unmet preferences appear for review before publication.
- New jobs use the current published bell schedule. Existing timetable versions retain the bell-schedule snapshot used when they were created.

See [bell schedules and course policy](docs/schedule-configuration.md) and the [rule catalog](docs/rule-catalog.md) for configuration details.

### 3. Import CSV or Excel

Open **Data Import (数据导入)**, choose the data type, select a `.csv` or `.xlsx` file, and click **Upload and Check (上传并检查)**. Review the field mapping and data preview. Correct blocking errors and run validation again. Review any pending items, then click **Confirm Import (确认正式导入)**. Check the resulting records under **Scheduling Data (排课数据)**.

The repository includes seven synthetic CSV files. Use a separate environment for full-school import because the quick-start database already contains demo records. The full-school verification script imports the files in the following order into an isolated database. See the [sample data guide](examples/README.md) for the commands.

| Order | Data | File |
| --- | --- | --- |
| 1 | Teachers and weekly capacity | `teachers.csv` |
| 2 | Rooms and capacities | `rooms.csv` |
| 3 | Homerooms | `admin_classes.csv` |
| 4 | Students and subject choices | `students.csv` |
| 5 | Teaching classes and synchronized elective groups | `teaching_classes.csv` |
| 6 | Teaching class memberships | `teaching_class_memberships.csv` |
| 7 | Course requirements and weekly lesson counts | `course_requirements.csv` |

![Data Import page after committing a student and elective-choice CSV](docs/screenshots/import-roster.png)

*The import page after a browser test committed 1,761 synthetic student records.*

### 4. Optionally use AI-assisted intake

1. Open **AI Provider Settings (AI 接入配置)**. Choose a provider preset or custom protocol, then enter the endpoint, model, and credentials. Use model discovery when supported or enter the model name from your provider's documentation.
2. Open **AI Scheduling Conversation (AI 对话排课)**. Describe the scope, lessons, teachers, and known constraints, then attach source files as needed. Spreadsheets, Word documents, and text PDFs can be parsed locally. Images and scanned documents require OCR configuration.
3. Answer follow-up questions and inspect the sources, unresolved issues, and structured plan. If prompted to consent to sending data, review the provider, model, and data before authorizing the transfer.
4. Confirm the plan to validate the inputs and generate an unpublished draft. Review and publish the timetable in the version center.

See the [AI intake guide](docs/ai-intake.md) for protocols, supported files, consent and OCR.

### 5. Adjust, replan, publish, and export

1. In the workbench, select a lesson. Drag it or use **Move Lesson (调课)** to choose a destination slot. Review the preflight and confirm the move. Lock fixed lessons and use Undo for supported manual operations.
2. Open **Partial Replan (局部重排)** to select the affected objects and what to preserve. After the run, compare the resulting version with its base and check lessons outside the selected scope.
3. Resolve hard conflicts and missing lessons. Review any outstanding soft preferences. Open **Publish Versions (版本发布)**, select a version and effective dates, and click **Check and Publish (检查并发布)**.
4. In the same view, choose **Excel** or **PDF** and download the file after the export job completes. Derive a new draft to change a published timetable. Teacher accounts are scoped by their role and linked teacher record.

![Partial replan dialog showing scope, preservation mode, and impact](docs/screenshots/replan-preview.png)

*Review the scope and preservation mode before starting a partial replan.*

![Version center showing a published timetable and export controls](docs/screenshots/publish-export.png)

*Use the version center to publish a timetable and generate Excel or PDF files.*

See [collaborative scheduling](docs/collaborative-scheduling.md), [account management](docs/account-management.md), and the [permissions matrix](docs/permissions.md).

## Production deployment

The production Compose stack targets a **single-host HTTPS installation**. Use a Linux x86-64 host if possible because the OCR worker targets `linux/amd64`. Prepare Docker Engine, Compose v2 with `up --wait` support, Python 3.13, a resolvable hostname and matching TLS certificate, and disk space for builds and backups. Expose **443** only to the networks that need access.

> **Deployment verification** · The `v0.1.0` workflow stopped after `npm audit` reported dependency vulnerabilities, and the image build job was skipped. The steps below describe the supplied deployment templates. Update and recheck the dependencies and verify the target host before using school data. [CI run](https://github.com/1Cyril279/Course-Scheduling-Agent/actions/runs/46423338147)

### 1. Prepare configuration and certificates

Run the following from the repository root. This example assumes the operator can create `/srv/scheduler` using `sudo`.

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements.lock

sudo install -d -m 700 -o "$(id -u)" -g "$(id -g)" \
  /srv/scheduler /srv/scheduler/tls /srv/scheduler/backups
if [ ! -e /srv/scheduler/production.env ]; then
  install -m 600 deploy/production.env.example /srv/scheduler/production.env
fi
```

Edit `/srv/scheduler/production.env` and replace all placeholders. The main settings are listed below.

| Settings | What to enter |
| --- | --- |
| `SERVER_NAME`, `TLS_DIR` | Set the actual hostname and `/srv/scheduler/tls`. Put `fullchain.pem` and `privkey.pem` in that directory and set the key's mode to 600. |
| `POSTGRES_IMAGE`, `REDIS_IMAGE`, `MINIO_IMAGE` | Use reviewed, accessible PostgreSQL 17, Redis 7, and MinIO images pinned as `registry/image@sha256:…`. |
| Database, Redis, application, and object-storage credentials | Generate independent values. Passwords used in connection URLs must be URL-safe. Run `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` separately for each such password. |
| `AI_CREDENTIAL_MASTER_KEY` | Generate a separate URL-safe Base64 key encoding 32 random bytes. Back it up securely with the production data. |
| `BOOTSTRAP_ADMIN_PASSWORD` | Set a separate value to satisfy production configuration checks. Enter the actual first administrator password interactively during bootstrap. |

Generate the AI credential key with:

```bash
python3 -c 'import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'
```

See the [production operations and recovery guide](docs/production-deployment.md) (Chinese) for image sourcing, TLS, and OCR builds. The OCR image uses its own Python 3.11 lockfile and preloaded models. The API image uses Python 3.13.

### 2. Preflight, build, and start

Run these commands from the repository root in the same Bash session.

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

Compose configures database roles, runs migrations, and initializes object storage before bringing up the API, workers, and HTTPS frontend. If startup fails, use `compose ps -a` and `compose logs --tail=100 SERVICE_NAME` to identify the service and cause.

### 3. Bootstrap the school and administrator

Keep the school UUID stable and record it for later bootstrap or recovery checks. Replace the example values below.

```bash
compose run --rm bootstrap \
  --school-id 9bb7fc52-77b2-4f65-8d8c-d47872b299a6 \
  --school-name 'Example High School' \
  --admin-username school-admin
```

Enter a password of at least 12 characters when prompted. Open the school's HTTPS URL, sign in, and complete the first-login password change. Production starts with an empty school. Create a term, publish its bell schedule, and import the school records.

### 4. Verify and maintain the deployment

```bash
curl --fail --show-error https://scheduler.school.internal/api/health
curl --fail --show-error https://scheduler.school.internal/api/ready
compose run --rm --no-deps api python -m scripts.verify_postgres_rls
```

Replace the example hostname and configure trust for the certificate authority. The health endpoint checks the API process. The readiness endpoint checks dependencies such as the database, migrations, Redis, and object storage. Use an isolated test school to verify import, generation, manual adjustment, publishing, and export over HTTPS. Exercise AI intake and OCR if the installation will use them.

Back up PostgreSQL, objects, environment secrets, TLS files, and the matching application images. Test restoration under an isolated Compose project. The repository includes `scripts.backup_production`, `scripts.restore_production`, and a systemd timer template. Plan a maintenance window for backups and follow the worker and migration sequence when upgrading. See the [production operations and recovery guide](docs/production-deployment.md) for commands and recovery checks.

The following example backs up production and restores into a separate project. Use new paths and an unused restore project name.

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

## Technology and architecture

| Layer | Stack | Role |
| --- | --- | --- |
| Web | React, TypeScript, Vite, TanStack Query, dnd-kit | Data import, weekly grid, drag-and-drop editing, versions, and export |
| API and data | FastAPI, Pydantic, SQLAlchemy, Alembic | OpenAPI, request validation, transactions, and migrations |
| Solver | Google OR-Tools CP-SAT, independent validator | Constraint modeling, preference optimization, and result validation |
| Tasks | Celery, Redis, transactional outbox | Scheduling, AI, and export job delivery and recovery |
| Storage | SQLite locally, PostgreSQL in production, S3 / MinIO | Application data, school isolation, uploads, and exports |
| Documents and AI | openpyxl, python-docx, pypdf, ReportLab, PaddleOCR | File parsing, PDF generation, OCR, and provider adapters |
| Delivery and tests | Docker Compose, Nginx, GitHub Actions, pytest, Vitest, Playwright | HTTPS, builds, engineering checks, and browser flows |

```mermaid
flowchart LR
    W["React Web"] --> A["FastAPI"]
    A --> P[("PostgreSQL")]
    A --> O["Transactional outbox"]
    O --> Q[("Redis / Celery")]
    Q --> S["Scheduling worker"]
    Q --> I["AI / OCR worker"]
    Q --> E["General worker / export"]
    S --> V["CP-SAT → independent validation"]
    I --> F[("S3 / MinIO")]
    E --> F
    A -. "SSE progress" .-> W
```

The backend is a modular monolith with separate workers. The database holds application records and job state. Redis transports job messages. Local demo mode uses SQLite, local files, and in-process execution. Production combines PostgreSQL row-level security with application permissions. AI-derived data goes through structured validation and confirmation. The solver reads a fixed input snapshot, and publication runs the independent checks again.

| Path | Contents |
| --- | --- |
| `apps/web`, `apps/api`, `apps/worker` | Frontend, API, and worker entry points |
| `backend/modules`, `backend/services`, `backend/solver` | Domain logic, application services, solver, and validator |
| `contracts/openapi`, `migrations` | OpenAPI contract and database migrations |
| `tests`, `national_benchmark`, `examples` | Automated tests, benchmarks, and synthetic data |
| `deploy`, `scripts` | Deployment configuration and operations tools |

See the [architecture overview](docs/architecture/overview.md) for details.

## Development and testing

```bash
make install
make check
make contract
python3 examples/audit_school_data.py
.venv/bin/python -m scripts.verify_full_school --imports-only
.venv/bin/python -m national_benchmark.run small output/benchmark-small
```

`make check` runs Ruff, mypy, backend and frontend tests, and the production web build. After changing the API, run `make contract` and commit the generated files. Use a new output directory for each benchmark run.

```bash
cd apps/web
npx playwright install chromium
npm run e2e -- --project=chromium
```

To use `firefox` or `webkit`, install the corresponding browser first. Browser tests use isolated databases. See the [testing guide](docs/testing.md). Benchmarks use synthetic data. Validate the target environment separately before deploying it for school use.

### Troubleshooting

| Symptom | Check |
| --- | --- |
| The page is unreachable | Use the address printed by the launcher and inspect the API and web logs. |
| The import cannot be committed | Check file type, field mappings, and blocking validation issues. Select GB18030 explicitly for legacy Chinese CSV if needed. |
| Start Scheduling is disabled | Check the term, scope, published bell schedule, course requirements, teacher capacity, and active jobs. |
| A draft cannot be published | Fix hard conflicts or missing lessons, review soft preferences, and check the effective dates. |
| AI intake fails | Check the endpoint, protocol, model name, credentials, and data-sharing consent. Inspect the OCR worker for scanned uploads. |
| Production health or readiness fails | Inspect `compose ps -a` and service logs for role, migration, storage, and dependency failures. |

## License

Code and project documentation use the [MIT License](LICENSE), which includes the copyright notices. See the [third-party notices](THIRD_PARTY_NOTICES.md) for the bundled Noto Sans SC font and dependencies, and the [contribution guide](CONTRIBUTING.md) for development contributions.

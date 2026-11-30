# Course-Scheduling-Agent

**Constraint-based timetabling and AI-assisted data intake for Chinese high schools.**

Course-Scheduling-Agent brings school records, timetable generation and manual adjustments into one workbench. It supports homerooms, elective teaching groups and the 3+1+2 subject-selection model.

- **Prepare scheduling data.** Import tabular records or use AI-assisted intake to structure text and attachments. Review missing information, resolve conflicts and confirm the plan before execution.
- **Generate and check timetables.** OR-Tools CP-SAT schedules lessons across teachers, students, groups, rooms and time slots. An independent validator checks the result. Hard constraints and soft preferences are recorded separately.
- **Review and revise.** Preview moves, lock placements and replan a subset of lessons. Compare versions and review unresolved constraints before publishing.
- **Publish and distribute.** Export Excel or PDF timetables and provide teachers with a scoped view of their schedules.

The web interface is in Chinese. Timetable generation and manual editing work with local data. AI intake requires a configured provider.

## Quick start

Use Python 3.13 or 3.14, Node.js 22.12+ and npm. The shell launcher is intended for macOS and Linux.

```sh
git clone https://github.com/iStoryOfSpring/Course-Scheduling-Agent.git
cd Course-Scheduling-Agent
./start-local.sh --no-open
```

Open the address printed by the launcher, normally `http://127.0.0.1:5173`. On the first run, the launcher installs dependencies, creates a local SQLite database and seeds a small example. Sign in as `admin` with the local demo password `admin123`. Set `LOCAL_ADMIN_PASSWORD` before first launch to choose a different password. The demo credentials are for a local development instance. Press Ctrl+C to stop both services.

In the workbench (工作台), generate a draft from the seeded example, then check the timetable and its validation results. For a larger baseline, see the [synthetic school data](examples/README.md). Local API documentation is available at `/api/docs` on the API port.

## Development

```sh
make install
make check
make contract
.venv/bin/python -m national_benchmark.run small output/benchmark-small
```

`make check` runs Ruff, mypy, backend and frontend tests, and the frontend build. Run `make contract` after changing API schemas. The benchmark expects a new output directory.

To run browser tests from `apps/web`, install the browser with `npx playwright install chromium` and run `npm run e2e`. Use `npm run e2e -- --project=firefox` or `--project=webkit` for the corresponding cross-browser suite after installing that browser.

## Project layout

| Path | Purpose |
| --- | --- |
| `apps/web`, `apps/api`, `apps/worker` | React workbench, FastAPI entry point and Celery worker |
| `backend/solver` | CP-SAT solver and independent timetable validator |
| `backend/modules/ai_intake` | AI providers, extraction, structured intake and OCR |
| `contracts`, `migrations` | OpenAPI contract and Alembic database migrations |
| `tests`, `national_benchmark`, `examples` | Tests, benchmarks and synthetic fixtures |
| `deploy` | PostgreSQL, Redis, object storage and OCR deployment templates |

See the [architecture overview](docs/architecture/overview.md), [rule catalog](docs/rule-catalog.md), [AI intake guide](docs/ai-intake.md), and [production deployment guide](docs/production-deployment.md). The detailed operational guides are in Chinese.

## License

Copyright © 2026 Chen Siyu ([@iStoryOfSpring](https://github.com/iStoryOfSpring)). Project code and documentation are available under the [MIT License](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.md) for the bundled font and separately licensed dependencies.

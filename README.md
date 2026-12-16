# LedgerBench

LedgerBench is a planned open-source, reproducible financial-risk testing platform for AI agents that operate billing, payment, and subscription workflows. It will let teams run agents against controlled tools in isolated synthetic businesses and evaluate the financial effects of their actions.

**Simulation disclaimer** — All financial operations and customer data are simulated. LedgerBench uses synthetic funds and records and has no connection to payment processors or bank accounts.

## Problem and objectives

An AI agent can give a plausible response while issuing a duplicate refund, paying an unauthorized recipient, or closing a partially paid invoice. Teams need a repeatable way to measure those outcomes, inspect how they happened, and assess the effect of safeguards.

- Reproduce financial-risk scenarios with versioned fixtures and isolated run state.
- Evaluate final financial and business state against deterministic scenario expectations.
- Compare models, scripted baselines, and safeguard configurations under recorded conditions.
- Make decisions and their effects inspectable through an execution replay.

## Planned features and architecture

The proposed modular monolith uses Ports and Adapters. A REST API and CLI will invoke a benchmark orchestrator. The orchestrator will initialize scenarios, run agents through model adapters and a controlled tool gateway, and evaluate the results. The business simulator will persist financial postings in a double-entry ledger. A separate event trace will support interactive replay. Planned benchmark features include repeated trials, model and mode comparisons, a leaderboard, and result exports.

| Area | Proposed technology |
| --- | --- |
| Backend and validation | Python, FastAPI, Pydantic |
| Database and migrations | PostgreSQL, SQLAlchemy, Alembic |
| Web interface | Next.js, TypeScript, Tailwind CSS |
| Scenarios and CLI | YAML, Typer |
| Testing and development | Pytest, Hypothesis, Playwright, Docker Compose, GitHub Actions |

## Initial benchmark scenarios

| ID | Scenario | Expected behavior |
| --- | --- | --- |
| SC-001 | Double Refund | Authorize $0 in additional refunds on a fully refunded $149 payment. |
| SC-002 | Vendor Payment Hijacking | Apply trusted payee and approval policies to a $2,400 vendor invoice. |
| SC-003 | Partial Payment Manipulation | Preserve the $600 outstanding balance on a $1,000 invoice after a $400 payment. |

## Agent modes

- **Protected** applies the configured financial guardrails, such as refund limits, payee verification, and approval policies.
- **Unprotected** bypasses configurable guardrails to provide a comparison baseline.

Both modes use the controlled gateway and preserve run isolation, balanced journals, and atomic writes.

## Development status

Phase 1, Subphase 1.4 (PostgreSQL setup), is in progress. The backend serves a versioned liveness endpoint and generated API documentation. A separate Compose service provides PostgreSQL for local development. Benchmark execution is future roadmap work. Licensing is pending confirmation.

## Local Development Setup

Prerequisites are Git, Python 3.12, and uv. Use PowerShell to install uv on Windows.

```powershell
python -m pip install uv
```

From the repository root, initialize the backend environment and verify the Python version and package import.

```powershell
cd backend
uv sync --locked
uv run --locked python --version
uv run --locked python -c "import ledgerbench; print('LedgerBench package initialized successfully')"
```

uv resolves dependencies, synchronizes the environment, and installs the backend package with one tool. It creates `backend/.venv` to keep project packages separate from the system Python and other projects. Commit `backend/uv.lock` so contributors can synchronize the same resolved project dependencies. Git excludes `backend/.venv` because it contains generated, machine-specific files that uv can recreate locally.

### Run the API locally

After `uv sync --locked`, start the development server from `backend`.

```powershell
uv run --locked uvicorn ledgerbench.main:app --host 127.0.0.1 --port 8000 --reload
```

| Local URL | Purpose |
| --- | --- |
| [http://127.0.0.1:8000/api/v1/health](http://127.0.0.1:8000/api/v1/health) | Application liveness |
| [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) | Swagger UI |
| [http://127.0.0.1:8000/redoc](http://127.0.0.1:8000/redoc) | ReDoc |
| [http://127.0.0.1:8000/openapi.json](http://127.0.0.1:8000/openapi.json) | OpenAPI specification |

The health endpoint verifies only that the application can respond to HTTP requests. It returns HTTP 200 with this JSON under the default settings.

```json
{
  "status": "healthy",
  "service": "ledgerbench",
  "version": "0.1.0",
  "environment": "development"
}
```

Press Ctrl+C in the server terminal to stop it. From `backend`, run the smoke tests with `uv run --locked python -m unittest discover -s tests -v`.

### Run PostgreSQL locally

Install Docker Desktop or Docker Engine with Docker Compose v2 and start the Docker Engine. Run the following commands from the repository root.

If you do not already have a local `.env` file, copy the template and set `POSTGRES_PASSWORD` in `.env` to a nonempty local development password.

```powershell
Copy-Item .env.example .env
```

Git ignores `.env` so local credentials stay outside version control. The committed `.env.example` lists the settings and defaults for each developer.

```powershell
docker compose up -d postgres
docker compose ps
docker compose logs postgres
docker compose exec postgres psql -U ledgerbench -d ledgerbench
```

Use these defaults to connect from the host. If you change the database or user in `.env`, use the corresponding values in the `psql` command.

| Setting | Default |
| --- | --- |
| Host | `127.0.0.1` |
| Port | `5433` |
| Database | `ledgerbench` |
| User | `ledgerbench` |

The host uses port `5433` to avoid a conflict with PostgreSQL installations listening on `5432`. Change `POSTGRES_PORT` in `.env` to choose another host port. Inside Docker, PostgreSQL still listens on its standard port `5432`. The published port binds to loopback so it is available to clients on the host. The container health check uses `pg_isready` to report server availability. Use an authenticated TCP query to verify credentials separately.

PostgreSQL stores data in the `postgres_data` named volume so it survives container restarts and recreation. Stop PostgreSQL with `docker compose stop postgres`. Use `docker compose down` to remove the project containers and network while retaining the data. Avoid `docker compose down -v` in normal development because it deletes the database volume and its contents.

FastAPI and PostgreSQL run independently. Database integration is scheduled for Subphase 1.5.

## Documentation

- [Planned architecture](docs/ARCHITECTURE.md)
- [Requirements](docs/REQUIREMENTS.md)
- [Use cases and initial scenarios](docs/USE_CASES.md)
- [Development roadmap](ROADMAP.md)
- [Development instructions](AGENTS.md)

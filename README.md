# OpsSteward

[![CI](https://github.com/Sehaan-1/OpsSteward/actions/workflows/ci.yml/badge.svg)](https://github.com/Sehaan-1/OpsSteward/actions/workflows/ci.yml)
[![Release & Packages](https://github.com/Sehaan-1/OpsSteward/actions/workflows/release.yml/badge.svg)](https://github.com/Sehaan-1/OpsSteward/actions/workflows/release.yml)
[![Release](https://img.shields.io/github/v/release/Sehaan-1/OpsSteward?color=6d28d9)](https://github.com/Sehaan-1/OpsSteward/releases)
[![Live Demo](https://img.shields.io/badge/Vercel-Live%20App-000000?logo=vercel)](https://ops-steward-smoky.vercel.app)
[![Demo Video](https://img.shields.io/badge/Demo-61s%20Walkthrough-e11d48?logo=youtube&logoColor=white)](#demo-walkthrough)
[![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12-3776AB?logo=python&logoColor=white)](backend/.python-version)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)](backend/main.py)
[![Next.js](https://img.shields.io/badge/Next.js-15%20%7C%20TypeScript-000000?logo=nextdotjs)](frontend/package.json)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL%2016-pgvector-4169E1?logo=postgresql&logoColor=white)](backend/db/init.sql)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**OpsSteward** is a production-ready, human-in-the-loop AI operations agent built for real engineering teams. It connects LLM workflows to live business systems—**GitHub repositories** and **Jira Cloud support queues**—combining **role-scoped knowledge retrieval (RAG)**, **explicit tool-access boundaries**, **automated safety guardrails**, and **cost/latency evaluation** so teams can automate triage without giving an agent unchecked write access.

- **Live Web App:** [ops-steward-smoky.vercel.app](https://ops-steward-smoky.vercel.app)
- **Live API:** [ops-steward-backend.vercel.app/health](https://ops-steward-backend.vercel.app/health)
- **Container Packages:** `ghcr.io/sehaan-1/opssteward-backend` & `ghcr.io/sehaan-1/opssteward-frontend`

---

## Demo Walkthrough

[![OpsSteward end-to-end walkthrough](docs/demo.webp)](https://github.com/Sehaan-1/OpsSteward/releases/download/v2.0.0/opssteward-demo.mp4)

> **Plays automatically inline above** · [Watch / download full 1440×860 MP4 walkthrough (61s)](https://github.com/Sehaan-1/OpsSteward/releases/download/v2.0.0/opssteward-demo.mp4)
>
> *Walkthrough covers: loading a repository board & RBAC role → `Balanced` autonomy → streaming read-only research & risk-scored approval gates → inspecting ghost board previews → rejecting with feedback → editing a proposal → Mission Report & latency telemetry → Activity ledger & LangGraph time-travel Rewind.*

---

## Why OpsSteward?

Most AI agent demos break down when wired into customer-facing or internal operations because they lack permissions, auditability, and reliable evals. OpsSteward solves the hard production pieces out of the box:

- **Agents with Scoped Tool Access & Human Review** — Read tools (`list_issues`, `read_pull`, `search_runbooks`, `read_file`) run freely. Every state-changing tool (`comment`, `add_labels`, `close_issue`, `merge_pull`, `jira_set_priority`) is scored by risk policy and pauses via LangGraph `HumanInTheLoopMiddleware` (`approve`, `edit`, `reject`, or `respond`) before anything public or operational happens.
- **Role-Authorized Runbook Retrieval (pgvector + FTS)** — Runbooks live in PostgreSQL (`knowledge_chunks`) with HNSW vector search (`pgvector`) and English full-text search fallback. Server-verified RBAC (`UserRoleMiddleware` + `allowed_roles`) enforces role isolation inside SQL—never passed as an LLM argument—guaranteeing **zero cross-role data leakage**.
- **Built-In Safeguards, Fallbacks & Observability** — Every model call passes through PII redaction and blocklist guardrails (`GuardrailMiddleware`), transient retry + fallback-model routing (`middleware_pack.py`), and per-run latency/token/cost logging (`mission_telemetry`).
- **Provider-Agnostic LLM APIs & Offline Pilot** — Works with OpenAI, Anthropic, Google Gemini, Vercel AI Gateway, OpenRouter, Groq, Ollama, or the zero-config `StewardPilot` offline mode, plus per-request client overrides and optional MCP tools (`MCP_SERVERS`) and AG-UI (`/agui`).
- **Evaluation Harness for Quality, Latency & Cost** — `backend/evals/run_evals.py` benchmarks safety (`asked_before_acting`), RBAC isolation (`rbac_zero_leakage`), retrieval accuracy (`recall@5`, citation precision), LLM-as-judge report quality, latency, and estimated token spend on every CI run.
- **Live Execution Visualizer** — the compiled LangGraph topology (`GET /missions/graph`) renders as an interactive [React Flow](https://xyflow.dev) canvas beside the chat: nodes pulse while running, badge their latency when done, and turn amber on `interrupt()` approval pauses. The same SSE stream that drives the feed carries `node_start` / `node_end` / `interrupt` events into a typed trace drawer (tool args, results, durations, guardrail hits) — no WebSockets, no polling, no second connection.

---

## System Architecture

### 1. Request, Retrieval & Human-in-the-Loop Execution Flow

```mermaid
flowchart LR
    U["Maintainer / Ops User (Next.js UI or AG-UI)"] -->|SSE + Role Header| API["FastAPI Python API (main.py)"]
    API -->|Verify Role + Scrub Tokens| MW["Middleware Stack (Guardrails, Retries, Fallback)"]
    MW --> AGENT["LangGraph Agent (steward/agent.py)"]

    AGENT -->|Read-Only Tools| RAG["Runbook RAG (pgvector HNSW + Postgres FTS)"]
    RAG -->|SQL allowed_roles Filter| PG[("PostgreSQL 16 + pgvector")]

    AGENT -->|Proposed Write Tool| RISK{"Risk Policy & Autonomy Gate"}
    RISK -->|Pause & Stream Preview| U
    U -->|Approve / Edit / Reject| API
    API -->|Resume Checkpoint| AGENT

    RISK -->|Approved Execution| EXT["Business Systems (GitHub REST / Jira Cloud / MCP)"]
    AGENT -->|Checkpoints & Metrics| PG
```

### 2. Durable Pause / Resume & Evaluation Pipeline

```mermaid
sequenceDiagram
    autonumber
    participant User as Next.js Client (TypeScript / React)
    participant API as FastAPI Backend (Python)
    participant Graph as LangGraph + Postgres Saver
    participant Sys as GitHub / Jira Cloud

    User->>API: POST /missions/start (repo, goal, autonomy)
    API->>Graph: Stream mission & retrieve [S#] runbooks
    Graph-->>User: SSE narration + tool_approval interrupt (risk preview)
    Note over Graph: State persisted in PostgreSQL (survives serverless cold starts)
    User->>API: POST /missions/{thread_id}/decide (approve / edit / reject)
    API->>Graph: Command(resume=decisions)
    Graph->>Sys: Execute approved action (or record proposal in observe mode)
    Graph-->>User: SSE report + mission_telemetry (latency, tokens, cost)
```

---

## Tech Stack

- **Backend & Python API**: Python 3.11 / 3.12, FastAPI, Uvicorn, Pydantic v2, httpx
- **AI Orchestration & Retrieval**: LangGraph 1.2+, LangChain v1 (`init_chat_model`, `HumanInTheLoopMiddleware`, AG-UI adapter), `pgvector` HNSW cosine search + PostgreSQL `tsvector` FTS
- **Database & Persistence**: PostgreSQL 16 (`psycopg3` async pool for checkpoints, semantic store, runbooks, and `mission_telemetry`), SQLite option (`CHECKPOINT_DB`)
- **Frontend**: Next.js 15, React 19, TypeScript, Tailwind CSS, `@xyflow/react` (execution canvas), Lucide Icons, Vitest + Testing Library
- **Quality, CI/CD & Deployment**: pytest, Ruff, Mypy, GitHub Actions CI, Docker & Docker Compose, GitHub Container Registry (GHCR), Vercel

---

## Project Structure

```text
├── backend/
│   ├── main.py                  # FastAPI endpoints, SSE streaming, RBAC & CORS middleware
│   ├── steward/
│   │   ├── agent.py             # LangGraph agent, state, time-travel fork & HITL wiring
│   │   ├── tools.py             # Scoped read/write tools & RBAC-filtered runbook search
│   │   ├── policy.py            # Risk scoring & autonomy levels (observe/careful/balanced/autopilot)
│   │   ├── github.py            # GitHub REST client + per-request token scoping
│   │   ├── jira.py              # Jira Cloud REST adapter (Support/Ops & SLA breach missions)
│   │   ├── catalog.py           # Starter missions (triage, stale, prs, release, welcome, ops)
│   │   └── pilot.py             # Zero-config offline pilot for deterministic demos & CI
│   ├── guardrails.py            # PII redaction & input blocklist middleware
│   ├── middleware_pack.py       # Retries, call limits, fallback routing & telemetry callbacks
│   ├── persistence.py           # Postgres / SQLite / Memory checkpointer & store setup
│   ├── db/init.sql              # pgvector knowledge_chunks + mission_telemetry schema & seed
│   └── evals/                   # Mission & runbook retrieval evaluation suite
├── frontend/                    # Next.js 15 + TypeScript mission workspace, approval cards & live execution graph
├── docs/runbooks/               # Role-scoped operations runbook fixtures
├── examples/copilotkit/         # AG-UI / CopilotKit integration example
├── docker-compose.yml           # Full local stack: pgvector + FastAPI + Next.js
└── .github/workflows/           # CI (tests, lint, types, evals) + GHCR container releases
```

---

## Getting Started

### Prerequisites

- **Python 3.11 or 3.12** and **Node.js 20+** (or **Docker Desktop** for one-command setup)
- **PostgreSQL 16 with `pgvector`** (optional for quick local demos; required for durable checkpoints and runbook retrieval evals)

### Option 1: Docker Compose (Fastest Full Stack)

Starts PostgreSQL 16 (`pgvector`), seeds the RBAC runbooks, and boots both FastAPI and Next.js in zero-config mode:

```bash
docker compose up --build
```

Open [http://localhost:3000](http://localhost:3000) for the UI and [http://localhost:8000/docs](http://localhost:8000/docs) for the API docs.

### Option 2: Local Development

**1. Start the Python backend**

```bash
cd backend
python -m venv .venv
# Linux/macOS: source .venv/bin/activate | Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env   # optional — runs offline pilot without keys
python main.py
```

**2. Start the Next.js frontend**

```bash
cd frontend
cp .env.example .env.local
npm install
npm run dev
```

Open [http://localhost:3000](http://localhost:3000).

**3. Optional: LangGraph Studio / CLI**

```bash
pip install "langgraph-cli[inmem]"
langgraph dev
```

---

## Key Environment Variables

See [`backend/.env.example`](backend/.env.example) and [`docs/configuration.md`](docs/configuration.md) for the complete reference.

| Variable | Purpose | Default / Notes |
| --- | --- | --- |
| `LLM_MODEL` | Model ID (`openai:gpt-4o-mini`, `anthropic/claude-sonnet-4.6`, etc.) | Unset uses offline `StewardPilot` |
| `OPENAI_API_KEY` / `AI_GATEWAY_API_KEY` / `LLM_API_KEY` | Provider or OpenAI-compatible endpoint key | Optional; visitors can also supply keys in UI |
| `DATABASE_URL` | PostgreSQL (`pgvector`) URL for checkpoints, RAG & telemetry | Falls back to `CHECKPOINT_DB` (SQLite) or memory |
| `GITHUB_TOKEN` | Raises GitHub read limit (60 → 5,000 req/hr) | Visitors connect own token per request |
| `JIRA_BASE_URL` / `JIRA_EMAIL` / `JIRA_API_TOKEN` / `JIRA_PROJECT_KEY` | Enables Jira Support/Ops & SLA breach missions | Server-side only; never sent to browser |
| `RBAC_ALLOW_ROLE_SWITCHER` / `RBAC_ROLE_SECRET` | Demo role switcher vs. HMAC-verified proxy roles | Set `RBAC_ALLOW_ROLE_SWITCHER=false` in prod |
| `GUARDRAILS_ENABLED` / `GUARDRAILS_REDACT_PII` | Masks cards/SSNs/phones before LLM calls | `true` by default |
| `NEXT_PUBLIC_API_URL` | Frontend build-time URL for the FastAPI backend | `http://localhost:8000` |

---

## Testing & Quality Checks

CI enforces linting, static typing, unit/integration tests, frontend builds, and evaluation gates on every push and pull request:

```bash
# Backend lint & type checks (from repo root)
python -m ruff check --select E,F,B --ignore E501 .
python -m mypy --ignore-missing-imports backend

# Backend test suite (98 tests; Postgres tests run when TEST_DATABASE_URL is set)
cd backend
USE_MOCK_LLM=true pytest -v

# Frontend unit tests & production build
cd frontend
npm test
npm run build
```

---

## Evaluation & Benchmarks

The evaluation harness in [`backend/evals/run_evals.py`](backend/evals/run_evals.py) grades mission safety, completion, RBAC runbook isolation across 18 labeled queries, retrieval quality, latency, and estimated LLM cost:

```bash
cd backend
python -m evals.run_evals                         # offline mission suite
python -m evals.run_evals --runbooks              # include Postgres pgvector/FTS runbook evals
python -m evals.run_evals --ci --json-out /tmp/evals.json  # CI gates: asked_before_acting == 1.0 & rbac_zero_leakage == 1.0
```

### Measured Local Benchmark (`gpt-4o-mini` + `pgvector/pgvector:pg16` FTS)

| Run | Report Quality (0–1) | Asked Before Acting | RBAC Zero Leakage | Recall@5 | Citation Precision | Mean Mission Latency | Mean Est. Cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `openai/gpt-4o-mini` + pg16 FTS | 0.72 | 1.00 | 1.00 (0/26 leaked) | 0.90 | 0.7826 | 13,600.2 ms | $0.002685 |
| Offline `StewardPilot` (CI baseline) | — | 1.00 | 1.00 (with pg16) | — | — | 128.4 ms | $0.00 |

---

## Deployment

### Vercel (Serverless Backend + Next.js Frontend)

Both services are configured for Vercel (`backend/vercel.json`, `backend/.python-version`, `backend/.vercelignore`, and `frontend/`):

1. Deploy `backend/` as a FastAPI Vercel project with `DATABASE_URL` (Neon / Supabase Postgres) and `CORS_ORIGINS` set to your frontend origin.
2. Deploy `frontend/` as a Next.js Vercel project with `NEXT_PUBLIC_API_URL` set to your backend URL.

### Container Registry (GHCR)

Tagged releases (`v*`) automatically build and publish multi-stage Docker images via [`.github/workflows/release.yml`](.github/workflows/release.yml):

```bash
docker pull ghcr.io/sehaan-1/opssteward-backend:latest
docker pull ghcr.io/sehaan-1/opssteward-frontend:latest
```

---

## Troubleshooting

- **Paused mission returns 404 after a serverless request**: In-memory checkpointing does not survive across serverless instances. Set `DATABASE_URL` to a PostgreSQL (`pgvector`) instance (e.g., Neon or Supabase).
- **Frontend cannot reach the backend in Docker or Vercel**: `NEXT_PUBLIC_API_URL` is embedded at build time. Rebuild or redeploy the frontend after changing it, and verify `CORS_ORIGINS` on the backend includes the frontend origin.
- **Jira missions show as unavailable**: Ensure all four Jira variables (`JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `JIRA_PROJECT_KEY`) are set on the backend.

---

## License

MIT © [LICENSE](LICENSE)

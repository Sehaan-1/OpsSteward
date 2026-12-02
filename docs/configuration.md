# Configuration

## Docker Compose

Docker Compose 2.24.0 or newer supports the optional backend environment file.
From the repository root, `docker compose up --build` starts the zero-config
mock model and sample repository without creating `backend/.env`.

To configure the backend, copy `backend/.env.example` to `backend/.env` and
edit the copy. Compose loads it when present; do not commit it. The Compose
service sets `CHECKPOINT_DB` to `/app/data/checkpoints.sqlite` and mounts
`./data`, so checkpoints persist across container restarts.

The frontend's `NEXT_PUBLIC_API_URL` is compiled into the browser bundle at
**build time**. It defaults to `http://localhost:8000` for a browser on the
Docker host. To change it, set it in the shell (or the root Compose `.env`)
and rebuild the frontend:

```sh
NEXT_PUBLIC_API_URL=https://api.example.com docker compose up --build
```

In PowerShell, use `$env:NEXT_PUBLIC_API_URL = "https://api.example.com"`
before running `docker compose up --build`. The URL must be reachable from the
**browser**, not just from inside the container; `http://backend:8000` is not a
browser-accessible address. Configure `CORS_ORIGINS` on the backend for the
frontend's origin when needed. `NEXT_PUBLIC_` values are public, so never put
secrets in them. Changing a container's runtime environment alone does not
change the already-built frontend bundle.

For a standalone frontend image, pass the same value with
`docker build --build-arg NEXT_PUBLIC_API_URL=https://api.example.com frontend`.

## LangGraph development server

Install the backend requirements and `langgraph-cli[inmem]`, then run
`langgraph dev` from the repository root. No environment file is required.
If `backend/.env` exists, the graph loads it when built; variables already set
in the process environment take precedence. Copy `backend/.env.example` to
`backend/.env` only when you need local settings or credentials. The file is
gitignored and excluded from Docker build contexts.

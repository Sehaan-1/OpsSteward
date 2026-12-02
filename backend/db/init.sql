CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id BIGSERIAL PRIMARY KEY,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'runbook',
    allowed_roles TEXT[] NOT NULL DEFAULT ARRAY['admin', 'maintainer', 'reviewer', 'viewer'],
    embedding VECTOR(1536),
    search_vector TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('english', coalesce(title, '') || ' ' || coalesce(content, ''))
    ) STORED,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS knowledge_chunks_embedding_hnsw
    ON knowledge_chunks USING hnsw (embedding vector_cosine_ops)
    WHERE embedding IS NOT NULL;
CREATE INDEX IF NOT EXISTS knowledge_chunks_search_gin
    ON knowledge_chunks USING gin (search_vector);
CREATE INDEX IF NOT EXISTS knowledge_chunks_allowed_roles_gin
    ON knowledge_chunks USING gin (allowed_roles);

-- Small, explicitly non-sensitive fixtures make an empty Docker install useful
-- for trying FTS and RBAC immediately. The same idempotent seed runs at startup
-- for existing volumes and external Postgres databases.
INSERT INTO knowledge_chunks (title, content, source, allowed_roles)
SELECT seed.title, seed.content, seed.source, seed.allowed_roles
FROM (VALUES
    (
        'Approval workflow and observe mode',
        'OpsSteward pauses proposed GitHub changes for maintainer review. Review the target, risk notes, and preview before approving, editing, rejecting, or replying. In observe mode, approval records a proposal and does not publish or modify anything.',
        'docs/runbooks/approval-workflow.md',
        ARRAY['admin', 'maintainer', 'reviewer', 'viewer']::TEXT[]
    ),
    (
        'Reviewer runbook: inspect a proposed action',
        'Before approving an action, confirm that its target repository and issue or pull request are correct. Check that public comments are accurate and that the preview does not include secrets or unsupported promises. Reject or edit proposals that need changes.',
        'docs/runbooks/reviewer-checklist.md',
        ARRAY['admin', 'maintainer', 'reviewer']::TEXT[]
    ),
    (
        'Maintainer runbook: pgvector and full-text search',
        'Runbook chunks are stored in knowledge_chunks. Semantic retrieval uses 1536-dimensional embeddings when configured; otherwise search_runbooks uses the English full-text index. Keep allowed_roles narrowly scoped and verify access by switching between reviewer and viewer demo roles.',
        'docs/runbooks/maintainer-database.md',
        ARRAY['admin', 'maintainer']::TEXT[]
    )
) AS seed(title, content, source, allowed_roles)
WHERE NOT EXISTS (
    SELECT 1 FROM knowledge_chunks AS existing
    WHERE existing.title = seed.title AND existing.source = seed.source
);

-- One row per streamed graph invocation; no prompts or user credentials are stored.
CREATE TABLE IF NOT EXISTS mission_telemetry (
    run_id UUID PRIMARY KEY,
    thread_id TEXT NOT NULL,
    mission_id TEXT,
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ NOT NULL,
    retrieval_ms BIGINT NOT NULL DEFAULT 0,
    llm_ms BIGINT NOT NULL DEFAULT 0,
    elapsed_ms BIGINT NOT NULL DEFAULT 0,
    prompt_tokens BIGINT NOT NULL DEFAULT 0,
    completion_tokens BIGINT NOT NULL DEFAULT 0,
    token_counts_estimated BOOLEAN NOT NULL DEFAULT FALSE,
    message_count INTEGER,
    est_cost_usd NUMERIC(14, 8),
    model_used TEXT,
    fallback_triggered BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS mission_telemetry_thread_finished_idx
    ON mission_telemetry (thread_id, finished_at DESC);

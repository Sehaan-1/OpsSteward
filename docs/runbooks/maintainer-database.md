# Maintainer runbook: pgvector and full-text search

Runbook chunks are stored in `knowledge_chunks`. Semantic retrieval uses 1536-dimensional embeddings when configured; otherwise `search_runbooks` uses the English full-text index. Keep `allowed_roles` narrowly scoped and verify access by switching between reviewer and viewer demo roles.

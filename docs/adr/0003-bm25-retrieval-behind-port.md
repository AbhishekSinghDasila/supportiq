# ADR 0003 — BM25 retrieval behind a `Retriever` port

**Status:** accepted

## Context
RAG needs retrieval. Vector databases add infra, embedding cost, and an extra
data-leak surface. KB articles are short, keyword-rich support docs where
lexical retrieval performs well.

## Decision
Ship a pure-Python BM25 retriever over `kb_chunks`, always filtered by tenant.
Expose it through the `Retriever` port so pgvector / OpenSearch hybrid search can
replace it without touching services.

## Consequences
+ Zero extra infrastructure; deterministic and explainable.
− Weaker on paraphrased queries; revisit when KB size per tenant > ~10k chunks or
  eval shows recall gaps.

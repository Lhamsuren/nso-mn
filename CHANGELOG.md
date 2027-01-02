# Changelog

## Unreleased

- Mark the `mcp` extra as Python 3.11+ so resolvers such as `uv sync` succeed for the 3.10 core.

## 0.3.1 (2027-01-02)

- Reject unknown tool arguments (for example a misspelled `selections`) with an error instead of silently ignoring them; tool schemas set `additionalProperties: false`.

## 0.3.0 (2027-01-02)

- Add opt-in stateless Streamable HTTP with a health check, shared result cache and daily miss limit.
- Bound queued tool calls over HTTP (stdio still waits) and input lengths in both modes.
- Hosted mode briefly caches not-found and invalid-selection errors so repeated bad queries do not drain the daily limit.
- Add an optional byte limit for client response caching and Docker deployment files.

## 0.2.0 (2027-01-01)

- Add metadata-only estimates, a default 50-POST budget and per-client TTL caching.
- Detect ambiguous labels, validate every response, refine period handling, cap retry delays and distinguish rejected queries.
- Preserve notes, decimals, status and optional codes. Add pandas periods, pivoting, repeated CLI selections and JSON selection.
- Add a read-only MCP stdio server with paginated results and a 5,000-cell budget.

## 0.1.0 (2027-01-01)

- Browse, search and inspect NSO tables in Mongolian or English.
- Download selected periods and categories with throttling, retries and chunking.
- Export labelled rows to CSV or pandas through the Python API, or download CSV from the CLI.

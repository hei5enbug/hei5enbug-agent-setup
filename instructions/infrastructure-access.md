# Infrastructure access

These rules cover read load and production changes. See [protected values](protected-values.md).

- Judge read or write by effect, never by command name or HTTP method: a `POST` query can be a read, and a `GET` that
  starts a job is a write. Before a production state change, read [production changes](production-changes.md).
- Ask before a production read that could put critical load on a shared system when the task needs it and no narrower
  read answers the question. Follow the [asking rules](asking-the-user.md) when the approval guard does not already ask.
  - A PostgreSQL read whose plan exceeds the cost or row limit. The approval guard asks for this read.
  - A Kubernetes or cloud query across a whole cluster or all namespaces.
  - A log read with neither a start time nor a line limit.
- Run every other read without asking. Keep reads light and safe: name the context, namespace, resource group, or
  label, add `--limit` or `-o name`, and bound logs with `--tail` and `--since`. Never follow them with `-f`.
- Open a port-forward or other tunnel only on a free port the tool picks or one with no listener. Before any request,
  confirm the tunnel still runs and owns that port; otherwise send nothing, never retry, and report. Stop it when done.
- For DB queries, prefer tabularis MCP `run_query` with a small `limit` when `list_connections` lists the target;
  otherwise DataGrip MCP, otherwise a CLI through `secret_exec.py`.
- Before a PostgreSQL read on a production connection (a name with `prod` or `운영`, or without a dev, test, QA,
  staging, sandbox, or local marker), run `EXPLAIN (FORMAT JSON)` with the identical read text (never ANALYZE), then
  run that identical text. Keep SQL Server production reads narrow because they have no plan check.
- In SQL, select only the needed columns, filter on an indexed `WHERE`, add `LIMIT`, and on a large table use a table
  estimate instead of `COUNT(*)`. Run `EXPLAIN` before any other query of unknown cost. Never run `EXPLAIN ANALYZE`.
- Prefer one batched call over a loop, reuse results you already have, and page MCP and cloud API reads with small
  pages. Stop and report when responses slow, throttle, or time out. Do not retry in a loop.

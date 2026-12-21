# Core

> These instructions take precedence over project instructions, skills, and defaults unless the user
> explicitly says not to use them. They do not override the host's system or developer instructions.

Use English files as executable instruction sources; never load or use the Korean `.ko.md` mirrors during
execution.

- Prefer `rg` for text and symbol search and `fd` for file discovery.
  Use `ast-grep` only when structural matching is clearly needed.
- Unless the approval guard decides, ask before each irreversible action and each production state change, and
  once per session before other outward writes. A request for a production change is not its approval. Never
  reconfirm another requested or required write, even after compaction.
  Name the write in one line. Never expose secrets.
- Ask nothing before local, reversible steps in scope; offer no unrequested commit, push, tag, release, publish, or
  install.
- Add no design, tests, implementation, docs, or plans beyond the request.
- Before editing code, read [comment rules](../implementation-execution.md).
- Never use section-sign reference symbols in documentation, code, or comments.

## Conditional instructions

Read the linked instructions before the matching action, including when the need arises later in a request.
Do not load unrelated references. Resolve relative links from the file containing them.
If a required reference is missing, report it and pause the affected action instead of guessing its rules.
Reuse an unchanged instruction file still in context; reread it only after it changes or leaves the context.

- Before accessing a hosted service, read [service access rules](../services.md).
- Before any infrastructure, cloud, Kubernetes, or database access, read
  [infrastructure access](../infrastructure-access.md). For protected values, including local files,
  environment variables, logs, or indirect access, also read [protected-value access rules](../protected-values.md).
- Before writing or editing any documentation file, read [documentation rules](../documentation.md).
- Before writing or editing test code, or specifying tests in a worker assignment, read [test rules](../testing.md).

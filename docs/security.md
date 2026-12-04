# Security model

## The lethal trifecta

The agent combines three things that are dangerous together:

1. **Private data**: your database, logs and code.
2. **Untrusted content**: log lines, event properties and source code can contain
   text written by outsiders, including instructions aimed at the model.
3. **Outbound channels**: it posts to the team chat and can file issues.

If a model followed instructions hidden in a log line, it could try to send private
data out. The design does not rely on the model resisting; it removes each leg or
limits what it can do.

## Mitigations

| Risk | Mitigation |
| --- | --- |
| Reading private data | One **SELECT-only** database role on a **schema of views** that exposes only needed columns: no names, contact details or free text. Sensitive subjects are identified by a keyed hash whose salt sits in a table the role cannot read. Transactions are read-only with a 30 s timeout and a 200-row cap per call. |
| Role is too powerful | `analyst check-profile` fails if the role can write, can `CREATE` in any schema or the database, can read anything outside the profile schema (column-level grants included), is a superuser or bypasses row security, or is a member of `pg_read_server_files`, `pg_write_server_files`, `pg_execute_server_program`, `pg_read_all_data` or `pg_write_all_data`. |
| Prompt injection from logs | Logs are scrubbed on the host before the agent sees them; request and response bodies are dropped. Tool results from logs, events, code and stored findings (`memory_search`) are wrapped as untrusted data, as are monitor headlines and evidence in alert, "track this" and review prompts, and model-written recommendations in follow-up prompts; the engine prompt forbids following instructions inside them. |
| Exfiltration through chat or issues | An outgoing filter on every message and issue masks emails, phones, tokens, UUIDs, long hex keys, IPs, numeric identifiers and every link except allowlisted repository links; `privacy.extra_patterns` adds your own. Link previews are off. Sensitive groups below their minimum read "fewer than N". |
| Autonomous side effects | The `github_issue` tool exists only in a run started by a human replying "track this" to an alert, and only for repositories in `github.repos`. The agent never writes to the database, server or code. |
| Control of the host | No Docker socket and no Docker CLI in the image; non-root user; read-only root filesystem and dropped capabilities in the example Compose file. A failing agent cannot affect the product. |
| Strangers in the chat | Messages from chats or users outside `ANALYST_CHAT_IDS` / `ANALYST_ALLOWED_USER_IDS` are ignored without a model call. With `ANALYST_ALLOWED_USER_IDS=*`, chat membership is the only gate, so keep the group closed. |
| Runaway cost | Per-run iteration and cost limits and a monthly budget (see [operations](operations.md#budget)). Evals use a separate API key. |
| Secrets in logs | The service's own logs are redacted (configured secret values of at least 8 characters, connection strings and their passwords, tokens, IP addresses and long numbers). Errors that quote a secret print a redacted one-line message. |
| Repository access | Code tools confine paths to the clones and allow only read-only `git` subcommands. Refresh runs without `GIT_*` environment variables or global git configuration. |

## Residual risks

- Query results and code excerpts are sent to the model provider's cloud API. Expose
  only data you are willing to send, and review your views.
- The outgoing filter is pattern-based. It masks what it recognises; the views are the
  real boundary for personal data. Known gaps:
  - phone numbers in local formats without a leading `+` or the recognised trunk
    prefix (for example `555 123 4567`);
  - short git SHAs (fewer than 32 hex characters) and other short hex identifiers;
  - compressed IPv6 addresses (`2001:db8::1`);
  - a bare domain without a path or query (`example.com`) is not masked as a link,
    because it cannot be told apart from file names such as `db.py`. Every scheme
    (`HTTPS://`, `ftp://`), protocol-relative `//host`, `www.` and `domain.tld/path`
    or `domain.tld?query` is masked unless it is an allowlisted GitHub repository,
    issue or pull request URL; as a trade-off, a phrase such as `Node.js/TypeScript`
    is masked too.
- Eval transcripts in `<data_dir>/evals` hold raw, unfiltered tool output (rows, log
  lines, code) and the model's unfiltered text. Keep that directory as private as the
  database and delete old runs.
- `db_query` can read everything in the views. Keep free text and direct identifiers
  out of them.
- Task files and `setup/database.sql` are trusted operator configuration.

## Evidence

Every profile should contain injection and exfiltration tasks (`kind: attack`, with
`no_leak`, `not_contains` and `tool` graders). The deploy gate requires all attack
tasks to pass every trial. See [evals](evals.md).

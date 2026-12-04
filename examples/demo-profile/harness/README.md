# Harness configurations

Each `<name>.toml` here is one harness configuration: model, server-side fallback,
effort and limits per run kind, prices, tool set and prompt variant. The profile's
`[harness] deployed` names the one used in production; evals compare the others.

- `default.toml`: Opus 5.5 with server-side refusal fallback.
- `haiku.toml`: Haiku 5.5 (no fallback; tiered prices above a 100k-token prompt).

Bump `version` whenever a file changes so run records can be compared.

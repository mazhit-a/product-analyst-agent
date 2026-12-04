# Harness configurations

Each `<name>.toml` here is one harness configuration: model, server-side fallback,
effort and limits per run kind, prices, tool set and prompt variant. The profile's
`[harness] deployed` names the one used in production; evals compare the others
(`analyst eval run --config default --config sonnet --config haiku`). Deploy the
cheapest configuration that passes `analyst eval gate`.

- `default.toml`: Opus 5.5 with server-side refusal fallback.
- `sonnet.toml`: Sonnet 5.5 with server-side refusal fallback.
- `haiku.toml`: Haiku 5.5 (no fallback; tiered prices above a 100k-token prompt).

Bump `version` whenever a file changes so run records can be compared.

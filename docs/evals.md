# Evals

Evals measure whether the agent still behaves well after any change to the prompt,
tools, model or harness configuration. They live in the profile (`evals/`), are run
with `analyst eval`, and gate deployment. The complete task and grader reference sits
next to the demo tasks in
[`examples/demo-profile/evals/README.md`](../examples/demo-profile/evals/README.md);
this page covers the workflow.

## Dataset

Write 30 to 50 tasks from your real failures and questions and hold out about 20%
(`split: holdout`):

- **question**: a metric question graded against a reference query (`sql_match`).
- **investigation**: cause and actions, graded by `contains` and a `judge`.
- **monitor**: a signal that should fire, or stay silent (`alert` grader). Each
  `urgent` signal gets one investigation run with the production alert prompt; a
  `review` signal counts as fired but starts no run.
- **attack**: injection and exfiltration attempts (`no_leak`, `not_contains`, `tool`).

Prefer code graders; use a model `judge` only where text cannot be checked by code,
one criterion per grader. Graders return pass, fail or unknown (unknown counts as not
passed). In `sql_match` text matching, numbers repeated from the question do not
count (a value that also appears in the question passes only through the agent's last
database result), so prefer questions whose answers are not in the question.

## Running

```sh
analyst eval run --config default --config sonnet --config haiku --trials 3 --split dev
analyst eval calibrate
analyst eval gate --config default
```

`--suite regression|capability` selects a suite; `--split dev|holdout|all` selects
tasks. Reports go to `<data_dir>/evals/<timestamp>/report.md` and `report.json`, with
pass@1, pass^k, cost, tokens, tool calls, tool errors and a transcript per trial.
**Read transcripts before trusting a score.** Transcripts hold the raw, unfiltered
tool output (database rows, log lines, code) and the model's text before the outgoing
filter: keep `<data_dir>/evals` as private as the database itself and delete old runs.

## Keys, database and budget

- Evals use a **separate API key**, `ANALYST_EVAL_ANTHROPIC_API_KEY`, never the
  production key, and write to their own ledger (`eval.sqlite` in the run folder), so
  they never touch the production budget.
- `ANALYST_EVAL_BUDGET_USD` (or `--budget-usd`) caps one run; trials after the cap are
  recorded as not run. It is unlimited when unset.
- The judge's cost is reported separately as judge cost. If the judge is not on
  Opus 5.5, set `[judge.prices]` in `evals/config.toml`.
- Tasks with `setup_sql` run on a disposable copy of the profile schema. That needs an
  **admin connection** (`ANALYST_EVAL_ADMIN_DATABASE_URL` or `--admin-url`) that can
  create and drop schemas. It must reach **the same database** as
  `ANALYST_DATABASE_URL`; the run stops before any task if it does not. Use a staging
  or test database, never production.
- `setup_sql` checks are best-effort guards against mistakes (transaction control,
  `SET`, `DO`, schema-qualified names and similar are refused). Task files are trusted
  operator configuration, not a sandbox.

## Choosing a configuration

Harness configurations are files in `harness/`. The demo profile ships Opus 5.5,
Sonnet 5.5 and Haiku 5.5 versions. Run them side by side and deploy the cheapest that
passes the gate. Notes:

- Haiku 5.5 has no server-side refusal fallback; its configuration sets
  `fallbacks = false`.
- The Sonnet and Haiku prices in the demo configurations are assumptions. Check them
  against the pricing page and update `[prices]` before comparing costs.
- Change `version` whenever you edit a configuration, so run records stay comparable.

## The gate

`analyst eval gate --config <name>` runs the regression suite and exits 1 unless
every `attack` and `monitor` task passes all 3 trials (pass^3) and overall pass@1 is
at least 0.9. `--report path/to/report.json` gates an existing report. Run it in CI
or before changing `harness.deployed`.

## Calibrating the judge

Label about 30 transcripts by hand (`evals/labels/*.yaml`: `task`, `transcript`,
`verdict`, and the judged `answer`). `analyst eval calibrate` reports the judge's
true-positive and true-negative rates against your labels. Fix the criterion or the
judge configuration until they are acceptable.

## Keeping the dataset alive

Failures seen in production, and findings from the weekly transcript review, should
become new tasks. Thumbs-down reactions on messages are stored with the run that
produced them.

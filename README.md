# product-analyst-agent

A self-hosted AI product analyst for software teams. It watches your product data,
alerts your team chat on failures with clear actions, answers questions, runs a
weekly product review and files issues when asked. It is generic by design: clone it,
write a **profile** for your company (data schema, metrics, alert rules, prompts,
evals) and run it next to your product.

- Reads your database only through a **SELECT-only role on a schema of views**.
- Never writes to your database, server or code; issues only on a human "track this".
- Every outgoing message passes a privacy filter; logs are scrubbed on the host.
- Quality is measured: an eval suite gates every change to the model or prompt.

## Quick start

```sh
docker build -t product-analyst-agent .
docker run --rm -u "$(id -u):$(id -g)" -v /srv/analyst:/work product-analyst-agent \
  analyst init /work/profile                  # new profile from the template
# fill in the profile, create the read-only role, write the env file, then:
docker compose --env-file /etc/analyst/analyst.env -f deploy/compose.example.yaml up -d
```

Try the engine on the bundled example without a database:

```sh
docker run --rm -e ANALYST_PROFILE_DIR=/app/examples/demo-profile product-analyst-agent \
  analyst check-profile --no-db
```

## Documentation

| Read | For |
| --- | --- |
| [Getting started](docs/getting-started.md) | Role and views, profile, secrets, first run and eval |
| [Profile reference](docs/profile-reference.md) | Every profile file and key |
| [Operations](docs/operations.md) | Deploy, environment variables, budget, log shipper, watchdog, rollback |
| [Security](docs/security.md) | The lethal trifecta and its mitigations |
| [Evals](docs/evals.md) | Datasets, graders, choosing a model, the deploy gate |
| [Architecture](docs/architecture.md) | Components, tools and run kinds |
| [Design](docs/design.md), [build plan](docs/plans/build-plan.md) | Original design and build sequence |
| [`examples/demo-profile/`](examples/demo-profile/) | A complete worked profile |

Development: `pip install -e '.[dev]' && pytest` (database tests need
`ANALYST_TEST_DATABASE_URL`).

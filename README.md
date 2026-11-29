# clio-flight-recorder

The flight recorder. Every step an agent takes is written here, in order: the question, each model call, each tool it
asked for, the guard's verdict, the person's go or no-go, the answer.

Two promises:

1. **You can replay any run**, step by step, long after it happened.
2. **You can tell if the record was edited.** Each step carries a hash of itself and of the step before it. Change,
   remove or reorder one in the database and the run reads back with `"intact": false`.

Part of the Aegis family: [aegis-contracts](https://github.com/debanjan0212/aegis-contracts) (the shape of a step) ·
[aegis-guard](https://github.com/debanjan0212/aegis-guard) (the hashing and the secret removal) ·
[aegis-deploy](https://github.com/debanjan0212/aegis-deploy).

## What it offers

| Call | What it does | Who may |
|---|---|---|
| `POST /v1/events` | Add one step to a run | The agent service only |
| `GET /v1/runs` | A tenant's runs, newest first. `?limit=` up to 200, `?before=<time>` for older ones | `admin` or `read`, own tenant |
| `GET /v1/runs/{id}` | One run, every step, and `intact` | `admin` or `read`, own tenant |
| `GET /healthz`, `GET /readyz` | Alive, and able to reach the database | anyone |

A run starts with a step of kind `asked` and closes with `answer`, `error`, or a `decision` that says no. A closed run
takes no more steps. The recorder numbers and times each step itself; the sender cannot.

## Try it on your laptop

Costs nothing.

### Before you start

- Python 3.11 or newer.
- Docker, for a throwaway PostgreSQL. Or any PostgreSQL 14 or newer that you may empty.

### Do it

```bash
python3 -m venv .venv && . .venv/bin/activate
make install     # exact versions, checked against their checksums
make db          # a throwaway PostgreSQL on 127.0.0.1:5432
make run         # clio on http://localhost:8081, answering this machine only
```

In another terminal, record a run:

```bash
step() { curl -s localhost:8081/v1/events -H 'content-type: application/json' -d "$1"; echo; }
step '{"run_id":"r-1","tenant":"default","actor":"me","kind":"asked","text":"Why is checkout slow?"}'
step '{"run_id":"r-1","tenant":"default","actor":"ask","kind":"tool_call","text":"list pods in shop"}'
step '{"run_id":"r-1","tenant":"default","actor":"ask","kind":"answer","text":"One pod keeps restarting."}'
```

### After

```bash
curl -s localhost:8081/v1/runs          # one run, status "done"
curl -s localhost:8081/v1/runs/r-1      # three steps and "intact": true
```

Now edit a row behind clio's back and read the run again. It says `"intact": false`:

```bash
docker exec clio-test-db psql -U postgres -c "UPDATE events SET text = 'did nothing' WHERE seq = 2"
curl -s localhost:8081/v1/runs/r-1
```

Stop the database with `make db-stop`. Everything in it is gone, which is the point of a throwaway.

## Run it for real (on a cluster)

### Before you start

- A PostgreSQL database and a user that owns it. Clio creates its two tables on first start.
- An identity provider that speaks OpenID Connect (Keycloak from aegis-deploy), with tokens that carry the audience
  `aegis-api` and a client for the agent service.

### Do it

Start it with `python -m clio_recorder` and these settings:

| Setting | Meaning | Default |
|---|---|---|
| `CLIO_DATABASE_URL` | The database address. Leave empty to use the standard `PGHOST`, `PGUSER`, `PGPASSWORD`, `PGDATABASE` | empty |
| `AEGIS_ISSUER` | The identity provider's issuer address. Setting it switches sign-in on and makes clio listen on all addresses | empty: this machine only |
| `AEGIS_AUDIENCE` | The audience a token must carry | `aegis-api` |
| `AEGIS_SERVICES` | Client ids allowed to write, comma separated | `aegis-agents` |
| `AEGIS_JWKS_URL` | Where to fetch the sign-in keys from inside, when a pod cannot reach the address the tokens carry. Must be `https` | fetched from the issuer |
| `CLIO_PORT` | Port to listen on | `8081` |
| `SSL_CERT_FILE` | A certificate authority to trust, when the identity provider uses a private one | system store |

The database password belongs in a secret store and reaches clio through the environment. It is never logged.

### After

- `GET /readyz` answers 200. If it answers 500, clio cannot reach the database.
- A `POST /v1/events` with a person's token is refused with `services_only`.
- A person sees only their own tenant's runs. Another tenant's run and a run that does not exist give the same 404.

## The container image

The image is `ghcr.io/debanjan0212/clio-flight-recorder:<version>`, for amd64 and arm64. It is built on a base with no shell and no
package manager, runs as user 65532, and needs no writable files, so run it with a read-only filesystem. A version is
published once, when it reaches `main`, and never replaced. To publish a new one, raise `version` in `pyproject.toml`.

```bash
make image      # builds clio-flight-recorder:local on your machine (needs Docker)
```

Inside a container it listens on this machine only until `AEGIS_ISSUER` is set, which means nothing outside the
container can reach it. That is on purpose: without sign-in it must not be reachable.

## If something goes wrong

| What you see | Why | What to do |
|---|---|---|
| Clio stops at start with `connection refused` or `PoolTimeout` | It cannot reach PostgreSQL | Check the address and that the database is up. On a laptop: `make db` |
| `does_not_fit: no such run. The first step of a run must be 'asked'` | A step arrived for a run that was never started | Send the `asked` step first |
| `does_not_fit: this run is done` | The run is closed | Start a new run with a new id |
| `does_not_fit: this run belongs to another tenant` | The step names a different tenant from the run's | A bug in the sender. One run, one tenant |
| `"intact": false` | A step was edited, removed or reordered in the database after it was written | Treat the run as evidence of tampering. Find out who has write access to the database |
| `services_only` | A person, not the agent service, tried to write | Only the client ids in `AEGIS_SERVICES` may write |
| `not_signed_in` | The token is missing, expired or for another audience | Clio's own log has the reason on a `refused a caller` line |
| Tests fail with `connection refused` | No PostgreSQL where the tests look | `make db`, or point `CLIO_TEST_DATABASE` at one |

## Work on clio

```bash
make db        # once
make check     # lint and 33 tests against the real database, in a schema of their own
```

## Not here yet

- **Removing old runs.** The record only grows. A retention rule comes when there is real data to keep or drop.
- **Proof against someone who controls the whole database.** They could rewrite a run *and* its hashes. Catching that needs
  the last hash kept somewhere else as well, which is not built.
- **Database migrations.** There is one version of the tables, created on first start.
- Live updates. Read a run again to see new steps.

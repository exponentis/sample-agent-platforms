# agent-server

What every agent's container runs: a server for a framework's own (native) agent, invoked by that framework's
runner, on its platform. An agent is a container serving its loop over HTTP. Everything it needs comes from the
platform, wired by [the contract](../CONTRACT.md). It was copied from the sketch (its `src/`), then changed to the
contract's latest form: an agent's part of the bucket is `<bucket>/<agent id>/`, its sessions under `sessions/`.

| | |
|---|---|
| `common/` | the server (`server.py`, Starlette: a token checked on every call, its subject the user), invocations (an event in, a result out), the invoke DSL (`invoke_dsl.py`: the one way any native agent is run), the token check, the run types, and `platforms.py` (the platform's settings, the agent's folder, their contract); `main.py`, the entry: `python -m main` |
| `adapters/<framework>/` | a framework's runner (`strands_invoker.py`, `openhands_invoker.py`, and OpenHands' S3 file store) and its pinned requirements |
| `container/` | the image: `Dockerfile` (a framework's requirements, then the server, its adapter and one agent's folder), `build.sh` |
| `spec/` | the server's contract: `openapi.json`, `event.schema.json` |
| `tests/` | the tests, scripted models and no network unless asked; `run.sh` runs them in Docker |
| `pyproject.toml` | pytest's and ruff's settings, nothing installed |

Frameworks: Strands (Python 3.11) and OpenHands (3.12). An agent says which in its `agent.env`, `BUILD__FRAMEWORK`
and `BUILD__PYTHON` ([agents/](../agents/README.md)).

## The image

```bash
agent-server/container/build.sh strands-shop                             # strands-shop:local
agent-server/container/build.sh openhands-shop --platform linux/arm64 --tag <image>
```

Two stages. `base`: the framework's requirements on the agent's Python. `agent`: the server (`/app/common`), the
framework's adapter (`/app/adapter`) and the agent's folder (`/app/agents/<id>`), owned by root and read-only to the
user it runs as (`agent`, uid 10001, its home `/home/agent`, where a framework keeps its own files). `AGENT__FOLDER`
names the agent; the platform's settings come in as the container's environment, and the server listens on
`AGENTS__PORT`. Only the server, the adapters and the agents' folders are sent to Docker (`../.dockerignore`).

## Tests

In Docker, on a framework's base image (its sample agent's framework and Python). An image has one framework, so
the other framework's tests are skipped:

```bash
agent-server/tests/run.sh                          # Strands' tests and the common ones, scripted, no network
AGENT=openhands-shop agent-server/tests/run.sh     # OpenHands' and the common ones
agent-server/tests/run.sh -m live                  # on a real model (AGENT_MODEL), its key in agent-server/.env
agent-server/tests/run.sh ruff check .
```

Verified (2026-12-04): Strands, 238 passed, 4 expected failures (xfail); OpenHands, 219 passed; ruff clean. The live
tests weren't run here; each agent's deployed check calls it on Haiku instead. The S3 tests (`-m s3`) need an S3 of
the tests' own, which the sketch's compose had: no runner here yet.

## Not here (left in the sketch)

Its client and sign-in scripts (`scripts/chat.py`, `sign_in.py`), the Strands client's test, and its compose files:
here an agent is deployed by [deploy-agents](../deploy-agents/README.md).

# Agent platform POC: Substrate + Temporal

A minimal platform that runs agents as [Agent Substrate](https://github.com/agent-substrate/substrate)
actors and orchestrates them with [Temporal](https://temporal.io). It runs locally on a kind
cluster; the same pieces move to GKE later.

- **Substrate** runs the agent: a sandboxed process it can freeze to storage and restore, memory included.
- **Temporal** decides what happens and when, and survives crashes and long waits.

One Temporal workflow drives one Substrate actor, and they share a name.

## Layout

| Path | What it is |
|---|---|
| `agents/stub` | Placeholder agent (Python) that runs inside the actor, with its Dockerfile and actor template. Keeps state in memory; no LLM. |
| `orchestrator/app/workflow.py` | The `AgentSession` Temporal workflow (Python): when to wake, suspend and delete the agent. |
| `orchestrator/app/activities.py` | The steps the workflow runs: calls to Substrate and to the agent. |
| `orchestrator/app/substrate.py` | Connections to Substrate's control plane (gRPC, token) and router (HTTPS, mTLS). |
| `orchestrator/proto` | Substrate's API definition, copied from v1.0.1; Python stubs are generated at image build. |
| `deploy/` | Kubernetes manifests and the access policy. |
| `scripts/deploy.sh` | Builds images and deploys everything except Substrate itself. |

## Prerequisites

Docker (16 GB memory or more), `kubectl`, `make`, and Go 1.27+. The platform code is all Python and
runs in containers; Go is needed only to build Substrate's installer and its `kubectl ate` plugin.

## Run it

```bash
make up          # cluster + Substrate + platform; about 15 minutes the first time
make ui          # port-forward every UI
```

```bash
make session NAME=demo-1 IDLE=30     # start a session; creates the actor
make turn    NAME=demo-1 MSG="hi"    # wakes the actor, runs a turn
make status  NAME=demo-1             # turns, resumes, suspends, instance ID
make actors                          # RUNNING now; SUSPENDED after IDLE seconds
make end     NAME=demo-1             # ends the workflow and deletes the actor
```

`make help` lists every target.

## Where to look

| What | UI | Address (with `make ui`) |
|---|---|---|
| Workflows, history, Temporal workers | Temporal Web UI | http://localhost:8233 |
| Cluster, pods, pod logs, WorkerPools | Headlamp | http://localhost:4466 (`make headlamp-token`) |
| Traces of resume and suspend | Jaeger | http://localhost:16686 |
| Substrate metrics | Prometheus | http://localhost:9090 |
| Recent requests to actors | Router status page | http://localhost:4040/statusz |
| Actors and Substrate workers | CLI only | `make actors`, `make workers` |

Actors live in Substrate's own database, not in Kubernetes, so no Kubernetes UI shows them.

## Deploying an agent

An agent is a directory under `agents/` holding the code, a `Dockerfile` and an `actor-template.yaml`.
`make deploy` builds the image, pushes it to the cluster registry, registers a template named after
the image digest, and waits for Substrate to boot and snapshot it. Nothing runs until a session
creates an actor from that template.

The platform expects an agent to serve this over HTTP on port 80:

| Endpoint | Purpose |
|---|---|
| `GET /readyz` | Returns 200 once the agent can take requests. |
| `POST /turn` | Body `{"id", "input", "work_seconds"}`. Starts a turn; must be idempotent on `id`. |
| `GET /turn/<id>` | The turn's `status` (`running` or `done`), `output`, `instance_id` and `turn_count`. |

To watch a deploy: edit `agents/stub/agent.py`, run `make deploy`, then
`kubectl ate get actor-templates -a platform`. Sessions already running keep their old version.

## How a session works

1. The workflow starts and creates an actor named after the workflow ID.
2. A `turn` signal arrives. The workflow resumes the actor, then posts the turn and polls until it finishes.
3. After `IdleSuspendSeconds` with no new turn, the workflow suspends the actor, which frees its sandbox host.
4. The workflow then waits, with nothing running, until the next signal.
5. An `end` signal (or cancellation) deletes the actor.

## Things learned the hard way

- **Substrate does not suspend idle actors itself** (as of v1.0.1). The workflow's idle timer is what frees capacity.
- **Every actor is cloned from a "golden" snapshot of an already-booted process.** Anything randomised
  at process start is identical in every actor. Create per-actor identity on first use, as `agents/stub/agent.py` does.
- **Suspend synchronously** before a long wait. The default mode returns before the snapshot reaches
  storage, so losing the node loses the state.
- **Turns must be idempotent.** The agent treats the turn ID as an idempotency key, so a retried
  activity re-attaches to the running turn instead of repeating the work.
- **Actor templates are immutable.** `deploy.sh` names each template after the agent image digest.
- **The router allowlist is set at install time.** The Temporal worker's identity is passed to
  `ate-setup` in `make substrate`; adding another client means re-running that step.

## Not done yet

- A real agent. Calling an LLM needs a per-actor egress policy and an API key.
- Handling eviction: when a sandbox host is drained, something must suspend its actors within 30 minutes.
- `continue-as-new` for sessions with very long histories.
- GKE: swap the Temporal dev server for the Helm chart with Postgres, and rustfs for a GCS bucket.

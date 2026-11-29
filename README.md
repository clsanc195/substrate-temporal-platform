# Agent platform POC

A platform that runs agents for solution teams. A team brings an agent and a business workflow.
The platform wakes the agent when there is work, freezes it when there is none, and brings it back
with its memory intact. No team writes any of that.

It runs locally on a kind cluster. The agent runtime is
[Agent Substrate](https://github.com/agent-substrate/substrate).

## Who owns what

| | Owned by the platform | Owned by a solution team |
|---|---|---|
| Code | `lifecycle-manager/`, `sdk/` | `examples/refunds/` stands in for a team |
| Runs | The agent lifecycle manager, its private Temporal, Substrate, Kubernetes | Their workflow engine and their worker |
| Knows about Substrate | Yes, only `lifecycle-manager/` | No |

A team's workflow can run on any engine. The engine is outside the platform; the only requirement
is that it can call the agent lifecycle manager.

## How it fits together

```
 Solution team                          Platform
 ┌──────────────────────┐   ask     ┌───────────────────────────────────────────┐
 │ Business workflow     │ ───────▶ │ Agent lifecycle manager                   │
 │ (any engine) + SDK    │ release  │   decides when agents wake and freeze     │
 └──────────────────────┘          │   keeps one durable record per agent      │
 ┌──────────────────────┐  deploy   │                                           │
 │ Agent (a container)   │ ───────▶ │        lifecycle commands │ work          │
 └──────────────────────┘          │                           ▼               │
                                    │ Agent Substrate: sandboxes, freeze, wake  │
                                    └───────────────────────────────────────────┘
```

- **The agent lifecycle manager** (`lifecycle-manager/`) is the one thing any workflow engine calls. It creates, wakes,
  freezes and removes agents from what it knows about the work it has handed out. It is the only
  component with credentials for Substrate.
- **Temporal** is used privately inside the agent lifecycle manager, to keep its bookkeeping and its idle
  countdowns durable. Teams never connect to it.
- **Two libraries** (`sdk/`) make the platform easy to use. Neither is required.

## What a team writes

An agent, using the agent-side library (`sdk/platform_agent`):

```python
from platform_agent import Agent

agent = Agent()

@agent.on_message
def handle(message, ctx):
    ctx.memory["case"] = message          # stays in RAM, survives freezes
    return {"recommendation": "refund in full"}

agent.serve()
```

A business workflow, using the workflow-side SDK (`sdk/platform_sdk`). This one is Temporal:

```python
from platform_sdk.temporal import agent

investigator = agent("refund-investigator")
finding = await investigator.ask({"task": "review", ...})

await workflow.wait_condition(lambda: self._decision is not None)   # hours or days

await investigator.ask({"task": "write_message", ...})    # the agent remembers the case
```

What happens inside the function is the team's business. The example agent is a small LangGraph loop on
an OpenAI model; the library does not care.

There is no create, wake, freeze or delete in either. While the workflow waits for a decision the
platform freezes the agent; on the next `ask` it wakes it. When the workflow ends, for any reason,
its agents are released.

Any other engine can use `platform_sdk.client`, or call the lifecycle manager's HTTP API directly:

| Call | Purpose |
|---|---|
| `POST /v1/agents` | Get (or create) the agent a process calls by some name |
| `POST /v1/agents/{id}/asks` | Give it work. `id` in the body makes a repeat harmless |
| `GET /v1/agents/{id}/asks/{ask}?wait=20` | Wait for the outcome |
| `DELETE /v1/owners/{owner}/agents/{name}` | Release it |
| `GET /v1/agents` | List agents and whether each is running or frozen |
| `POST /v1/teams/{team}/agents/{kind}/versions` | Deploy a version of an agent |

Interactive documentation is at `/docs` on the lifecycle manager (`make ui`, then http://localhost:8080/docs).

## Layout

| Path | What it is |
|---|---|
| `lifecycle-manager/app/api.py` | The agent lifecycle manager's HTTP API. |
| `lifecycle-manager/app/lifecycle.py` | One durable record per agent: wake on work, idle countdown, freeze, remove. |
| `lifecycle-manager/app/activities.py`, `substrate.py` | The calls to Substrate and to the agent. |
| `lifecycle-manager/app/definitions.py` | Deploying an agent version, its outbound rules, and the freeze test. |
| `sdk/platform_agent` | Agent-side library, standard library only. Includes a wrapper for command-line tools. |
| `sdk/platform_sdk` | Workflow-side SDK: an engine-neutral client and a Temporal connector. |
| `examples/refunds/agent` | A team's agent: LangGraph on an OpenAI model. |
| `examples/refunds/workflow` | A team's business workflow and worker. |
| `examples/refunds/deploy` | What that team runs: their Temporal and their worker. |
| `deploy/`, `scripts/` | Platform manifests and deploy commands. |
| `docs/architecture` | The architecture and lifecycle page. `index.html` opens in a browser; `build.py` regenerates it from the source files. |

## Prerequisites

Docker (16 GB memory or more), `kubectl`, `make`, and Go 1.27+. The platform code is all Python and
runs in containers; Go is needed only to build Substrate's installer and its `kubectl ate` plugin.
The example agent calls an OpenAI model, so it needs an OpenAI API key.

## Run it

```bash
make up          # cluster + Substrate + platform + example team; about 15 minutes the first time
make openai-key  # store the team's OpenAI key; reads OPENAI_API_KEY from your environment or a .env file
make ui          # port-forward every UI
```

Then, as the refunds team:

```bash
make refund ID=refund-1001               # order A-1002, $480: the agent investigates and recommends
make refund-status ID=refund-1001        # its recommendation and reasons; "waiting for sign-off"
make agents                              # running now; frozen about 30 seconds later
make approve ID=refund-1001 BY=dana      # the workflow pays; the agent wakes and writes to the customer from memory
make agents                              # empty: the workflow ended, so its agent was removed
```

The agent only advises. The workflow sends a request to a manager when it is over $200 or the agent
did not recommend approving it, and it pays the refund itself. Two more cases:

```bash
make refund ID=refund-1002 ORDER=A-1001 AMOUNT=89  REASON="arrived damaged"   # small and clear: no manager
make refund ID=refund-1003 ORDER=A-1003 AMOUNT=150 REASON="changed my mind"   # late, and a repeat claimer
```

`make reject` takes the other branch. `make help` lists every target. The orders and customers are
made up and ship inside the agent's image (`examples/refunds/agent/data.py`).

## Deploying an agent

```bash
scripts/deploy-agent.sh examples/refunds/agent
```

The folder needs a `Dockerfile` and an `agent.conf` naming the agent and its team. The command
builds the image and hands it to the platform, which then runs the **freeze test**:

- starts two copies and checks they answer,
- checks the two copies have different identities,
- freezes one, wakes it, and checks it answers with its memory intact.

A version that fails is removed and never reaches callers. A version that passes becomes the one
new agents are created from; agents already running keep the version they started on.

### Calling outside services

An agent can reach nothing outside the cluster unless its `agent.conf` says so:

```
OUTBOUND_HOST=api.openai.com      # the one outside address this agent may call
OUTBOUND_SECRET=openai/api-key    # secret name / key, in the team's namespace (team-<team>)
```

Calls to that address leave through Substrate's egress gateway, which replaces the `Authorization`
header with the secret's value. The agent sends a placeholder and never holds the key, so the key
cannot leak from the agent or end up in a snapshot. Every other address stays blocked.

### What the platform expects of an agent

Any container that serves this on port 80 can be deployed. The agent-side library provides all of it.

| Endpoint | Purpose |
|---|---|
| `GET /health` | 200 once the agent can take requests. Must not create per-agent state. |
| `GET /v1/info` | `contract`, `instance_id`, `asks_handled`. Used by the freeze test. |
| `POST /v1/asks` | Body `{"id", "input"}`. Starts the work; must be idempotent on `id`. |
| `GET /v1/asks/<id>` | `status` (`running`, `done` or `failed`), `output`, `error`, `progress`. |

A tool with no API can be wrapped: `python -m platform_agent.wrap -- <command>` runs the command once
per message, with the message on standard input and the answer on standard output.

## Where to look

| What | UI | Address (with `make ui`) |
|---|---|---|
| A team's business workflows | Their Temporal | http://localhost:8234 |
| The platform's API | Agent lifecycle manager | http://localhost:8080/docs |
| Agent lifecycles: wakes, freezes, idle countdowns | The platform's private Temporal | http://localhost:8233 |
| Cluster, pods, pod logs | Headlamp | http://localhost:4466 (`make headlamp-token`) |
| Inside one wake or freeze | Jaeger | http://localhost:16686 |
| Runtime metrics | Prometheus | http://localhost:9090 |
| Requests reaching agents | Router status page | http://localhost:4040/statusz |
| Agents and their state | CLI | `make agents` |

A solution team needs the first row. The rest are for whoever operates the platform.

## Things learned the hard way

- **Substrate does not freeze idle agents itself** (as of v1.0.1). The agent lifecycle manager's idle
  countdown is what frees capacity.
- **Every agent is cloned from one snapshot of an already-started process.** Anything created at
  startup is identical in every agent. The agent library creates identity on first use, and the
  freeze test rejects an agent that gets this wrong.
- **Freeze synchronously** before a long wait. Substrate's default returns before the snapshot
  reaches storage, so losing the node would lose the state.
- **Work must be idempotent.** Every ask carries an ID, so a retry at any layer re-attaches to the
  work in progress instead of repeating it.
- **Agent versions are immutable.** Each is named after its image digest. Moving a running agent to
  a new version restarts it without its memory.
- **The gateway re-encrypts outbound HTTPS** when it adds a key, so an agent has to trust the gateway's
  certificate authority. The platform mounts it into every agent and points `SSL_CERT_FILE` at it.
- **The router allowlist is set when Substrate is installed.** `make substrate` passes the agent
  manager's identity; `scripts/deploy-platform.sh` adds it to an existing install.

## Not done yet

- More than one outside address or secret per agent, and headers other than `Authorization`.
- Authentication on the agent lifecycle manager. Anything that can reach it can use it.
- A dedicated human-approval step with reminders and deadlines. Today a workflow waits for its own signal.
- Connectors for engines other than Temporal. They can already use the HTTP API.
- Per-task time limits, and a view of the audit trail the router and egress gateway record.
- Handling eviction: when a sandbox host is drained, its agents must be frozen within 30 minutes.
- GKE: Helm-installed Temporal with Postgres, and a GCS bucket for snapshots.

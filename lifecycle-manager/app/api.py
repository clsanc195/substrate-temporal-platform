"""The agent lifecycle manager's API: the one thing any workflow engine needs to call.

    POST   /v1/agents                              get (or create) an agent for a process
    POST   /v1/agents/{id}/asks                    give it work
    GET    /v1/agents/{id}/asks/{ask}?wait=20      wait for the outcome
    DELETE /v1/owners/{owner}/agents/{name}        release it
    GET    /v1/agents                              list agents and their state
    POST   /v1/teams/{team}/agents/{kind}/versions deploy a version of an agent

Callers never ask for an agent to be woken or frozen. The manager does that
itself, from what it knows about the work it has handed out.

There is no authentication yet: anything that can reach it can use it.
"""

import asyncio
import dataclasses
import hashlib
import re
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field
from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDConflictPolicy
from temporalio.service import RPCError, RPCStatusCode

from . import definitions, substrate
from .models import TASK_QUEUE, WORKFLOW, AgentStatus, AskSignal, LifecycleInput

_NAME = r"^[a-z0-9]([-a-z0-9]{0,40}[a-z0-9])?$"


class EnsureAgent(BaseModel):
    team: str = Field(pattern=_NAME)
    kind: str = Field(pattern=_NAME, description="Which agent definition to use, e.g. refund-investigator")
    owner: str = Field(min_length=1, max_length=200, description="The caller's process this agent belongs to")
    name: str = Field(default="", max_length=100, description="The caller's label for it; defaults to the kind")
    idle_seconds: int = Field(default=30, ge=1, le=86400)
    ttl_seconds: int = Field(default=7 * 24 * 3600, ge=0)


class Ask(BaseModel):
    id: str = Field(min_length=1, max_length=200, description="Unique per piece of work; repeats are ignored")
    input: Any = None


class Outbound(BaseModel):
    host: str = Field(pattern=r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$",
                      description="An outside address the agent may call over HTTPS")
    secret: str = Field(default="", pattern=r"^([a-z0-9-]+/[A-Za-z0-9._-]+)?$",
                        description="'name/key' of a secret in the team's namespace, sent as the Authorization header")


class DeployVersion(BaseModel):
    image: str
    cpu_millicores: int = Field(default=500, ge=50, le=8000)
    memory_mb: int = Field(default=256, ge=64, le=16384)
    command: list[str] | None = None
    outbound: list[Outbound] = Field(default_factory=list, max_length=8)


def agent_id(owner: str, name: str) -> str:
    """A stable, DNS-safe ID for the agent a process calls `name`."""
    slug = re.sub(r"[^a-z0-9]+", "-", f"{owner}-{name}".lower()).strip("-")
    if len(slug) > 63 or slug != f"{owner}-{name}":
        slug = f"{slug[:52].strip('-')}-{hashlib.sha256(f'{owner}/{name}'.encode()).hexdigest()[:10]}"
    return slug


def build(temporal: Client, cfg: substrate.Config) -> FastAPI:
    app = FastAPI(title="Agent lifecycle manager", version="0.1.0", description=__doc__)

    async def status_of(handle: WorkflowHandle) -> AgentStatus:
        try:
            return await handle.query("status", result_type=AgentStatus)
        except RPCError as err:
            if err.status == RPCStatusCode.NOT_FOUND:
                raise HTTPException(404, "no such agent") from err
            raise

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True}

    @app.post("/v1/agents")
    async def ensure(req: EnsureAgent) -> dict:
        """Returns the agent this process calls `name`, creating it if needed. Safe to repeat."""
        name = req.name or req.kind
        version = await definitions.current_version(cfg, req.team, req.kind)
        if version is None:
            raise HTTPException(404, f"team {req.team!r} has no deployed version of agent {req.kind!r}")
        aid = agent_id(req.owner, name)
        await temporal.start_workflow(
            WORKFLOW,
            LifecycleInput(team=req.team, kind=req.kind, template=version, owner=req.owner, name=name,
                           idle_seconds=req.idle_seconds, ttl_seconds=req.ttl_seconds),
            id=aid,
            task_queue=TASK_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
        return {"agent_id": aid, "team": req.team, "kind": req.kind, "version": version}

    @app.get("/v1/agents")
    async def list_agents(team: str | None = None) -> list[dict]:
        out = []
        async for wf in temporal.list_workflows(f'WorkflowType="{WORKFLOW}" AND ExecutionStatus="Running"'):
            status = await status_of(temporal.get_workflow_handle(wf.id, run_id=wf.run_id))
            if team is None or status.team == team:
                summary = dataclasses.asdict(status)
                summary["asks"] = len(status.asks)
                del summary["order"]
                out.append(summary)
        return sorted(out, key=lambda a: a["agent_id"])

    @app.get("/v1/agents/{aid}")
    async def get_agent(aid: str) -> dict:
        return dataclasses.asdict(await status_of(temporal.get_workflow_handle(aid)))

    @app.post("/v1/agents/{aid}/asks", status_code=202)
    async def ask(aid: str, req: Ask) -> dict:
        """Hands the agent a piece of work. The manager wakes the agent if it is frozen."""
        try:
            await temporal.get_workflow_handle(aid).signal("ask", AskSignal(id=req.id, input=req.input))
        except RPCError as err:
            if err.status == RPCStatusCode.NOT_FOUND:
                raise HTTPException(409, "this agent no longer exists; ask for it again first") from err
            raise
        return {"id": req.id, "status": "accepted"}

    @app.get("/v1/agents/{aid}/asks/{ask_id}")
    async def get_ask(aid: str, ask_id: str, wait: float = Query(default=0, ge=0, le=55)) -> dict:
        """The outcome of one ask. With `wait`, holds the request open until it finishes or the time is up."""
        handle = temporal.get_workflow_handle(aid)
        deadline = asyncio.get_running_loop().time() + wait
        while True:
            record = (await status_of(handle)).asks.get(ask_id)
            if record is None:
                raise HTTPException(404, "no such ask")
            if record.status in ("done", "failed") or asyncio.get_running_loop().time() >= deadline:
                return dataclasses.asdict(record)
            await asyncio.sleep(0.5)

    @app.delete("/v1/owners/{owner}/agents/{name}", status_code=202)
    async def release(owner: str, name: str) -> dict:
        """Says the process is done with this agent. It is removed once any queued work has finished."""
        aid = agent_id(owner, name)
        try:
            await temporal.get_workflow_handle(aid).signal("release")
        except RPCError as err:
            if err.status != RPCStatusCode.NOT_FOUND:
                raise
        return {"agent_id": aid, "status": "released"}

    @app.post("/v1/teams/{team}/agents/{kind}/versions")
    async def deploy_version(team: str, kind: str, req: DeployVersion) -> dict:
        """Deploys an agent image as a new version and runs the freeze test on it."""
        if not re.match(_NAME, team) or not re.match(_NAME, kind):
            raise HTTPException(422, "team and kind must be lowercase letters, digits and hyphens")
        try:
            result = await definitions.deploy(cfg, team, kind, req.image, req.cpu_millicores, req.memory_mb,
                                              req.command, [o.model_dump() for o in req.outbound])
        except definitions.DeployError as err:
            raise HTTPException(422, str(err)) from err
        return dataclasses.asdict(result)

    return app

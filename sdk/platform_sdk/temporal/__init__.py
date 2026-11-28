"""The agent construct for Temporal workflows.

    from platform_sdk.temporal import agent

    investigator = agent("refund-investigator")
    finding = await investigator.ask({"task": "review", ...})

That is all a workflow needs. It never creates, wakes, freezes or deletes
anything: the platform does that from what it knows about the work in flight.
When the workflow ends, for any reason, the agents it used are released.

This module is safe to import inside a workflow: it only schedules activities
by name. The activities themselves are in `platform_sdk.temporal.worker`.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.worker import ExecuteWorkflowInput, Interceptor, WorkflowInboundInterceptor, WorkflowInterceptorClassInput

ASK_ACTIVITY = "platform.ask"
RELEASE_ACTIVITY = "platform.release"
_REGISTRY = "_platform_agents"


@dataclass
class AskInput:
    kind: str
    owner: str
    name: str
    ask_id: str
    input: Any = None
    idle_seconds: int = 30


@dataclass
class ReleaseInput:
    owner: str
    name: str


class AgentHandle:
    """One agent, as seen from a workflow."""

    def __init__(self, kind: str, name: str, idle_seconds: int) -> None:
        self.kind, self.name, self.idle_seconds = kind, name, idle_seconds
        self._asks = 0
        self._used = False

    async def ask(self, input: Any, *, timeout: timedelta = timedelta(hours=1)) -> Any:
        """Gives the agent a piece of work and returns its answer.

        Raises ActivityError if the agent's own code fails on it.
        """
        self._asks += 1
        self._used = True
        owner = workflow.info().workflow_id
        return await workflow.execute_activity(
            ASK_ACTIVITY,
            AskInput(kind=self.kind, owner=owner, name=self.name, ask_id=f"{owner}-{self.name}-{self._asks}",
                     input=input, idle_seconds=self.idle_seconds),
            start_to_close_timeout=timeout,
            heartbeat_timeout=timedelta(seconds=60),
            retry_policy=RetryPolicy(initial_interval=timedelta(seconds=1), maximum_interval=timedelta(seconds=20),
                                     maximum_attempts=6),
        )

    async def release(self) -> None:
        """Tells the platform this workflow is done with the agent. Optional:
        it happens automatically when the workflow ends."""
        if not self._used:
            return
        self._used = False
        await workflow.execute_activity(
            RELEASE_ACTIVITY,
            ReleaseInput(owner=workflow.info().workflow_id, name=self.name),
            start_to_close_timeout=timedelta(minutes=1),
            retry_policy=RetryPolicy(initial_interval=timedelta(seconds=1), maximum_interval=timedelta(seconds=20)),
        )


def agent(kind: str, *, name: str | None = None, idle_seconds: int = 30) -> AgentHandle:
    """Returns the agent of this kind that belongs to the current workflow.

    `name` distinguishes several agents of the same kind in one workflow.
    `idle_seconds` is how long the platform keeps it awake between asks.
    Nothing is created until the first `ask`.
    """
    handle = AgentHandle(kind, name or kind, idle_seconds)
    instance = workflow.instance()
    registry = getattr(instance, _REGISTRY, None)
    if registry is None:
        registry = []
        setattr(instance, _REGISTRY, registry)
    registry.append(handle)
    return handle


class _ReleaseOnExit(WorkflowInboundInterceptor):
    async def execute_workflow(self, input: ExecuteWorkflowInput) -> Any:
        try:
            return await super().execute_workflow(input)
        finally:
            # Whatever ended the workflow (success, failure, cancellation),
            # hand back every agent it used. Shielded so it runs after a cancel.
            for handle in getattr(workflow.instance(), _REGISTRY, []):
                try:
                    await asyncio.shield(handle.release())
                except Exception as err:  # never mask the workflow's own outcome
                    workflow.logger.warning("could not release agent %s: %s", handle.name, err)


class ReleaseAgents(Interceptor):
    """Add to a worker's interceptors so workflows release their agents when they end."""

    def workflow_interceptor_class(self, input: WorkflowInterceptorClassInput) -> type[WorkflowInboundInterceptor]:
        return _ReleaseOnExit

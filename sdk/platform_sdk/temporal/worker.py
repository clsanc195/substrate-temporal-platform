"""What a team's Temporal worker registers to make `agent(...)` work.

    from platform_sdk.temporal.worker import platform_worker_options

    Worker(client, task_queue="refunds", workflows=[RefundRequest],
           **platform_worker_options(team="refunds"))

These activities are the Temporal connector: they translate a workflow's `ask`
into a call to the agent lifecycle manager. They hold no credentials for the agent
runtime and never talk to it.
"""

from __future__ import annotations

from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from ..client import AgentFailed, LifecycleManager, NoSuchAgent
from . import ASK_ACTIVITY, RELEASE_ACTIVITY, AskInput, ReleaseAgents, ReleaseInput


class PlatformActivities:
    def __init__(self, team: str, manager_url: str | None = None) -> None:
        self._manager = LifecycleManager(team, manager_url)

    @activity.defn(name=ASK_ACTIVITY)
    async def ask(self, req: AskInput) -> Any:
        try:
            return await self._manager.ask(
                kind=req.kind, owner=req.owner, name=req.name, ask_id=req.ask_id, input=req.input,
                idle_seconds=req.idle_seconds, on_wait=lambda: activity.heartbeat("waiting for the agent"))
        except AgentFailed as err:
            # The agent's own code failed. Running it again would only repeat that.
            raise ApplicationError(str(err), type="AgentFailed", non_retryable=True) from err
        except NoSuchAgent as err:
            raise ApplicationError(str(err), type="NoSuchAgent", non_retryable=True) from err

    @activity.defn(name=RELEASE_ACTIVITY)
    async def release(self, req: ReleaseInput) -> None:
        await self._manager.release(owner=req.owner, name=req.name)


def platform_worker_options(team: str, manager_url: str | None = None) -> dict:
    """Keyword arguments for temporalio.worker.Worker: the connector's
    activities and the hook that releases agents when a workflow ends."""
    acts = PlatformActivities(team, manager_url)
    return {"activities": [acts.ask, acts.release], "interceptors": [ReleaseAgents()]}

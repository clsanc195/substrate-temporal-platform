"""The lifecycle of one agent, as a durable workflow.

This is the platform's own bookkeeping, not a team's business process. One of
these runs for every agent a caller has asked for. It wakes the agent when
work arrives, freezes it after an idle countdown, and removes it when it is
released or abandoned. Callers never see it; they talk to the manager's API.

Temporal is used here as an implementation detail: it gives the countdown and
the bookkeeping durability across restarts of the manager.

This module must stay deterministic: no network, clock or randomness. All of
that lives in activities, which are referred to here by name.
"""

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

from .models import (
    ActorRef,
    AgentStatus,
    AskRecord,
    AskRequest,
    AskResult,
    AskSignal,
    LifecycleInput,
    Placement,
)

# Lifecycle calls to Substrate: short, retried until they succeed.
_LIFECYCLE = dict(
    start_to_close_timeout=timedelta(minutes=3),
    retry_policy=RetryPolicy(initial_interval=timedelta(seconds=1), maximum_interval=timedelta(seconds=20)),
)
# Work for the agent can run long; the heartbeat timeout detects a dead worker.
_ASK = dict(
    start_to_close_timeout=timedelta(hours=1),
    heartbeat_timeout=timedelta(seconds=20),
    retry_policy=RetryPolicy(
        initial_interval=timedelta(seconds=1), maximum_interval=timedelta(seconds=15), maximum_attempts=8
    ),
)


@workflow.defn(name="AgentLifecycle")
class AgentLifecycle:
    def __init__(self) -> None:
        self._queue: list[AskSignal] = []
        self._release = False
        self._status = AgentStatus(agent_id="", team="", kind="", version="", owner="", name="")

    @workflow.signal(name="ask")
    def ask(self, signal: AskSignal) -> None:
        if signal.id in self._status.asks:
            return  # a retried request; the first one stands
        self._status.asks[signal.id] = AskRecord(id=signal.id)
        self._status.order.append(signal.id)
        self._queue.append(signal)

    @workflow.signal(name="release")
    def release(self) -> None:
        self._release = True

    @workflow.query(name="status")
    def status(self) -> AgentStatus:
        return self._status

    @workflow.run
    async def run(self, spec: LifecycleInput) -> AgentStatus:
        agent_id = workflow.info().workflow_id
        idle = timedelta(seconds=spec.idle_seconds if spec.idle_seconds > 0 else 30)
        ttl = timedelta(seconds=spec.ttl_seconds) if spec.ttl_seconds > 0 else None
        actor = ActorRef(atespace=spec.team, name=agent_id, template=spec.template)
        status = self._status
        status.agent_id, status.team, status.kind = agent_id, spec.team, spec.kind
        status.version, status.owner, status.name = spec.template, spec.owner, spec.name

        try:
            await workflow.execute_activity("CreateActor", actor, **_LIFECYCLE)
            awake = False

            while True:
                # Awake: wait for more work, but only for the idle window.
                # Frozen: wait for as long as it takes (or until the ttl), with
                # nothing running anywhere.
                try:
                    await workflow.wait_condition(
                        lambda: self._release or bool(self._queue),
                        timeout=idle if awake else ttl,
                    )
                except asyncio.TimeoutError:
                    if awake:
                        await workflow.execute_activity("SuspendActor", actor, **_LIFECYCLE)
                        awake = False
                        status.freezes += 1
                        status.state = "frozen"
                        continue
                    status.ended = "expired"
                    return status

                if not self._queue:  # released, and no work left to do first
                    status.ended = "released"
                    return status

                signal = self._queue.pop(0)
                record = status.asks[signal.id]
                place: Placement = await workflow.execute_activity(
                    "ResumeActor", actor, result_type=Placement, **_LIFECYCLE
                )
                awake = True
                status.state = "running"
                if place.resumed:
                    status.wakes += 1
                record.status, record.worker_pod, record.woke_agent = "running", place.worker_pod, place.resumed

                try:
                    result: AskResult = await workflow.execute_activity(
                        "RunAsk",
                        AskRequest(actor=actor, ask_id=signal.id, input=signal.input),
                        result_type=AskResult,
                        **_ASK,
                    )
                    record.status, record.output = "done", result.output
                    status.instance_id = result.instance_id
                except ActivityError as err:
                    # A failed ask is recorded, not fatal: the agent stays
                    # usable for the next one.
                    cause = err.cause
                    record.status = "failed"
                    record.error = cause.message if isinstance(cause, ApplicationError) else str(cause or err)
        except asyncio.CancelledError:
            status.ended = "cancelled"
            raise
        finally:
            # Whatever ends the lifecycle, remove the agent. Shielded so it
            # still runs after a cancel.
            await asyncio.shield(workflow.execute_activity("DeleteActor", actor, **_LIFECYCLE))
            status.state = "deleted"

"""The durable orchestration for one agent session.

One workflow drives one Substrate actor, and they share a name. The workflow
holds the "when" (wake for a turn, suspend when idle, clean up at the end);
the actor holds the agent's memory.

This module must stay deterministic: no network, clock or randomness. All of
that lives in activities, which are referred to here by name.
"""

import asyncio
import re
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

from .models import ActorRef, Placement, SessionInput, Status, TurnRecord, TurnRequest, TurnResult, TurnSignal

_DNS_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")

# Lifecycle calls to Substrate: short, retried until they succeed.
_LIFECYCLE = dict(
    start_to_close_timeout=timedelta(minutes=3),
    retry_policy=RetryPolicy(initial_interval=timedelta(seconds=1), maximum_interval=timedelta(seconds=20)),
)
# A turn can run long; the heartbeat timeout is what detects a dead worker.
_TURN = dict(
    start_to_close_timeout=timedelta(hours=1),
    heartbeat_timeout=timedelta(seconds=20),
    retry_policy=RetryPolicy(
        initial_interval=timedelta(seconds=1), maximum_interval=timedelta(seconds=15), maximum_attempts=8
    ),
)


@workflow.defn(name="AgentSession")
class AgentSession:
    def __init__(self) -> None:
        self._pending: list[TurnSignal] = []
        self._end = False
        self._status = Status(actor="", actor_state="created")

    @workflow.signal(name="turn")
    def turn(self, signal: TurnSignal) -> None:
        self._pending.append(signal)

    @workflow.signal(name="end")
    def end(self) -> None:
        self._end = True

    @workflow.query(name="status")
    def status(self) -> Status:
        return self._status

    @workflow.run
    async def run(self, session: SessionInput) -> Status:
        name = workflow.info().workflow_id
        if not _DNS_LABEL.match(name):
            raise ApplicationError(
                "workflow ID is used as the actor name and must be a lowercase DNS label",
                type="BadName",
                non_retryable=True,
            )
        idle = timedelta(seconds=session.idle_suspend_seconds if session.idle_suspend_seconds > 0 else 30)
        actor = ActorRef(atespace=session.atespace, name=name, template=session.template)
        status = self._status
        status.actor = f"{session.atespace}/{name}"

        try:
            await workflow.execute_activity("CreateActor", actor, **_LIFECYCLE)
            running = False

            while True:
                # The idle timeout only applies while the actor is running.
                # While it is suspended the workflow waits here with no timer,
                # for as long as it takes, consuming nothing.
                try:
                    await workflow.wait_condition(
                        lambda: self._end or bool(self._pending),
                        timeout=idle if running else None,
                    )
                except asyncio.TimeoutError:
                    await workflow.execute_activity("SuspendActor", actor, **_LIFECYCLE)
                    running = False
                    status.suspends += 1
                    status.actor_state = "suspended"
                    continue

                if not self._pending:  # only the end signal is left
                    return status

                signal = self._pending.pop(0)
                place: Placement = await workflow.execute_activity(
                    "ResumeActor", actor, result_type=Placement, **_LIFECYCLE
                )
                running = True
                status.actor_state = "running"
                if place.resumed:
                    status.resumes += 1

                record = TurnRecord(
                    id=f"{name}-t{len(status.turns) + 1}",
                    input=signal.input,
                    worker_pod=place.worker_pod,
                    resumed=place.resumed,
                )
                try:
                    result: TurnResult = await workflow.execute_activity(
                        "RunTurn",
                        TurnRequest(actor=actor, turn_id=record.id, input=signal.input, work_seconds=signal.work_seconds),
                        result_type=TurnResult,
                        **_TURN,
                    )
                    record.output, record.instance_id = result.output, result.instance_id
                    status.agent_turn_count = result.turn_count
                except ActivityError as err:
                    # A failed turn is recorded, not fatal: the session stays
                    # usable for the next turn.
                    record.error = str(err.cause or err)
                status.turns.append(record)
        finally:
            # Whatever ends the workflow (end signal, cancellation, failure),
            # remove the actor. Shielded so it still runs after a cancel.
            await asyncio.shield(workflow.execute_activity("DeleteActor", actor, **_LIFECYCLE))
            status.actor_state = "deleted"

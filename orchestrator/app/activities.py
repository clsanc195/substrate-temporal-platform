"""Activities: the steps that touch the outside world.

A workflow cannot make network calls itself, so each call to Substrate or to
the agent is an activity. Temporal retries them on failure, so every one is
written to be safe to run twice.
"""

import asyncio

import grpc
from temporalio import activity
from temporalio.exceptions import ApplicationError

import ateapi_pb2 as pb  # generated at image build from proto/ateapi.proto

from . import substrate
from .models import ActorRef, Placement, TurnRequest, TurnResult

_REJECTED = {grpc.StatusCode.INVALID_ARGUMENT, grpc.StatusCode.NOT_FOUND, grpc.StatusCode.PERMISSION_DENIED}


def _ref(actor: ActorRef) -> pb.ObjectRef:
    return pb.ObjectRef(atespace=actor.atespace, name=actor.name)


class SubstrateActivities:
    def __init__(self, cfg: substrate.Config) -> None:
        self._cfg = cfg

    @activity.defn(name="CreateActor")
    async def create_actor(self, actor: ActorRef) -> None:
        """Registers the actor. Nothing runs yet; it starts out suspended."""
        request = pb.CreateActorRequest(
            actor=pb.Actor(
                metadata=pb.ResourceMetadata(atespace=actor.atespace, name=actor.name),
                actor_template=pb.ObjectRef(atespace=actor.atespace, name=actor.template),
            )
        )
        async with substrate.control(self._cfg) as control:
            try:
                await control.CreateActor(request)
            except grpc.aio.AioRpcError as err:
                if err.code() == grpc.StatusCode.ALREADY_EXISTS:
                    return  # a retry of a call that already succeeded
                if err.code() in _REJECTED:
                    raise ApplicationError(
                        f"create actor rejected: {err.details()}", type="CreateRejected", non_retryable=True
                    ) from err
                raise

    @activity.defn(name="ResumeActor")
    async def resume_actor(self, actor: ActorRef) -> Placement:
        """Restores the actor onto a warm sandbox host.

        A crashed actor is first reverted to its last durable snapshot, which
        is Substrate's documented recovery path. RESOURCE_EXHAUSTED (no host
        has room) is raised as-is and retried by Temporal with backoff.
        """
        request = pb.ResumeActorRequest(actor=_ref(actor))
        async with substrate.control(self._cfg) as control:
            try:
                response = await control.ResumeActor(request)
            except grpc.aio.AioRpcError as err:
                if err.code() != grpc.StatusCode.FAILED_PRECONDITION:
                    raise
                current = await control.GetActor(pb.GetActorRequest(actor=_ref(actor)))
                if current.status.state != pb.ACTOR_STATE_CRASHED:
                    raise
                activity.logger.warning("actor crashed; reverting to last snapshot", extra={"actor": actor.name})
                await control.RevertActor(pb.RevertActorRequest(actor=_ref(actor)))
                response = await control.ResumeActor(request)
        assignment = response.actor.status.worker_assignment
        return Placement(resumed=response.resumed, worker_pod=assignment.worker_pod, node=assignment.node_name)

    @activity.defn(name="SuspendActor")
    async def suspend_actor(self, actor: ActorRef) -> None:
        """Freezes the actor's memory and files to storage and frees its host.

        Synchronous mode returns only once the snapshot is in object storage.
        The default asynchronous mode returns earlier and can lose the state
        if the node dies before the upload.
        """
        request = pb.SuspendActorRequest(
            actor=_ref(actor),
            options=pb.SuspendOptions(mode=pb.DURABILITY_MODE_SYNCHRONOUS),
        )
        async with substrate.control(self._cfg) as control:
            await control.SuspendActor(request)

    @activity.defn(name="DeleteActor")
    async def delete_actor(self, actor: ActorRef) -> None:
        async with substrate.control(self._cfg) as control:
            try:
                await control.DeleteActor(pb.DeleteActorRequest(actor=_ref(actor)))
            except grpc.aio.AioRpcError as err:
                if err.code() != grpc.StatusCode.NOT_FOUND:
                    raise

    @activity.defn(name="RunTurn")
    async def run_turn(self, req: TurnRequest) -> TurnResult:
        """Posts a turn to the agent and polls until it finishes.

        Heartbeats let Temporal notice quickly if this worker dies. The agent
        treats the turn ID as an idempotency key, so a retry re-attaches to
        the turn in progress instead of starting the work again.
        """
        async with substrate.router(self._cfg, req.actor.atespace, req.actor.name) as agent:
            posted = await agent.post(
                "/turn", json={"id": req.turn_id, "input": req.input, "work_seconds": req.work_seconds}
            )
            if posted.status_code == 400:
                raise ApplicationError(
                    f"agent rejected turn: {posted.text.strip()}", type="TurnRejected", non_retryable=True
                )
            posted.raise_for_status()

            while True:
                # A 404 here means the agent no longer knows the turn (its state
                # was rolled back). Raising makes Temporal retry, which re-posts.
                polled = await agent.get(f"/turn/{req.turn_id}")
                polled.raise_for_status()
                turn = polled.json()
                if turn["status"] == "done":
                    return TurnResult(
                        output=turn["output"], instance_id=turn["instance_id"], turn_count=turn["turn_count"]
                    )
                activity.heartbeat(turn.get("progress", 0))
                await asyncio.sleep(1)

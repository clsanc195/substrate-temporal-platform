"""Activities: the steps that touch the outside world.

A workflow cannot make network calls itself, so each call to Substrate or to
the agent is an activity. Temporal retries them on failure, so every one is
written to be safe to run twice.
"""

import asyncio

import grpc
from google.protobuf import json_format
from temporalio import activity
from temporalio.exceptions import ApplicationError

import ateapi_pb2 as pb  # generated at image build from proto/ateapi.proto

from . import definitions, substrate
from .models import ActorRef, AskRequest, AskResult, Placement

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
                if err.code() in _REJECTED:
                    raise ApplicationError(
                        f"create actor rejected: {err.details()}", type="CreateRejected", non_retryable=True
                    ) from err
                if err.code() != grpc.StatusCode.ALREADY_EXISTS:  # else: a retry of a call that already succeeded
                    raise

            # Outbound access is closed unless the agent's version asked for
            # some. The rules are set here, before the agent first runs.
            outbound = await definitions.outbound_of(self._cfg, actor.atespace, actor.template)
            if outbound:
                policy = json_format.ParseDict(
                    {"metadata": {"atespace": actor.atespace, "name": "default"},
                     "rules": definitions.egress_rules(actor.atespace, outbound)}, pb.EgressPolicy())
                try:
                    await control.CreateActorEgressPolicy(
                        pb.CreateActorEgressPolicyRequest(actor=_ref(actor), egress_policy=policy))
                except grpc.aio.AioRpcError as err:
                    if err.code() != grpc.StatusCode.ALREADY_EXISTS:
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

    @activity.defn(name="RunAsk")
    async def run_ask(self, req: AskRequest) -> AskResult:
        """Hands the agent one piece of work and waits until it is finished.

        Heartbeats let Temporal notice quickly if this process dies. The agent
        treats the ask ID as an idempotency key, so a retry re-attaches to the
        work in progress instead of starting it again.
        """
        async with substrate.router(self._cfg, req.actor.atespace, req.actor.name) as agent:
            posted = await agent.post("/v1/asks", json={"id": req.ask_id, "input": req.input})
            if posted.status_code == 400:
                raise ApplicationError(f"agent rejected the request: {posted.text.strip()}", type="AgentFailed",
                                       non_retryable=True)
            posted.raise_for_status()

            while True:
                # A 404 here means the agent no longer knows the ask (its state
                # was rolled back). Raising makes Temporal retry, which re-posts.
                polled = await agent.get(f"/v1/asks/{req.ask_id}")
                polled.raise_for_status()
                ask = polled.json()
                if ask["status"] == "done":
                    info = (await agent.get("/v1/info")).json()
                    return AskResult(output=ask.get("output"), instance_id=info.get("instance_id", ""))
                if ask["status"] == "failed":
                    # The agent's own code failed. Retrying would only repeat it.
                    raise ApplicationError(ask.get("error") or "agent failed", type="AgentFailed", non_retryable=True)
                activity.heartbeat(ask.get("progress"))
                await asyncio.sleep(1)

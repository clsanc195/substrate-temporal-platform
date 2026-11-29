"""Deploying a version of an agent, and checking it can be frozen.

A team hands the platform a container image. This module registers it with
Substrate and then runs the freeze test: it starts two copies, freezes one and
wakes it, and checks that both behave. A version that fails is removed and
never becomes available to callers.

The test uses only the contract's /v1/info endpoint, so it never runs the
team's business logic.
"""

import asyncio
import json
import re
import uuid
from dataclasses import dataclass, field

import grpc
from google.protobuf import json_format

import ateapi_pb2 as pb  # generated at image build from proto/ateapi.proto

from . import substrate

_VERSION = re.compile(r"^(?P<kind>[a-z0-9]([-a-z0-9]*[a-z0-9])?)-(?P<digest>[0-9a-f]{10})$")
POOL_LABELS = {"workload": "agents"}  # which sandbox hosts run agents

# Outbound HTTPS from an agent is re-encrypted by the runtime's egress gateway,
# so every agent is given the gateway's certificate authority to trust.
TRUST_DIR = "/run/platform/trust"
TRUST_FILE = f"{TRUST_DIR}/trust-bundle.pem"
# Where a version's outbound rules are kept: on the version itself, so the
# manager needs no database of its own to remember them.
OUTBOUND_ENV = "PLATFORM_OUTBOUND"


class DeployError(Exception):
    pass


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class DeployResult:
    team: str
    kind: str
    version: str
    status: str  # deployed | unchanged
    checks: list[Check] = field(default_factory=list)


def version_name(kind: str, image: str) -> str:
    """Versions are immutable in Substrate, so each is named after its image digest."""
    match = re.search(r"@sha256:([0-9a-f]{64})$", image)
    if not match:
        raise DeployError("image must be pinned by digest, e.g. registry/name@sha256:...")
    return f"{kind}-{match.group(1)[:10]}"


def _ref(team: str, name: str) -> pb.ObjectRef:
    return pb.ObjectRef(atespace=team, name=name)


async def current_version(cfg: substrate.Config, team: str, kind: str) -> str | None:
    """The newest deployed version of an agent kind that is ready to use."""
    async with substrate.control(cfg) as control:
        try:
            listed = await control.ListActorTemplates(pb.ListActorTemplatesRequest(atespace=team))
        except grpc.aio.AioRpcError as err:
            if err.code() in (grpc.StatusCode.NOT_FOUND, grpc.StatusCode.PERMISSION_DENIED):
                return None
            raise
    ready = []
    for template in listed.actor_templates:
        match = _VERSION.match(template.metadata.name)
        if match and match.group("kind") == kind and template.status.golden_snapshot_status.golden_tag.name:
            ready.append(template)
    if not ready:
        return None
    return max(ready, key=lambda t: t.metadata.create_time.ToNanoseconds()).metadata.name


def egress_rules(team: str, outbound: list[dict]) -> list[dict]:
    """Turns a version's outbound list into the runtime's egress rules.

    Each entry is {"host": ..., "secret": "name/key" or ""}. With a secret, the
    gateway replaces the agent's Authorization header with the secret's value,
    read from the team's own namespace. The agent never holds the secret.
    """
    rules = []
    for entry in outbound:
        if entry.get("secret"):
            name, key = entry["secret"].split("/", 1)
            rules.append({"https": {"hostnames": [entry["host"]], "effects": {"replaceHeaders": [{
                "header": "Authorization", "prefix": "Bearer ",
                "credentialUri": f"ate-secret://k8s.io/default/team-{team}/{name}/{key}"}]}}})
        else:
            rules.append({"tlsPassthrough": {"hostnames": [entry["host"]]}})
    return rules


async def outbound_of(cfg: substrate.Config, team: str, version: str) -> list[dict]:
    """The outbound list a version was deployed with."""
    async with substrate.control(cfg) as control:
        template = await control.GetActorTemplate(pb.GetActorTemplateRequest(actor_template=_ref(team, version)))
    for container in template.containers:
        for env in container.env:
            if env.name == OUTBOUND_ENV:
                return json.loads(env.value)
    return []


async def deploy(cfg: substrate.Config, team: str, kind: str, image: str, cpu_millicores: int,
                 memory_mb: int, command: list[str] | None, outbound: list[dict] | None = None) -> DeployResult:
    version = version_name(kind, image)
    container: dict = {
        "name": "agent",
        "image": image,
        # The wake call returns only once the agent answers here.
        "wakeupProbe": {"httpGet": {"path": "/health", "port": 80}},
        "env": [{"name": "SSL_CERT_FILE", "value": TRUST_FILE},
                {"name": OUTBOUND_ENV, "value": json.dumps(outbound or [])}],
        "volumeMounts": [{"name": "trust", "mountPath": TRUST_DIR}],
    }
    if command:
        container["command"] = command
    template = json_format.ParseDict(
        {
            "metadata": {"atespace": team, "name": version},
            "workerSelector": {"matchLabels": POOL_LABELS},
            "containers": [container],
            "volumes": [{"name": "trust", "systemInfo": {"dataSources": [{"trustBundle": {
                "names": ["egress-mitm.ate.dev", "system-roots.ate.dev"], "path": "trust-bundle.pem"}}]}}],
            "resources": {"limits": {"cpuMillicores": cpu_millicores, "memoryBytes": memory_mb * 1024 * 1024}},
            # Capture process memory, not just files, so the agent's state survives a freeze.
            "snapshotConfig": {"preferredFidelity": "SNAPSHOT_FIDELITY_MEMORY"},
        },
        pb.ActorTemplate(),
    )

    async with substrate.control(cfg) as control:
        try:
            await control.CreateAtespace(pb.CreateAtespaceRequest(
                atespace=pb.Atespace(metadata=pb.ResourceMetadata(name=team))))
        except grpc.aio.AioRpcError as err:
            if err.code() != grpc.StatusCode.ALREADY_EXISTS:
                raise

        try:
            await control.CreateActorTemplate(pb.CreateActorTemplateRequest(actor_template=template))
        except grpc.aio.AioRpcError as err:
            if err.code() == grpc.StatusCode.ALREADY_EXISTS:
                return DeployResult(team=team, kind=kind, version=version, status="unchanged")
            raise DeployError(f"the runtime rejected this version: {err.details()}") from err

        try:
            # Substrate boots the image once and snapshots it; every agent of
            # this version is cloned from that snapshot.
            for _ in range(120):
                got = await control.GetActorTemplate(pb.GetActorTemplateRequest(actor_template=_ref(team, version)))
                golden = got.status.golden_snapshot_status
                if golden.error_message:
                    raise DeployError(f"the agent failed to start: {golden.error_message}")
                if golden.golden_tag.name:
                    break
                await asyncio.sleep(1)
            else:
                raise DeployError("the agent did not become ready within two minutes")

            checks = await _freeze_test(cfg, control, team, version)
            if not all(c.passed for c in checks):
                failed = "; ".join(f"{c.name} ({c.detail})" for c in checks if not c.passed)
                raise DeployError(f"freeze test failed: {failed}")
        except BaseException:
            await control.DeleteActorTemplate(pb.DeleteActorTemplateRequest(actor_template=_ref(team, version)))
            raise
    return DeployResult(team=team, kind=kind, version=version, status="deployed", checks=checks)


async def _freeze_test(cfg: substrate.Config, control, team: str, version: str) -> list[Check]:
    """Starts two copies, freezes and wakes one, and checks both behave."""
    tag = uuid.uuid4().hex[:6]
    names = [f"freezetest-{tag}-a", f"freezetest-{tag}-b"]
    checks: list[Check] = []

    async def info(name: str) -> dict:
        async with substrate.router(cfg, team, name) as agent:
            response = await agent.get("/v1/info")
            response.raise_for_status()
            return response.json()

    try:
        for name in names:
            await control.CreateActor(pb.CreateActorRequest(actor=pb.Actor(
                metadata=pb.ResourceMetadata(atespace=team, name=name), actor_template=_ref(team, version))))
            await control.ResumeActor(pb.ResumeActorRequest(actor=_ref(team, name)))

        try:
            first, second = await info(names[0]), await info(names[1])
            checks.append(Check("answers after its first wake", True))
        except Exception as err:
            return checks + [Check("answers after its first wake", False, str(err))]

        distinct = bool(first.get("instance_id")) and first.get("instance_id") != second.get("instance_id")
        checks.append(Check(
            "two copies have different identities", distinct,
            "" if distinct else "both reported the same identity: something is created at startup "
                                "and so is shared by every copy"))

        await control.SuspendActor(pb.SuspendActorRequest(
            actor=_ref(team, names[0]), options=pb.SuspendOptions(mode=pb.DURABILITY_MODE_SYNCHRONOUS)))
        await control.ResumeActor(pb.ResumeActorRequest(actor=_ref(team, names[0])))
        try:
            after = await info(names[0])
            checks.append(Check("answers after being frozen and woken", True))
            same = after.get("instance_id") == first.get("instance_id")
            checks.append(Check("memory survives a freeze", same,
                                "" if same else "identity changed across the freeze, so memory was not kept"))
        except Exception as err:
            checks.append(Check("answers after being frozen and woken", False, str(err)))
    finally:
        for name in names:
            try:
                await control.DeleteActor(pb.DeleteActorRequest(actor=_ref(team, name)))
            except grpc.aio.AioRpcError:
                pass
    return checks

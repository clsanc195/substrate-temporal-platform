"""Data passed between the lifecycle workflow, its activities and the API.

Kept free of I/O imports so the workflow sandbox can load it.
"""

from dataclasses import dataclass, field
from typing import Any

TASK_QUEUE = "agent-lifecycle"
WORKFLOW = "AgentLifecycle"


@dataclass
class LifecycleInput:
    team: str  # also the Substrate atespace the agent lives in
    kind: str  # which agent definition, e.g. "refund-investigator"
    template: str  # the deployed version of that definition
    owner: str = ""  # the caller's process that this agent belongs to
    name: str = ""  # the caller's label for it within that process
    # How long the agent stays awake after finishing work before it is frozen.
    # Substrate does not freeze idle agents on its own; this countdown does.
    idle_seconds: int = 30
    # How long a frozen agent is kept with no new work before it is removed.
    # Catches agents whose owner went away without releasing them. 0 = keep.
    ttl_seconds: int = 0


@dataclass
class AskSignal:
    id: str
    input: Any = None


@dataclass
class AskRecord:
    id: str
    status: str = "queued"  # queued | running | done | failed
    output: Any = None
    error: str = ""
    worker_pod: str = ""  # sandbox host that ran the agent for this ask
    woke_agent: bool = False  # whether this ask had to wake the agent


@dataclass
class AgentStatus:
    agent_id: str
    team: str
    kind: str
    version: str
    owner: str
    name: str
    state: str = "created"  # created | running | frozen | deleted
    asks: dict[str, AskRecord] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)
    wakes: int = 0
    freezes: int = 0
    instance_id: str = ""  # from the agent's own memory; constant across freezes
    ended: str = ""  # why it ended: released | expired | cancelled


@dataclass
class ActorRef:
    """Names one Substrate actor. `name` is also the lifecycle workflow's ID."""

    atespace: str
    name: str
    template: str


@dataclass
class Placement:
    resumed: bool  # False when the actor was already running
    worker_pod: str
    node: str


@dataclass
class AskRequest:
    actor: ActorRef
    ask_id: str
    input: Any = None


@dataclass
class AskResult:
    output: Any = None
    instance_id: str = ""

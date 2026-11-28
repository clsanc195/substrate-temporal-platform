"""Data passed between the workflow, its activities and its callers.

Kept free of I/O imports so the workflow sandbox can load it.
"""

from dataclasses import dataclass, field

TASK_QUEUE = "agent-sessions"


@dataclass
class SessionInput:
    atespace: str
    template: str
    # How long the actor stays running after a turn before the workflow
    # suspends it. Substrate does not suspend idle actors on its own, so this
    # timer is what frees the sandbox host.
    idle_suspend_seconds: int = 30


@dataclass
class TurnSignal:
    input: str
    work_seconds: int = 0


@dataclass
class ActorRef:
    """Names one actor. `name` doubles as the Temporal workflow ID."""

    atespace: str
    name: str
    template: str


@dataclass
class Placement:
    resumed: bool  # False when the actor was already running
    worker_pod: str  # the Substrate sandbox host now running the actor
    node: str


@dataclass
class TurnRequest:
    actor: ActorRef
    turn_id: str
    input: str
    work_seconds: int


@dataclass
class TurnResult:
    output: str
    instance_id: str  # identity held in the agent's memory; unchanged across suspends
    turn_count: int  # turns the agent remembers, from its own memory


@dataclass
class TurnRecord:
    id: str
    input: str
    output: str = ""
    error: str = ""
    worker_pod: str = ""  # sandbox host that ran the actor for this turn
    resumed: bool = False  # whether this turn had to wake the actor
    instance_id: str = ""


@dataclass
class Status:
    actor: str
    actor_state: str  # created | running | suspended | deleted
    turns: list[TurnRecord] = field(default_factory=list)
    resumes: int = 0
    suspends: int = 0
    # Reported from the agent's own memory. It matching len(turns) after a
    # suspend is the proof that RAM survived.
    agent_turn_count: int = 0

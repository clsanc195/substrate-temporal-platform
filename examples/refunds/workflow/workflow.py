"""Refund request: an example business process written by a solution team.

It is an ordinary Temporal workflow. The only platform-specific thing in it is
`agent(...)`. It says what the business needs done and in what order; it never
says when the agent should be woken, frozen or removed.
"""

from dataclasses import dataclass, field

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from platform_sdk.temporal import agent


@dataclass
class RefundInput:
    order_id: str
    amount: int
    reason: str


@dataclass
class Decision:
    approved: bool
    by: str = ""


@dataclass
class RefundStatus:
    stage: str = "received"
    finding: dict = field(default_factory=dict)
    approved_by: str = ""
    outcome: dict = field(default_factory=dict)


@workflow.defn(name="RefundRequest")
class RefundRequest:
    def __init__(self) -> None:
        self._status = RefundStatus()
        self._decision: bool | None = None

    @workflow.signal
    def decide(self, decision: Decision) -> None:
        """A manager's answer. Can arrive minutes or days after the review."""
        self._decision = decision.approved
        self._status.approved_by = decision.by

    @workflow.query
    def status(self) -> RefundStatus:
        return self._status

    @workflow.run
    async def run(self, request: RefundInput) -> RefundStatus:
        status = self._status
        investigator = agent("refund-investigator")

        status.stage = "under review"
        status.finding = await investigator.ask({
            "task": "review", "order_id": request.order_id, "amount": request.amount, "reason": request.reason,
        })

        if status.finding["needs_approval"]:
            status.stage = "waiting for sign-off"
            await workflow.wait_condition(lambda: self._decision is not None)
            if not self._decision:
                status.stage = "explaining the rejection"
                status.outcome = await investigator.ask({"task": "explain_rejection"})
                status.stage = "closed: rejected"
                return status

        status.stage = "issuing the refund"
        # No order details are passed here: the agent remembers the case.
        status.outcome = await investigator.ask({"task": "issue_refund"})
        status.stage = "closed: refunded"
        return status

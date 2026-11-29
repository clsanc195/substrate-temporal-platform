"""Refund request: an example business process written by a solution team.

It is an ordinary Temporal workflow. The only platform-specific thing in it is
`agent(...)`. It says what the business needs done and in what order; it never
says when the agent should be woken, frozen or removed.

The agent advises. The decisions stay here: which requests need a person, and
when money is paid out.
"""

from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from platform_sdk.temporal import agent

APPROVAL_LIMIT = 200  # a manager signs off on anything above this, whatever the agent recommends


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
    decided_by: str = ""
    refund: dict = field(default_factory=dict)
    message_to_customer: str = ""


@workflow.defn(name="RefundRequest")
class RefundRequest:
    def __init__(self) -> None:
        self._status = RefundStatus()
        self._decision: bool | None = None

    @workflow.signal
    def decide(self, decision: Decision) -> None:
        """A manager's answer. Can arrive minutes or days after the review."""
        self._decision = decision.approved
        self._status.decided_by = decision.by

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

        approved = status.finding["recommendation"] == "approve"
        if not approved or request.amount > APPROVAL_LIMIT:
            status.stage = "waiting for sign-off"
            await workflow.wait_condition(lambda: self._decision is not None)
            approved = self._decision
        else:
            status.decided_by = "policy: the agent approved and the amount is within the limit"

        if approved:
            status.stage = "issuing the refund"
            status.refund = await workflow.execute_activity(
                "issue_refund", request, start_to_close_timeout=timedelta(seconds=30))

        status.stage = "writing to the customer"
        # No order details are passed here: the agent remembers the case.
        reply = await investigator.ask({
            "task": "write_message", "decision": "refund approved" if approved else "refund refused"})
        status.message_to_customer = reply["message_to_customer"]
        status.stage = "closed: refunded" if approved else "closed: refused"
        return status

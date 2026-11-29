"""Paying out a refund. Stands in for a call to the shop's payment system."""

from temporalio import activity

from workflow import RefundInput


@activity.defn(name="issue_refund")
async def issue_refund(request: RefundInput) -> dict:
    return {"refund_id": f"RF-{request.order_id}", "amount": request.amount}

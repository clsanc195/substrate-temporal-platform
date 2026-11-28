"""Refund investigator: an example agent written by a solution team.

This is a placeholder with no model behind it. It stands where a real agent
would: it is given a task, works on it for a while, and answers. What it
learns about a case stays in its memory, so later tasks on the same case do
not have to repeat the details.

Nothing here knows how the agent is hosted, frozen or woken.
"""

import time

from platform_agent import Agent

APPROVAL_LIMIT = 200  # refunds above this need a manager's sign-off

agent = Agent()


@agent.on_message
def handle(message, ctx):
    task = message["task"]

    if task == "review":
        ctx.progress("reading the order")
        time.sleep(2)
        ctx.progress("checking the refund policy")
        time.sleep(2)
        # Remembered for later tasks on this case.
        ctx.memory["case"] = {
            "order_id": message["order_id"],
            "amount": message["amount"],
            "reason": message["reason"],
        }
        return {
            "recommendation": "refund in full",
            "amount": message["amount"],
            "needs_approval": message["amount"] > APPROVAL_LIMIT,
            "summary": f"Order {message['order_id']}: {message['reason']}. Policy allows a full refund.",
        }

    # Every task below relies on what "review" left in memory.
    case = ctx.memory.get("case")
    if case is None:
        raise RuntimeError("asked to act on a case this agent has not reviewed")

    if task == "issue_refund":
        ctx.progress("issuing the refund")
        time.sleep(2)
        return {
            "refunded": case["amount"],
            "order_id": case["order_id"],
            "message_to_customer": f"Your refund of ${case['amount']} for order {case['order_id']} is on its way.",
            "handled_by": ctx.instance_id,
        }

    if task == "explain_rejection":
        time.sleep(1)
        return {
            "refunded": 0,
            "order_id": case["order_id"],
            "message_to_customer": f"We could not approve a refund for order {case['order_id']}.",
            "handled_by": ctx.instance_id,
        }

    raise ValueError(f"unknown task: {task}")


if __name__ == "__main__":
    agent.serve()

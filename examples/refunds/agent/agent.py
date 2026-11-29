"""Refund investigator: an example agent written by a solution team.

A small LangGraph agent backed by an OpenAI model. Given a refund request it
looks up the order and the customer's refund history, compares them with the
refund policy, and recommends what to do. It only recommends: the team's
business workflow, or a person, makes the decision and issues any refund.

The conversation is kept in memory, so a later task on the same case starts
from what the agent already found.

Nothing here knows how the agent is hosted, frozen or woken, and it holds no
API key: the platform adds the key to its calls to the model on their way out.
"""

import os
import re

from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from platform_agent import Agent

import data

INSTRUCTIONS = """You investigate refund requests for an online shop.

Before recommending anything, look up the order and the customer's refund history with your tools.

Refund policy:
1. A refund is allowed within 30 days of delivery.
2. A damaged or faulty item gets a full refund.
3. A refund is never more than the price paid.
4. A customer with more than 3 refunds in the last 90 days must be checked by a person.

Recommend "approve" when the policy clearly allows the refund and "reject" when it clearly forbids it.
Recommend "unsure" when rule 4 applies or you cannot tell.

When asked to review a request, give your reasons in two or three sentences, then finish with one
last line in exactly this form:
RECOMMENDATION: approve
(or reject, or unsure). You only recommend. You never issue a refund yourself."""


@tool
def look_up_order(order_id: str) -> dict:
    """The order's item, the price paid, days since delivery, and the customer's id."""
    return data.ORDERS.get(order_id, {"error": f"there is no order {order_id}"})


@tool
def refund_history(customer_id: str) -> dict:
    """How many refunds this customer has received in the last 90 days."""
    if customer_id not in data.REFUNDS_LAST_90_DAYS:
        return {"error": f"there is no customer {customer_id}"}
    return {"customer_id": customer_id, "refunds_last_90_days": data.REFUNDS_LAST_90_DAYS[customer_id]}


TOOLS = [look_up_order, refund_history]
# The key is a placeholder. The platform replaces it on the way out.
MODEL = ChatOpenAI(
    model=os.environ.get("OPENAI_MODEL", "gpt-5.4-mini"), api_key="added-by-the-platform"
).bind_tools(TOOLS)


def think(state: MessagesState) -> dict:
    """One turn of the model: it either answers or asks for a tool."""
    return {"messages": [MODEL.invoke([("system", INSTRUCTIONS), *state["messages"]])]}


# The agent's reasoning loop: think, use a tool if the model asked for one, think again.
builder = StateGraph(MessagesState)
builder.add_node("think", think)
builder.add_node("tools", ToolNode(TOOLS))
builder.add_edge(START, "think")
builder.add_conditional_edges("think", tools_condition)
builder.add_edge("tools", "think")
# The conversation lives in this process's memory and nowhere else.
GRAPH = builder.compile(checkpointer=InMemorySaver())
CASE = {"configurable": {"thread_id": "case"}}


def say(text: str) -> str:
    """Adds a message to the case's conversation and returns the agent's reply."""
    result = GRAPH.invoke({"messages": [("user", text)]}, CASE)
    return str(result["messages"][-1].text).strip()


agent = Agent()


@agent.on_message
def handle(message, ctx):
    task = message["task"]

    if task == "review":
        ctx.progress("investigating the request")
        reply = say(
            f"Review this refund request. Order: {message['order_id']}. "
            f"Amount claimed: ${message['amount']}. The customer's reason: {message['reason']}"
        )
        found = re.search(r"RECOMMENDATION:\s*(approve|reject|unsure)", reply, re.IGNORECASE)
        return {
            # Anything the agent did not state clearly goes to a person.
            "recommendation": found.group(1).lower() if found else "unsure",
            "reasons": re.sub(r"\s*RECOMMENDATION:.*", "", reply, flags=re.IGNORECASE | re.DOTALL).strip(),
        }

    if task == "write_message":
        # No order details arrive with this task: the agent remembers the case.
        if not GRAPH.get_state(CASE).values.get("messages"):
            raise RuntimeError("asked to write about a case this agent has not reviewed")
        ctx.progress("writing to the customer")
        return {"message_to_customer": say(
            f"The decision on this request is final: {message['decision']}. Write the short message "
            "to send the customer. Reply with the message only."
        )}

    raise ValueError(f"unknown task: {task}")


if __name__ == "__main__":
    agent.serve()

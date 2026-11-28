"""The agent lifecycle manager: one process serving the API and running agent lifecycles.

Temporal is its private machinery. Nothing outside the platform
talks to it.
"""

import asyncio
import logging
import os

import uvicorn
from temporalio.client import Client
from temporalio.worker import Worker

from . import api, substrate
from .activities import SubstrateActivities
from .lifecycle import AgentLifecycle
from .models import TASK_QUEUE

log = logging.getLogger("agent-lifecycle-manager")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    address = os.environ.get("TEMPORAL_ADDRESS", "temporal.platform.svc:7233")
    cfg = substrate.Config.from_env()
    temporal = await Client.connect(address)

    acts = SubstrateActivities(cfg)
    worker = Worker(
        temporal,
        task_queue=TASK_QUEUE,
        workflows=[AgentLifecycle],
        activities=[acts.create_actor, acts.resume_actor, acts.suspend_actor, acts.delete_actor, acts.run_ask],
    )
    server = uvicorn.Server(uvicorn.Config(
        api.build(temporal, cfg), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), log_level="warning"))

    log.info("agent lifecycle manager starting: temporal=%s task_queue=%s", address, TASK_QUEUE)
    async with worker:
        await server.serve()  # returns on SIGTERM/SIGINT; leaving the block drains the worker
    log.info("agent lifecycle manager stopped")


if __name__ == "__main__":
    asyncio.run(main())

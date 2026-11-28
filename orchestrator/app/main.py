"""Temporal worker for agent sessions.

Runs the AgentSession workflow and the activities that drive Substrate.
"""

import asyncio
import logging
import os
import signal

from temporalio.client import Client
from temporalio.worker import Worker

from . import substrate
from .activities import SubstrateActivities
from .models import TASK_QUEUE
from .workflow import AgentSession

log = logging.getLogger("orchestrator")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    address = os.environ.get("TEMPORAL_ADDRESS", "temporal.platform.svc:7233")
    client = await Client.connect(address)

    acts = SubstrateActivities(substrate.Config.from_env())
    worker = Worker(
        client,
        task_queue=TASK_QUEUE,
        workflows=[AgentSession],
        activities=[acts.create_actor, acts.resume_actor, acts.suspend_actor, acts.delete_actor, acts.run_turn],
    )

    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)

    log.info("worker starting: temporal=%s task_queue=%s", address, TASK_QUEUE)
    async with worker:
        await stop.wait()
    log.info("worker stopped")


if __name__ == "__main__":
    asyncio.run(main())

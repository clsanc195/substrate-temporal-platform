"""The refunds team's Temporal worker. It runs their workflow on their engine."""

import asyncio
import logging
import os

from temporalio.client import Client
from temporalio.worker import Worker

from platform_sdk.temporal.worker import platform_worker_options
from payments import issue_refund
from workflow import RefundRequest


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    client = await Client.connect(os.environ.get("TEMPORAL_ADDRESS", "temporal.team-refunds.svc:7233"))
    # Everything the platform adds: the `agent(...)` connector and clean-up.
    platform = platform_worker_options(team="refunds")
    worker = Worker(
        client,
        task_queue="refunds",
        workflows=[RefundRequest],
        activities=[issue_refund, *platform["activities"]],
        interceptors=platform["interceptors"],
    )
    logging.getLogger("refunds").info("refunds worker starting")
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())

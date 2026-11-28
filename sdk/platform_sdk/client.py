"""Engine-neutral client for the agent lifecycle manager.

Nothing here knows about Temporal or about how agents are hosted. It is three
calls: get an agent for a process, give it work and wait, release it.
"""

from __future__ import annotations

import os
from typing import Any, Awaitable, Callable, Optional

import httpx

DEFAULT_URL = "http://agent-lifecycle-manager.platform.svc"


class AgentFailed(Exception):
    """The agent's own code failed on this piece of work."""


class NoSuchAgent(Exception):
    """The team has no deployed version of this agent."""


class LifecycleManager:
    def __init__(self, team: str, url: Optional[str] = None) -> None:
        self.team = team
        self.url = url or os.environ.get("LIFECYCLE_MANAGER_URL", DEFAULT_URL)

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.url, timeout=70)

    async def ask(self, *, kind: str, owner: str, name: str, ask_id: str, input: Any, idle_seconds: int = 30,
                  on_wait: Optional[Callable[[], Awaitable[None] | None]] = None) -> Any:
        """Gives the agent a piece of work and returns its answer.

        `owner` is the caller's process and `name` its label for the agent; the
        same pair always reaches the same agent. `ask_id` must be unique per
        piece of work, so repeating a call does not repeat the work. `on_wait`
        is called between polls, for engines that need a heartbeat.

        The agent is created, woken, frozen and removed by the lifecycle manager. None of
        that is the caller's concern.
        """
        async with self._http() as http:
            ensured = await http.post("/v1/agents", json={
                "team": self.team, "kind": kind, "owner": owner, "name": name, "idle_seconds": idle_seconds})
            if ensured.status_code == 404:
                raise NoSuchAgent(ensured.json().get("detail", "no such agent"))
            ensured.raise_for_status()
            agent_id = ensured.json()["agent_id"]

            (await http.post(f"/v1/agents/{agent_id}/asks", json={"id": ask_id, "input": input})).raise_for_status()

            while True:
                polled = await http.get(f"/v1/agents/{agent_id}/asks/{ask_id}", params={"wait": 20})
                polled.raise_for_status()
                record = polled.json()
                if record["status"] == "done":
                    return record["output"]
                if record["status"] == "failed":
                    raise AgentFailed(record.get("error") or "the agent failed")
                if on_wait is not None:
                    waited = on_wait()
                    if waited is not None:
                        await waited

    async def release(self, *, owner: str, name: str) -> None:
        """Says the process is done with this agent. Safe to repeat."""
        async with self._http() as http:
            (await http.delete(f"/v1/owners/{owner}/agents/{name}")).raise_for_status()

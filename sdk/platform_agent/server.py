"""The agent-side library: turns one function into an agent the platform can run.

A team writes:

    from platform_agent import Agent

    agent = Agent()

    @agent.on_message
    def handle(message, ctx):
        return {"answer": ...}

    agent.serve()

and this module supplies everything the platform expects of an agent:

    GET  /health          200 once the agent can take requests
    GET  /v1/info         contract version, instance identity, asks handled
    POST /v1/asks         {"id", "input"} -> starts the work; idempotent on id
    GET  /v1/asks/<id>    status (running | done | failed), output, error, progress

It also takes care of the things that make an agent safe to freeze and wake:

  * Per-agent identity is created on first use, never at startup. Every agent
    is cloned from one snapshot of an already-started process, so anything made
    at startup would be identical in all of them.
  * A repeated ask with the same id returns the existing one instead of running
    the work again, so a caller can retry safely.
  * SIGTERM does not stop the process. A process that has exited cannot be
    frozen; the platform decides when the agent goes away.

Standard library only, so an agent image needs no extra packages for this.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import threading
import traceback
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional

CONTRACT = "v1"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def log(msg: str, **fields: Any) -> None:
    """One JSON object per line on stdout. The platform tags each line with the agent's name."""
    print(json.dumps({"time": _now(), "msg": msg, **fields}, default=str), flush=True)


class Context:
    """Passed to the handler with each message."""

    def __init__(self, agent: "Agent", ask_id: str) -> None:
        self._agent = agent
        self.ask_id = ask_id

    @property
    def instance_id(self) -> str:
        """This agent's identity. Stable for its whole life, including across freezes."""
        return self._agent._identity()

    @property
    def memory(self) -> dict:
        """A dict that lives in the agent's RAM. It survives being frozen and
        woken; it is lost if the agent is deleted or moved to a new version."""
        return self._agent.memory

    def progress(self, note: Any) -> None:
        """Reports how far along the work is. Shown to whoever is waiting."""
        self._agent._set_progress(self.ask_id, note)

    def log(self, msg: str, **fields: Any) -> None:
        log(msg, ask_id=self.ask_id, **fields)


class Agent:
    def __init__(self) -> None:
        self.memory: dict = {}
        self._handler: Optional[Callable[[Any, Context], Any]] = None
        self._lock = threading.Lock()
        self._instance_id = ""  # set on first use, never here; see module docstring
        self._asks: dict = {}

    def on_message(self, fn: Callable[[Any, Context], Any]) -> Callable[[Any, Context], Any]:
        """Registers the function that does the agent's work."""
        self._handler = fn
        return fn

    # -- internals ---------------------------------------------------------

    def _identity(self) -> str:
        with self._lock:
            if not self._instance_id:
                self._instance_id = secrets.token_hex(6)
                log("instance identity created", instance_id=self._instance_id)
            return self._instance_id

    def _set_progress(self, ask_id: str, note: Any) -> None:
        with self._lock:
            if ask_id in self._asks:
                self._asks[ask_id]["progress"] = note

    def _start(self, ask_id: str, payload: Any) -> tuple:
        with self._lock:
            if ask_id in self._asks:
                return dict(self._asks[ask_id]), False
            ask = {"id": ask_id, "status": "running", "output": None, "error": "", "progress": None,
                   "started_at": _now()}
            self._asks[ask_id] = ask
            snapshot = dict(ask)
        self._identity()
        log("ask started", ask_id=ask_id)
        threading.Thread(target=self._run, args=(ask, payload), daemon=True).start()
        return snapshot, True

    def _run(self, ask: dict, payload: Any) -> None:
        try:
            output = self._handler(payload, Context(self, ask["id"]))
            json.dumps(output)  # the answer has to travel as JSON
            update = {"status": "done", "output": output}
        except Exception as err:  # the handler's failure is the ask's outcome, not the agent's
            log("ask failed", ask_id=ask["id"], error=str(err), trace=traceback.format_exc())
            update = {"status": "failed", "error": f"{type(err).__name__}: {err}"}
        with self._lock:
            ask.update(update, finished_at=_now())
        log("ask finished", ask_id=ask["id"], status=ask["status"])

    def _info(self) -> dict:
        identity = self._identity()
        with self._lock:
            return {"contract": CONTRACT, "instance_id": identity, "asks_handled": len(self._asks)}

    # -- serving -----------------------------------------------------------

    def serve(self, port: Optional[int] = None) -> None:
        if self._handler is None:
            raise RuntimeError("register a handler with @agent.on_message before calling serve()")
        agent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # keep-alive; every response sets Content-Length

            def log_message(self, *_: Any) -> None:  # the readiness probe polls very often; stay quiet
                pass

            def _send(self, code: int, body: Any) -> None:
                data = json.dumps(body, default=str).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                if self.path == "/health":
                    # Deliberately does not touch identity: this is called before
                    # the platform takes the snapshot every agent is cloned from.
                    return self._send(200, {"ready": True})
                if self.path == "/v1/info":
                    return self._send(200, agent._info())
                if self.path.startswith("/v1/asks/"):
                    with agent._lock:
                        ask = agent._asks.get(self.path[len("/v1/asks/"):])
                        found = dict(ask) if ask is not None else None
                    if found is not None:
                        return self._send(200, found)
                    return self._send(404, {"error": "unknown ask"})
                self._send(404, {"error": "not found"})

            def do_POST(self) -> None:
                if self.path != "/v1/asks":
                    return self._send(404, {"error": "not found"})
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    ask_id = body["id"]
                    if not isinstance(ask_id, str) or not ask_id:
                        raise ValueError
                except (ValueError, KeyError, TypeError):
                    return self._send(400, {"error": "body must be JSON with a non-empty string id"})
                ask, created = agent._start(ask_id, body.get("input"))
                self._send(202 if created else 200, ask)

        signal.signal(signal.SIGTERM, lambda *_: log("SIGTERM received; staying alive so the agent can be frozen"))
        port = port or int(os.environ.get("AGENT_PORT", "80"))
        server = ThreadingHTTPServer(("", port), Handler)
        server.daemon_threads = True
        log("agent starting", port=port, contract=CONTRACT)
        server.serve_forever()

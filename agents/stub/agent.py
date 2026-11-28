"""Placeholder agent that runs inside a Substrate actor.

It keeps all of its state in process memory on purpose: if the turn count and
the instance ID survive a suspend/resume, the snapshot really did capture RAM.
There is no LLM call; a "turn" just sleeps for a while and echoes its input.

Substrate boots a template once, snapshots it (the "golden snapshot"), and
clones every new actor from that snapshot. Anything created at import or
startup is therefore identical in every actor, so per-actor identity is created
lazily, on the first turn, after the clone.

The HTTP contract the platform relies on:

    GET  /readyz        200 once the agent can take requests (wakeup probe)
    POST /turn          {"id", "input", "work_seconds"} -> starts a turn; idempotent on id
    GET  /turn/<id>     the turn, plus instance_id and turn_count
    GET  /state         everything the agent remembers

Standard library only, so the image needs no pip install.
"""

import json
import os
import secrets
import signal
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_lock = threading.Lock()
_instance_id = ""  # set on the first turn, never at startup; see module docstring
_turns: dict[str, dict] = {}
_order: list[str] = []


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def log(msg: str, **fields) -> None:
    """One JSON object per line on stdout; Substrate tags each line with the actor's name."""
    print(json.dumps({"time": _now(), "msg": msg, **fields}), flush=True)


def start_turn(turn_id: str, text: str, work_seconds: int) -> tuple[dict, bool]:
    """Returns (turn, created). Posting a known id returns the existing turn:
    the caller is a Temporal activity, which may retry."""
    global _instance_id
    with _lock:
        if turn_id in _turns:
            return dict(_turns[turn_id]), False
        if not _instance_id:
            _instance_id = secrets.token_hex(6)
            log("instance identity created", instance_id=_instance_id)
        turn = {
            "id": turn_id,
            "input": text,
            "output": "",
            "status": "running",
            "work_seconds": work_seconds,
            "progress": 0,
            "seq": len(_order) + 1,
            "started_at": _now(),
        }
        _turns[turn_id] = turn
        _order.append(turn_id)
        snapshot = dict(turn)
    log("turn started", turn_id=turn_id, seq=snapshot["seq"], work_seconds=work_seconds)
    threading.Thread(target=_work, args=(turn,), daemon=True).start()
    return snapshot, True


def _work(turn: dict) -> None:
    """Stands in for the agent loop: one second of 'thinking' per unit of work."""
    for i in range(1, turn["work_seconds"] + 1):
        time.sleep(1)
        with _lock:
            turn["progress"] = i
        log("turn working", turn_id=turn["id"], progress=i, of=turn["work_seconds"])
    with _lock:
        turn["status"] = "done"
        turn["output"] = f"turn {turn['seq']} handled by instance {_instance_id}: {turn['input']}"
        turn["finished_at"] = _now()
    log("turn finished", turn_id=turn["id"])


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive; every response sets Content-Length

    def log_message(self, *_):  # the wakeup probe polls every millisecond; stay quiet
        pass

    def _send(self, code: int, body) -> None:
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain" if isinstance(body, str) else "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/readyz":
            return self._send(200, "ok\n")
        if self.path == "/state":
            with _lock:
                return self._send(200, {
                    "instance_id": _instance_id,
                    "turn_count": len(_order),
                    "turns": [dict(_turns[i]) for i in _order],
                })
        if self.path.startswith("/turn/"):
            with _lock:
                turn = _turns.get(self.path.removeprefix("/turn/"))
                if turn is not None:
                    return self._send(200, {**turn, "instance_id": _instance_id, "turn_count": len(_order)})
            return self._send(404, "unknown turn\n")
        self._send(404, "not found\n")

    def do_POST(self) -> None:
        if self.path != "/turn":
            return self._send(404, "not found\n")
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            turn_id, text = req["id"], str(req.get("input", ""))
            work_seconds = int(req.get("work_seconds", 0))
            if not isinstance(turn_id, str) or not turn_id or not 0 <= work_seconds <= 3600:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return self._send(400, "body must be JSON with a non-empty id and work_seconds in 0..3600\n")
        turn, created = start_turn(turn_id, text, work_seconds)
        self._send(202 if created else 200, turn)


def main() -> None:
    # Substrate sends SIGTERM when the sandbox host running this actor is going
    # away. A process that has exited cannot be suspended, so log and keep
    # running; the orchestrator is responsible for suspending us.
    signal.signal(signal.SIGTERM, lambda *_: log("SIGTERM received; staying alive so the actor can be suspended"))

    port = int(os.environ.get("AGENT_PORT", "80"))
    server = ThreadingHTTPServer(("", port), Handler)
    server.daemon_threads = True
    log("agent starting", port=port)
    server.serve_forever()


if __name__ == "__main__":
    main()

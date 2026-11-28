"""Runs any command-line tool as an agent, for tools with no API of their own.

    python -m platform_agent.wrap -- my-tool --flag

Each message runs the command once. The message goes to its standard input
(text as-is, anything else as JSON) and its standard output is the answer. A
non-zero exit fails that ask and leaves the agent running.

Because the tool is started fresh for each message, it keeps nothing in memory
between them. A tool that needs memory should write to disk or be an agent of
its own.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

from .server import Agent


def main() -> None:
    if "--" not in sys.argv or not sys.argv[sys.argv.index("--") + 1:]:
        sys.exit("usage: python -m platform_agent.wrap -- <command> [args...]")
    command = sys.argv[sys.argv.index("--") + 1:]
    timeout = float(os.environ.get("AGENT_COMMAND_TIMEOUT", "3600"))

    agent = Agent()

    @agent.on_message
    def handle(message, ctx):
        text = message if isinstance(message, str) else json.dumps(message)
        done = subprocess.run(command, input=text, capture_output=True, text=True, timeout=timeout)
        if done.returncode != 0:
            raise RuntimeError(f"{command[0]} exited {done.returncode}: {done.stderr.strip()[-500:]}")
        return done.stdout.strip()

    agent.serve()


if __name__ == "__main__":
    main()

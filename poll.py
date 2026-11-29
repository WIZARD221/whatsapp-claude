#!/usr/bin/env python3
"""Inbox poller for the backend chosen at setup. Thin dispatcher: forwards every flag to
poll_whatsapp.py (backend "macapp": the WhatsApp Mac app's database) or poll_bridge.py
(backend "bridge": the whatsmeow linked device in bridge/). Same flags, same JSON, same exit codes.

  poll.py                    poll every 10 s until a new message appears, print it
  poll.py --init | --ack | --once | --recent N | --interval S
  poll.py --backend          print the chosen backend and exit

The choice lives in state/config.json ({"backend": "macapp" | "bridge"}), written by setup.py.
Without that file: bridge if state/bridge/whatsmeow.db exists, else macapp on macOS, else bridge.
Standard library only; runs with any Python 3.9+ (python3, python, or `uv run poll.py`).
"""
import json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "state", "config.json")
BACKENDS = {"macapp": "poll_whatsapp.py", "bridge": "poll_bridge.py"}


def read_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def backend():
    """The configured backend, or a sensible guess when setup.py has not run yet."""
    b = os.environ.get("INBOX_BACKEND") or read_config().get("backend")
    if b in BACKENDS:
        return b
    if os.path.exists(os.path.join(HERE, "state", "bridge", "whatsmeow.db")):
        return "bridge"
    return "macapp" if sys.platform == "darwin" else "bridge"


def main():
    if sys.argv[1:] == ["--backend"]:
        print(json.dumps({"backend": backend(), "config": CONFIG if os.path.exists(CONFIG) else None}))
        return
    target = os.path.join(HERE, BACKENDS[backend()])
    try:
        sys.exit(subprocess.call([sys.executable, target, *sys.argv[1:]], cwd=HERE))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()

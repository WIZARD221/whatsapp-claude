#!/usr/bin/env python3
"""Send a reply to the group, or react to a message in it, with the backend chosen at setup.
Thin dispatcher around send_bridge.py; for the "macapp" backend there is no send command
(replies and reactions go through WhatsApp Web in Chrome, as CLAUDE.md describes).

  send.py "line 1
  line 2"                          send a (multi-line) text; WhatsApp *bold* and ```mono``` work
  send.py --file reply.txt         send the file's content
  echo text | send.py --stdin      send stdin
  send.py --react <message id> 👀   react (👀 👂 ⏳ ✅); "" removes the reaction
                                   (names work too: eyes, ear, hourglass, check, none)
  send.py --health                 backend status (bridge: /health; macapp: app and database checks)
  send.py --backend                print the chosen backend

Prints JSON. Exit 0 ok, 1 backend error, 2 bridge not running, 3 macapp (use Chrome instead).
Verify a send with: python3 poll.py --recent 1  (the reply must be the newest message).
Standard library only; runs with any Python 3.9+ (python3, python, or `uv run send.py`).
"""
import json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "state", "config.json")
MACAPP_DB = os.path.expanduser("~/Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite")


def read_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def backend():
    b = os.environ.get("INBOX_BACKEND") or read_config().get("backend")
    if b in ("macapp", "bridge"):
        return b
    if os.path.exists(os.path.join(HERE, "state", "bridge", "whatsmeow.db")):
        return "bridge"
    return "macapp" if sys.platform == "darwin" else "bridge"


def macapp_health():
    """No API to ask; report what the Chrome path needs: the Mac app running and its database readable."""
    running = subprocess.run(["pgrep", "-f", "WhatsApp.app/Contents/MacOS/WhatsApp"], capture_output=True).returncode == 0
    out = {"backend": "macapp", "whatsapp_app_running": running, "database": os.path.exists(MACAPP_DB),
           "send_path": "WhatsApp Web in Chrome (Claude in Chrome), see CLAUDE.md"}
    print(json.dumps(out))
    sys.exit(0 if running and out["database"] else 1)


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        sys.exit(__doc__)
    b = backend()
    if args == ["--backend"]:
        print(json.dumps({"backend": b})); return
    if b == "bridge":
        try:
            sys.exit(subprocess.call([sys.executable, os.path.join(HERE, "send_bridge.py"), *args], cwd=HERE))
        except KeyboardInterrupt:
            sys.exit(130)
    if args[0] == "--health":
        macapp_health()
    what = "reaction" if args[0] == "--react" else "message"
    print(json.dumps({
        "error": "macapp_backend",
        "detail": f"The macapp backend has no send command: post the {what} through WhatsApp Web in Chrome "
                  "with Claude in Chrome, exactly as CLAUDE.md describes (search box → the Claude group → compose box; "
                  "reactions with react_snippet.js).",
        "hint": "Run `python3 setup.py --backend bridge` to switch to the bridge, which can send from the command line.",
    }, ensure_ascii=False))
    sys.exit(3)


if __name__ == "__main__":
    main()

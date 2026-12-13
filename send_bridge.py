#!/usr/bin/env python3
"""Send to the group, or react to a message in it, through the whatsmeow bridge (bridge/).
Replaces typing into WhatsApp Web in Chrome. The bridge only ever talks to the configured group.
Normally run through the dispatcher: python3 send.py …

Usage:
  send_bridge.py "line 1
  line 2"                               send a (multi-line) text; WhatsApp formatting (*bold*, ```mono```) works
  send_bridge.py --file reply.txt       send the file's content
  echo "text" | send_bridge.py --stdin  send stdin
  send_bridge.py --react <message id> 👀   react (👀 👂 ⏳ ✅); an empty emoji "" removes the reaction
                                        the names eyes, ear, hourglass, check, none work too
  send_bridge.py --health               bridge status
Windows PowerShell 5.1 mangles emoji in arguments: there, send with --file and a UTF-8 file, and react by name.
Prints JSON. Exit 0 on success, 1 on a bridge error, 2 when the bridge is not running.
After sending, verify with: python3 poll.py --recent 1  (the reply must be the newest message).
"""
import json, os, sys, urllib.error, urllib.request

API = os.environ.get("BRIDGE_API", "http://127.0.0.1:8765")
TOKEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "bridge", "api_token")
REACTIONS = {"eyes": "👀", "ear": "👂", "hourglass": "⏳", "check": "✅", "none": ""}

for stream in (sys.stdin, sys.stdout, sys.stderr):      # Windows pipes default to a legacy code page
    stream.reconfigure(encoding="utf-8")


def token():
    """The API token the bridge writes on its first run (a bridge built before it existed ignores it)."""
    if os.environ.get("BRIDGE_TOKEN"):
        return os.environ["BRIDGE_TOKEN"]
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def restart_hint():
    """The command that restarts the bridge service on this OS (see bridge/install_service.py)."""
    if sys.platform == "darwin":
        return "launchctl kickstart -k gui/$UID/com.claude-inbox.bridge"
    if sys.platform == "win32":
        return 'schtasks /run /tn "Claude inbox bridge"'
    return "systemctl --user restart claude-inbox-bridge"


def call(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"X-Bridge-Token": token()}
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e)
        except Exception:
            detail = {"error": str(e)}
        print(json.dumps(detail, ensure_ascii=False)); sys.exit(1)
    except (urllib.error.URLError, OSError) as e:
        print(json.dumps({"error": "bridge_not_running", "detail": str(e), "hint": restart_hint()}))
        sys.exit(2)


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        sys.exit(__doc__)
    if args[0] == "--health":
        out = call("/health")
    elif args[0] == "--react":
        if len(args) < 3:
            sys.exit("usage: send_bridge.py --react <message id> <emoji>")
        out = call("/react", {"id": args[1], "emoji": REACTIONS.get(args[2], args[2])})
    else:
        if args[0] == "--file":
            with open(args[1], encoding="utf-8-sig") as f:      # PowerShell adds a BOM
                text = f.read()
        elif args[0] == "--stdin":
            text = sys.stdin.read()
        else:
            text = " ".join(args)
        text = text.rstrip("\n")
        if not text.strip():
            sys.exit("nothing to send")
        out = call("/send", {"text": text})
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()

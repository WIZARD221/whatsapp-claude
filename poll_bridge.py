#!/usr/bin/env python3
"""Bridge backend of the inbox poller. Same command line and the same JSON output as
poll_whatsapp.py, but it reads the local inbox that the whatsmeow bridge (bridge/) keeps,
so the WhatsApp Mac app and Chrome are not needed; this is the only backend on Windows and Linux.
No network, no model usage while idle. Normally run through the dispatcher: python3 poll.py …

Usage:
  poll_bridge.py --init            mark everything currently in the group as seen
  poll_bridge.py                   poll every 10s until new messages appear, print them
  poll_bridge.py --once            check once and exit (code 0 new msgs, 3 none)
  poll_bridge.py --ack             mark all current messages as seen (after handling)
  poll_bridge.py --recent N        print the last N messages (debug / send verification)
Exit codes: 0 new messages printed, 2 inbox unreadable (for 2 minutes, when polling) or bridge never paired,
3 nothing new (--once).

The state file (seen ids) is shared with poll_whatsapp.py: both backends key on the same
WhatsApp message ids, so switching between them never re-delivers a handled task.
"""
import argparse, json, os, sqlite3, subprocess, sys, time, urllib.request
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from reminders import due_reminders

for stream in (sys.stdout, sys.stderr):                 # Windows pipes default to a legacy code page
    stream.reconfigure(encoding="utf-8")

BOT_MARK = "🤖"
HERE = os.path.dirname(os.path.abspath(__file__))
INBOX = os.path.join(HERE, "state", "bridge", "inbox.db")
STATE = os.path.join(HERE, "state", "poll_state.json")
API = os.environ.get("BRIDGE_API", "http://127.0.0.1:8765")


def restart_command():
    """How the bridge service is kicked on this OS (installed by bridge/install_service.py)."""
    if sys.platform == "darwin":
        return ["launchctl", "kickstart", "-k", "gui/%d/com.claude-inbox.bridge" % os.getuid()]
    if sys.platform == "win32":
        return ["schtasks", "/run", "/tn", "Claude inbox bridge"]
    return ["systemctl", "--user", "restart", "claude-inbox-bridge"]


TYPE_CODES = {"text": 0, "image": 1, "video": 2, "audio": 3, "contact": 4, "location": 5,
              "document": 8, "gif": 11, "sticker": 15, "reaction": -1}
NOT_TASKS = {"reaction"}
GIVE_UP_AFTER = 120      # seconds the inbox may stay unreadable while polling (a bridge restart takes about 15)


def connect():
    return sqlite3.connect(f"file:{INBOX}?mode=ro", uri=True, timeout=5)


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"seen": [], "last_date": 0}


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def health():
    """The bridge's /health, or None when it is not running."""
    try:
        with urllib.request.urlopen(API + "/health", timeout=3) as r:
            return json.load(r)
    except Exception:
        return None


def ensure_bridge_running(st, misses):
    """Messages only reach the inbox while the bridge process runs. If it is down on two consecutive
    polls, ask the OS service manager to restart it (launchd / Task Scheduler / systemd, when installed
    with bridge/install_service.py) and record it, like the Mac-app watchdog in poll_whatsapp.py does."""
    if health() is not None:
        return 0
    misses += 1
    if misses >= 2:
        subprocess.run(restart_command(), capture_output=True)
        st.setdefault("relaunched", []).append(datetime.now().astimezone().isoformat(timespec="seconds"))
        st["relaunched"] = st["relaunched"][-20:]
        save_state(st)
        print(json.dumps({"warn": "bridge_restarted", "at": st["relaunched"][-1]}), file=sys.stderr, flush=True)
        return 0
    return misses


def meta(con, key, default=None):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def fetch(con):
    gjid = meta(con, "group_jid")
    if not gjid:
        raise RuntimeError("the bridge has not resolved the group yet (is it running and paired?)")
    others = meta(con, "others") or []
    rows = con.execute("""SELECT rowid, id, sender, from_me, ts, type, text, media_path, media_mime,
                                 media_seconds, media_bytes, media_title, quoted_id
                          FROM messages WHERE chat=? ORDER BY ts ASC, rowid ASC""", (gjid,)).fetchall()
    msgs = []
    for pk, mid, sender, from_me, ts, typ, text, mpath, mmime, msec, mbytes, mtitle, quoted in rows:
        msgs.append({
            "pk": pk, "id": mid, "from_me": bool(from_me), "from_jid": sender,
            "type": typ, "type_code": TYPE_CODES.get(typ, 99),
            "ts": ts, "time": datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds"),
            "text": text or "", "media_path": mpath, "media_seconds": msec, "media_bytes": mbytes,
            "media_title": mtitle, "media_mime": mmime, "quoted_id": quoted,
        })
    return gjid, others, msgs


def is_task(m):
    return m["type"] not in NOT_TASKS and not m["text"].startswith(BOT_MARK)


def has_later_bot_reply(m, msgs):
    head = " ".join(m["text"].split()[:3])
    for o in msgs:
        if o["ts"] > m["ts"] and o["text"].startswith(BOT_MARK + " Re:") and head and head in o["text"]:
            return True
    return False


def new_messages(st, msgs):
    seen = set(st["seen"])
    return [m for m in msgs if m["id"] not in seen and m["ts"] > st.get("last_date", 0) - 86400 and is_task(m)]


def mark_all_seen(st, msgs):
    st["seen"] = [m["id"] for m in msgs][-2000:]
    st["last_date"] = max([m["ts"] for m in msgs] + [st.get("last_date", 0)])
    save_state(st)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--ack", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--recent", type=int, default=0)
    ap.add_argument("--interval", type=float, default=10)
    a = ap.parse_args()

    if not os.path.exists(INBOX):
        print(json.dumps({"error": "inbox_missing", "path": INBOX, "hint": "build and start the bridge once (see bridge/README.md) and pair it"})); sys.exit(2)
    st = load_state()
    misses = 0
    polling = not (a.recent or a.init or a.ack or a.once)
    unreadable_since = None
    while True:
        if polling:
            misses = ensure_bridge_running(st, misses)
        try:
            con = connect()
            gjid, others, msgs = fetch(con)
            con.close()
            unreadable_since = None
        except (sqlite3.Error, RuntimeError) as e:
            # SQLite cannot open the inbox read-only between a clean stop of the bridge and its next start
            unreadable_since = unreadable_since or time.monotonic()
            if polling and time.monotonic() - unreadable_since < GIVE_UP_AFTER:
                time.sleep(a.interval)
                continue
            print(json.dumps({"error": "query_failed", "detail": str(e)})); sys.exit(2)

        if a.recent:
            print(json.dumps(msgs[-a.recent:], ensure_ascii=False, indent=1)); return
        if a.init or a.ack:
            mark_all_seen(st, msgs)
            print(json.dumps({"ok": "ack" if a.ack else "init", "seen": len(st["seen"]), "group": gjid, "other_members": others}))
            return

        new = new_messages(st, msgs)
        due = [] if a.once else due_reminders()
        if due and not new and not others:
            print(json.dumps({"group": gjid, "other_members": others, "new": [], "reminders": due}, ensure_ascii=False, indent=1))
            sys.exit(0)
        if new or others:
            for m in new:
                m["already_answered"] = has_later_bot_reply(m, msgs)
            out = {"group": gjid, "other_members": others, "new": new, "backend": "bridge"}
            if st.get("relaunched"):
                out["relaunched"] = st["relaunched"][-3:]
            if due:
                out["reminders"] = due
            print(json.dumps(out, ensure_ascii=False, indent=1))
            st["seen"] = (st["seen"] + [m["id"] for m in new])[-2000:]
            st["last_date"] = max([m["ts"] for m in new] + [st.get("last_date", 0)])
            save_state(st)
            sys.exit(0)
        if a.once:
            sys.exit(3)
        time.sleep(a.interval)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Build the bridge and keep it running in the background on this machine. Idempotent; standard
library only (Python 3.9+). Pair FIRST by running the bridge once in a terminal (QR code or
-pair-phone), then run this.

  python3 bridge/install_service.py            build, install the service, start it, check /health
  python3 bridge/install_service.py --remove   stop and remove the service (the session store is kept)
  python3 bridge/install_service.py --build    only build bridge/bridge (bridge.exe on Windows)
On Windows run it from a terminal opened as administrator: Task Scheduler asks for that.
A new build replaces the old one only if this machine lets it run (Windows Smart App Control can block it).
  python3 bridge/install_service.py --status   is it installed, is it answering
  GROUP="My group" python3 bridge/install_service.py   mirror a group with another name

Per OS:
  macOS    launchd user agent  ~/Library/LaunchAgents/com.claude-inbox.bridge.plist (RunAtLoad + KeepAlive)
  Windows  Task Scheduler task "Claude inbox bridge" (runs at logon, minimised console; a small
           bridge\\run_bridge.cmd restarts the process if it exits and appends to the log)
  Linux    systemd user unit  ~/.config/systemd/user/claude-inbox-bridge.service (Restart=always)
Log: state/bridge/bridge.log. Session: state/bridge/whatsmeow.db (delete it to pair again).
"""
import json, os, shutil, sqlite3, subprocess, sys, time, urllib.request

BRIDGE_DIR = os.path.dirname(os.path.abspath(__file__))
HERE = os.path.dirname(BRIDGE_DIR)                       # the project folder
STATE = os.path.join(HERE, "state", "bridge")
GROUP = os.environ.get("GROUP", "Claude")
LISTEN = "127.0.0.1:8765"
API = "http://" + LISTEN
LABEL = "com.claude-inbox.bridge"                        # launchd
TASK = "Claude inbox bridge"                             # Windows Task Scheduler
UNIT = "claude-inbox-bridge"                             # systemd --user
EXE = os.path.join(BRIDGE_DIR, "bridge.exe" if sys.platform == "win32" else "bridge")
PLIST = os.path.expanduser("~/Library/LaunchAgents/%s.plist" % LABEL)
UNIT_FILE = os.path.expanduser("~/.config/systemd/user/%s.service" % UNIT)
RUN_CMD = os.path.join(BRIDGE_DIR, "run_bridge.cmd")


def restart_command():
    """The command the pollers use to kick the service when /health stops answering."""
    if sys.platform == "darwin":
        return ["launchctl", "kickstart", "-k", "gui/%d/%s" % (os.getuid(), LABEL)]
    if sys.platform == "win32":
        return ["schtasks", "/run", "/tn", TASK]
    return ["systemctl", "--user", "restart", UNIT]


def health():
    try:
        with urllib.request.urlopen(API + "/health", timeout=3) as r:
            return json.load(r)
    except Exception:
        return None


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def find_go():
    """Go, also when it was installed a moment ago and this terminal's PATH does not have it yet."""
    extra = [os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Go", "bin"), "/opt/homebrew/bin", "/usr/local/go/bin"]
    return shutil.which("go") or shutil.which("go", path=os.pathsep.join(extra))


def runs(exe):
    """Does this machine let the program start? Smart App Control on Windows 11 blocks unsigned programs it does not know."""
    try:
        return subprocess.run([exe, "-h"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def build():
    """Build next to the current binary and swap it in only when the new one starts, so an update that the
    machine blocks never takes a working bridge down. Returns True when EXE is the new build."""
    go = find_go()
    if not go:
        if os.path.exists(EXE):
            print("Go is missing; keeping the existing", os.path.relpath(EXE, HERE))
            return False
        sys.exit("Go is missing. Install it from https://go.dev/dl (macOS: brew install go; Windows: winget install GoLang.Go).")
    print("building", os.path.relpath(EXE, HERE))
    new = os.path.join(BRIDGE_DIR, "bridge.new.exe" if sys.platform == "win32" else "bridge.new")
    # no paths and no git revision in the binary: the same source and Go version give the same file everywhere
    r = subprocess.run([go, "build", "-trimpath", "-buildvcs=false", "-o", new, "."], cwd=BRIDGE_DIR)
    if r.returncode:
        sys.exit("go build failed")
    if not runs(new):
        os.remove(new)
        if os.path.exists(EXE):
            print("WARNING: this machine does not let the new build start (on Windows 11 usually Smart App Control).\n"
                  "Keeping the existing %s, which lacks the fixes in the new source." % os.path.relpath(EXE, HERE))
            return False
        sys.exit("The bridge was built, but this machine does not let it start. On Windows 11 that is usually Smart App Control\n"
                 "(Windows Security > App & browser control), which has no exceptions for single programs. See bridge/README.md.")
    if sys.platform == "win32" and os.path.exists(EXE):
        run(["taskkill", "/f", "/im", "bridge.exe"])       # a running program cannot be replaced; its wrapper starts it again
        time.sleep(1)
    os.replace(new, EXE)
    return True


def paired():
    """Is a phone linked? The session file alone does not say so: the bridge creates it before the pairing."""
    db = os.path.join(STATE, "whatsmeow.db")
    if not os.path.exists(db):
        return False
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db.replace(os.sep, "/"), uri=True, timeout=5)
        try:
            return con.execute("select count(*) from whatsmeow_device").fetchone()[0] > 0
        finally:
            con.close()
    except sqlite3.Error:
        return False


def is_admin():
    if sys.platform != "win32":
        return True
    import ctypes
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def pairing_hint():
    exe = os.path.relpath(EXE, HERE)
    return ("Not paired yet. Run the bridge once in a terminal and scan the QR code with the phone\n"
            "(or add -pair-phone <country code><number> for an 8-letter code), then run the installer again:\n"
            "    cd bridge && %s%s" % ("" if sys.platform == "win32" else "./", os.path.basename(exe)))


# ---------- macOS ----------

def install_darwin():
    tpl = open(os.path.join(BRIDGE_DIR, "com.claude-inbox.bridge.plist.template"), encoding="utf-8").read()
    os.makedirs(os.path.dirname(PLIST), exist_ok=True)
    with open(PLIST, "w", encoding="utf-8") as f:
        f.write(tpl.replace("__HERE__", HERE).replace("__GROUP__", GROUP))
    domain = "gui/%d" % os.getuid()
    run(["launchctl", "bootout", "%s/%s" % (domain, LABEL)])
    r = run(["launchctl", "bootstrap", domain, PLIST])
    if r.returncode:
        sys.exit("launchctl bootstrap failed: " + (r.stderr or r.stdout).strip())


def remove_darwin():
    run(["launchctl", "bootout", "gui/%d/%s" % (os.getuid(), LABEL)])
    if os.path.exists(PLIST):
        os.remove(PLIST)


def status_darwin():
    return os.path.exists(PLIST)


# ---------- Windows ----------

def write_run_cmd():
    """A wrapper the scheduled task starts: skip if the API already answers (so `schtasks /run` is a safe
    'make sure it runs'), otherwise loop the bridge forever (KeepAlive) and append everything to the log."""
    log = os.path.join(STATE, "bridge.log")
    body = "\r\n".join([
        "@echo off",
        "rem generated by install_service.py; the scheduled task \"%s\" runs this at logon" % TASK,
        'cd /d "%~dp0"',
        'curl -fs %s/health >nul 2>&1 && exit /b 0' % API,
        ":loop",
        '"%s" -group "%s" -state "%s" -listen %s >> "%s" 2>&1' % (EXE, GROUP, STATE, LISTEN, log),
        "timeout /t 10 /nobreak >nul",
        "goto loop",
        "",
    ])
    with open(RUN_CMD, "w", encoding="utf-8", newline="") as f:
        f.write(body)


def install_win32():
    write_run_cmd()
    # /tr is limited to 261 characters, hence the wrapper file; `start /min` keeps the console out of the way.
    tr = 'cmd /c start "" /min "%s"' % RUN_CMD
    r = run(["schtasks", "/create", "/f", "/tn", TASK, "/sc", "onlogon", "/rl", "limited", "/tr", tr])
    if r.returncode:
        sys.exit("schtasks /create failed: %s\nIf it says access is denied, run this from a terminal opened as administrator." % (r.stderr or r.stdout).strip())
    run(["schtasks", "/run", "/tn", TASK])


def remove_win32():
    run(["schtasks", "/end", "/tn", TASK])
    run(["schtasks", "/delete", "/f", "/tn", TASK])
    run(["taskkill", "/f", "/im", "bridge.exe"])
    if os.path.exists(RUN_CMD):
        os.remove(RUN_CMD)


def status_win32():
    return run(["schtasks", "/query", "/tn", TASK]).returncode == 0


# ---------- Linux ----------

def install_linux():
    os.makedirs(os.path.dirname(UNIT_FILE), exist_ok=True)
    os.makedirs(STATE, exist_ok=True)
    log = os.path.join(STATE, "bridge.log")
    unit = "\n".join([
        "[Unit]",
        "Description=Claude inbox bridge (WhatsApp linked device for the Claude task inbox)",
        "After=network-online.target",
        "",
        "[Service]",
        "WorkingDirectory=%s" % BRIDGE_DIR,
        "ExecStart=%s -group %s -state %s -listen %s" % (EXE, json.dumps(GROUP), STATE, LISTEN),
        "Restart=always",
        "RestartSec=10",
        "StandardOutput=append:%s" % log,
        "StandardError=append:%s" % log,
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ])
    with open(UNIT_FILE, "w", encoding="utf-8") as f:
        f.write(unit)
    run(["systemctl", "--user", "daemon-reload"])
    r = run(["systemctl", "--user", "enable", "--now", UNIT])
    if r.returncode:
        sys.exit("systemctl --user enable failed: " + (r.stderr or r.stdout).strip())
    run(["systemctl", "--user", "restart", UNIT])
    print("tip: `loginctl enable-linger %s` keeps user services running when you are not logged in" % os.environ.get("USER", "$USER"))


def remove_linux():
    run(["systemctl", "--user", "disable", "--now", UNIT])
    if os.path.exists(UNIT_FILE):
        os.remove(UNIT_FILE)
    run(["systemctl", "--user", "daemon-reload"])


def status_linux():
    return os.path.exists(UNIT_FILE)


OS = {"darwin": (install_darwin, remove_darwin, status_darwin),
      "win32": (install_win32, remove_win32, status_win32)}.get(sys.platform, (install_linux, remove_linux, status_linux))


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    install, remove, installed = OS
    if arg in ("-h", "--help"):
        sys.exit(__doc__)
    if arg == "--remove":
        remove()
        print("service removed (the session store in state/bridge is kept)")
        return
    if arg == "--status":
        print(json.dumps({"installed": installed(), "paired": paired(), "built": os.path.exists(EXE),
                          "health": health(), "restart": " ".join(restart_command())}, ensure_ascii=False))
        return
    if arg == "--build":
        build()
        return
    if arg:
        sys.exit("unknown option %s\n%s" % (arg, __doc__))
    if not is_admin():
        sys.exit("Windows needs administrator rights to add a logon task. Open a terminal as administrator\n"
                 "(right-click > Run as administrator), go to this folder and run the same command again.")
    if not installed() and health():
        sys.exit("A bridge started by hand is still running and holds port %s. Stop it (Ctrl-C in its terminal, after it\n"
                 "said \"Linked\"), then run this again." % LISTEN.split(":")[1])
    build()
    if not paired():
        sys.exit(pairing_hint())
    os.makedirs(STATE, exist_ok=True)
    install()
    for _ in range(10):
        time.sleep(1)
        h = health()
        if h:
            print("service running:", json.dumps(h, ensure_ascii=False))
            return
    print("service installed but /health is not answering yet; see", os.path.join(STATE, "bridge.log"))


if __name__ == "__main__":
    main()

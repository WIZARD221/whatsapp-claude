#!/usr/bin/env python3
"""One-shot setup for the Claude WhatsApp inbox, on macOS, Windows or Linux. Idempotent: run it again
any time. Does every step a machine can do and prints the short list of what still needs a person.
Standard library only; needs any Python 3.9+ to start (it creates its own Python 3.12 environment).

  python3 setup.py                              install, download the model, write permissions, baseline, self-test
  python3 setup.py --backend macapp|bridge      choose the backend (asked interactively when omitted on macOS;
                                                Windows and Linux have only the bridge)
  python3 setup.py --accept-bridge-risk         accept the bridge warning without being asked (CI / Claude runs it)
  python3 setup.py --no-voice                   skip the 1.5 GB voice model (remembered; --voice turns it back on)
  python3 setup.py --name Dana                  also personalise CLAUDE.md (replaces "Yair")
  python3 setup.py --check                      only report status, change nothing
  (on Windows: `python setup.py …`, or `.\\setup.ps1`; on macOS/Linux `./setup.sh` does the same)

Backends (the choice is kept in state/config.json and read by poll.py / send.py):
  macapp  macOS only. Reads the WhatsApp Mac app's database, replies through WhatsApp Web in Chrome.
          Official apps only. Needs the WhatsApp Mac app, Chrome and the Claude in Chrome extension.
  bridge  macOS, Windows, Linux. A small Go program (bridge/) that is a linked device of your account,
          mirrors only the Claude group and sends replies itself. No Chrome, no WhatsApp desktop app.
          Unofficial client: read the warning this script prints before choosing it.
"""
import argparse, json, os, platform, shutil, subprocess, sys, time, urllib.request
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
IS_MAC, IS_WIN = sys.platform == "darwin", sys.platform == "win32"
OS_NAME = {"darwin": "macOS", "win32": "Windows"}.get(sys.platform, "Linux")
MODEL_REPO = "ivrit-ai/whisper-large-v3-turbo-ct2"
MODEL_DIR = os.path.join("models", "ivrit-whisper-large-v3-turbo-ct2")
CONFIG = os.path.join("state", "config.json")
VENV_PY = os.path.join(".venv", "Scripts", "python.exe") if IS_WIN else os.path.join(".venv", "bin", "python")
WA_DB = os.environ.get("INBOX_MACAPP_DB") or os.path.expanduser("~/Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite")
BRIDGE_EXE = os.path.join("bridge", "bridge.exe" if IS_WIN else "bridge")
BRIDGE_SESSION = os.path.join("state", "bridge", "whatsmeow.db")
BRIDGE_API = "http://127.0.0.1:8765"
PY = "python" if IS_WIN else "python3"           # how the user runs the stdlib scripts on this OS

BRIDGE_WARNING = """\
⚠️  The bridge uses whatsmeow, an unofficial WhatsApp client. That is outside WhatsApp's terms of
    service and carries a risk of your account being blocked. The risk is low when the bridge is used
    only as described here: sending messages to yourself, in a group where you are the only member,
    never to other people. The macapp backend has no such risk (official apps only)."""

TODO = []        # things only a person can do
CHECK = False

if IS_WIN:
    os.system("")                                  # enables ANSI colours in the Windows console
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def ok(msg):   print("  \033[32m✔\033[0m " + msg)
def warn(msg): print("  \033[33m•\033[0m " + msg)
def todo(msg): print("  \033[31m✗\033[0m " + msg); TODO.append(msg)
def head(msg): print("== " + msg)


def run(cmd, quiet=True, **kw):
    """Run a command unless --check; returns True when it ran and succeeded."""
    if CHECK:
        warn("would run: " + (cmd if isinstance(cmd, str) else " ".join(cmd)))
        return False
    r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=quiet, text=True, **kw)
    if r.returncode and quiet:
        warn("failed: %s\n    %s" % (cmd if isinstance(cmd, str) else " ".join(cmd), (r.stderr or r.stdout or "").strip()[-400:]))
    return r.returncode == 0


def load_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    if CHECK:
        return
    os.makedirs("state", exist_ok=True)
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1, ensure_ascii=False)


def health():
    try:
        with urllib.request.urlopen(BRIDGE_API + "/health", timeout=3) as r:
            return json.load(r)
    except Exception:
        return None


def which(*names):
    extra = [os.path.expanduser("~/.local/bin"), os.path.expanduser("~/.cargo/bin"), "/opt/homebrew/bin", "/usr/local/go/bin",
             os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Go", "bin")]
    os.environ["PATH"] = os.pathsep.join(extra + [os.environ.get("PATH", "")])
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


# ---------- backend choice ----------

def choose_backend(args, cfg):
    requested = args.backend or cfg.get("backend")
    if not IS_MAC:
        if requested == "macapp":
            sys.exit("The macapp backend works only on macOS: the WhatsApp Windows app encrypts its databases,\n"
                     "and there is no Linux app. On %s the bridge is the only backend: python setup.py --backend bridge" % OS_NAME)
        if not requested:
            warn("on %s the bridge is the only backend" % OS_NAME)
        requested = "bridge"
    if not requested:
        print()
        print("  Choose a backend:")
        print("    macapp  official apps only: the WhatsApp Mac app + WhatsApp Web in Chrome. macOS only.")
        print("            Fragile when the app is closed or Chrome is busy, but nothing unofficial touches your account.")
        print("    bridge  a linked device of its own (bridge/, Go). No Chrome, no WhatsApp app, downloads media itself,")
        print("            uses one of the account's 4 linked-device slots. Works on macOS, Windows, Linux.")
        print(BRIDGE_WARNING)
        if CHECK or not sys.stdin.isatty():
            warn("no backend chosen yet (state/config.json); assuming macapp. Pass --backend macapp|bridge to choose.")
            return "macapp", cfg
        while requested not in ("macapp", "bridge"):
            requested = input("  Backend [macapp/bridge]: ").strip().lower()
    if requested == "bridge" and not (args.accept_bridge_risk or cfg.get("bridge_risk_accepted")):
        print()
        print(BRIDGE_WARNING)
        if CHECK:
            warn("the bridge warning above has not been accepted yet; the real run asks for `yes` (or pass --accept-bridge-risk)")
        elif not sys.stdin.isatty():
            sys.exit("\nNot a terminal: to continue with the bridge, run again with --accept-bridge-risk after reading the warning.")
        else:
            ans = input("  Type yes to continue with the bridge, anything else to stop: ").strip().lower()
            if ans != "yes":
                sys.exit("Stopped. Run `python3 setup.py --backend macapp` for the official-apps backend (macOS).")
        cfg["bridge_risk_accepted"] = date.today().isoformat()
    cfg["backend"] = requested
    return requested, cfg


# ---------- steps ----------

def step_machine():
    head("1. Machine")
    ok("%s %s, %s, Python %s" % (OS_NAME, platform.mac_ver()[0] if IS_MAC else platform.release(), platform.machine(), platform.python_version()))
    if sys.version_info < (3, 9):
        sys.exit("Python 3.9 or newer is needed to run setup.py")


def step_apps(backend):
    head("2. Apps")
    if IS_MAC:
        if os.path.isdir("/Applications/Claude.app"): ok("Claude desktop app installed")
        else: todo("Install the Claude desktop app (claude.ai/download) and sign in.")
    elif which("claude"):
        ok("Claude Code found on PATH")
    else:
        warn("could not confirm the Claude desktop app; install it from claude.ai/download if you have not")
    if backend == "macapp":
        if os.path.isdir("/Applications/WhatsApp.app"): ok("WhatsApp Mac app installed")
        else: todo("Install WhatsApp from the Mac App Store, open it and link it to your phone (scan the QR code).")
        if os.path.isdir("/Applications/Google Chrome.app"): ok("Google Chrome installed")
        else: todo("Install Google Chrome (Claude replies through WhatsApp Web in Chrome).")
    else:
        go = which("go")
        if go:
            ver = subprocess.run([go, "version"], capture_output=True, text=True).stdout.strip()
            ok(ver or "Go installed")
        else:
            hint = {"macOS": "brew install go", "Windows": "winget install GoLang.Go"}.get(OS_NAME, "https://go.dev/dl")
            todo("Install Go (%s), then run setup again; the bridge is a Go program." % hint)
        if os.path.exists(BRIDGE_EXE):
            ok("bridge binary built (%s)" % BRIDGE_EXE)
        elif go:
            warn("building %s" % BRIDGE_EXE)
            if run([go, "build", "-o", os.path.basename(BRIDGE_EXE), "."], cwd="bridge"):
                ok("bridge built")


def step_whatsapp_macapp():
    head("3. WhatsApp database")
    import sqlite3
    if not os.path.exists(WA_DB):
        todo("WhatsApp's database is missing: open WhatsApp on this Mac and link it to your phone, then run setup again.")
        return
    try:
        con = sqlite3.connect("file:%s?mode=ro" % WA_DB, uri=True, timeout=5)
        n = con.execute("select count(*) from ZWACHATSESSION where ZPARTNERNAME='Claude' and ZSESSIONTYPE=1").fetchone()[0]
        members = con.execute("select count(*) from ZWAGROUPMEMBER m join ZWACHATSESSION s on m.ZCHATSESSION=s.Z_PK "
                              "where s.ZPARTNERNAME='Claude' and s.ZSESSIONTYPE=1 and m.ZISACTIVE=1").fetchone()[0]
        con.close()
    except sqlite3.Error:
        todo("The WhatsApp database cannot be read. System Settings → Privacy & Security → Full Disk Access → "
             "add the Claude app (and Terminal), then run setup again.")
        return
    ok("database readable (read-only)")
    if n >= 1:
        ok('group "Claude" exists')
        warn("active members in the group (yourself included): %s. It must be only you." % members)
    else:
        todo('Create a WhatsApp group named exactly "Claude" with only you in it (on the phone: new group, add one contact, '
             "create, then remove them). Post one message in it.")
    running = subprocess.run(["pgrep", "-f", "WhatsApp.app/Contents/MacOS/WhatsApp"], capture_output=True).returncode == 0
    if running: ok("WhatsApp app is running")
    else:
        warn("WhatsApp app is not running; starting it in the background")
        run(["open", "-g", "-a", "WhatsApp"])


def step_bridge():
    head("3. Bridge (linked device)")
    if not os.path.exists(BRIDGE_SESSION):
        exe = ("" if IS_WIN else "./") + os.path.basename(BRIDGE_EXE)
        todo("Pair the bridge once: in a terminal run `cd bridge` then `%s` and scan the QR code with the phone "
             "(WhatsApp → Settings → Linked devices → Link a device), or `%s -pair-phone <country code><number>` for an 8-letter "
             "code. Stop it with Ctrl-C after \"Linked\", then run `%s bridge/install_service.py` so it starts at login." % (exe, exe, PY))
        return
    ok("bridge paired (state/bridge/whatsmeow.db)")
    h = health()
    if h is None:
        todo("The bridge is not running. Install it as a background service: `%s bridge/install_service.py` "
             "(macOS launchd / Windows Task Scheduler / Linux systemd), or start it by hand from the bridge folder." % PY)
        return
    if h.get("needs_pairing"):
        todo("The phone unlinked the bridge: delete state/bridge/whatsmeow.db and pair again (see bridge/README.md).")
    elif h.get("group_name"):
        ok('bridge running, mirrors group "%s"' % h["group_name"])
        if h.get("others"):
            todo("The group has other members (%s). It must be only you." % ", ".join(h["others"]))
    else:
        warn("bridge running but the group is not resolved yet (first connection can take a minute); see state/bridge/bridge.log")
    sys.path.insert(0, "bridge")
    try:
        import install_service
        if install_service.OS[2]():
            ok("background service installed (restart: %s)" % " ".join(install_service.restart_command()))
        else:
            warn("the bridge runs but is not installed as a service; `%s bridge/install_service.py` makes it survive logins and crashes" % PY)
    except Exception as e:
        warn("could not check the service: %s" % e)


def step_python():
    head("4. Python environment")
    uv = which("uv")
    if not uv:
        if IS_WIN:
            run('powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"')
        elif which("brew"):
            run(["brew", "install", "uv"])
        else:
            warn("installing uv (astral.sh)")
            run("curl -LsSf https://astral.sh/uv/install.sh | sh")
        uv = which("uv")
        if not uv:
            todo("Install uv (https://docs.astral.sh/uv/getting-started/installation/) and run setup again.")
            return None
    if os.path.exists(VENV_PY):
        ver = subprocess.run([VENV_PY, "--version"], capture_output=True, text=True).stdout.strip()
        ok("virtualenv exists (%s)" % ver)
    elif run([uv, "venv", "--python", "3.12", ".venv"]):
        ok("virtualenv created (Python 3.12)")
    if not os.path.exists(VENV_PY):
        return uv
    if subprocess.run([VENV_PY, "-c", "import faster_whisper, av, cryptography, huggingface_hub"], capture_output=True).returncode == 0:
        ok("python packages present")
    else:
        warn("installing faster-whisper, av, cryptography, huggingface_hub")
        if run([uv, "pip", "install", "--python", VENV_PY, "-q", "faster-whisper", "av<16", "cryptography", "huggingface_hub"]):
            ok("packages installed")
    return uv


def step_model(cfg, args):
    head("5. Whisper model (Hebrew-tuned, ~1.5 GB)")
    if args.no_voice:
        cfg["voice"] = False
    elif args.voice:
        cfg["voice"] = True
    elif "voice" not in cfg:
        cfg["voice"] = not os.path.exists(os.path.join("state", ".no_voice"))   # older setups
    if not cfg["voice"]:
        warn("voice notes are off (--no-voice); Claude will ask for voice-note tasks as text. `setup.py --voice` turns them on")
    elif os.path.exists(os.path.join(MODEL_DIR, "model.bin")):
        ok("model present")
    elif not os.path.exists(VENV_PY):
        warn("model download skipped: no Python environment yet")
    else:
        warn("downloading %s (a few minutes)" % MODEL_REPO)
        code = "from huggingface_hub import snapshot_download; snapshot_download(%r, local_dir=%r)" % (MODEL_REPO, MODEL_DIR)
        if run([VENV_PY, "-c", code], quiet=False):
            ok("model downloaded")


def allowlist(backend):
    common = ["Bash(python3 poll.py*)", "Bash(python3 send.py*)", "Bash(python poll.py*)", "Bash(python send.py*)",
              "Bash(uv run poll.py*)", "Bash(uv run send.py*)",
              "Bash(uv run fetch_voice.py*)", "Bash(uv run fetch_media.py*)", "Bash(uv run transcribe.py*)",
              "Bash(python3 pending.py*)", "Bash(python3 reminders.py*)", "Bash(python pending.py*)", "Bash(python reminders.py*)",
              "Bash(python3 setup.py*)", "Bash(python setup.py*)", "Bash(./setup.sh*)", "Bash(sqlite3 *)"]
    if backend == "macapp":
        return common + ["Bash(python3 poll_whatsapp.py*)", "mcp__claude-in-chrome__*"]
    return common + ["Bash(python3 poll_bridge.py*)", "Bash(python3 send_bridge.py*)", "Bash(python poll_bridge.py*)",
                     "Bash(python send_bridge.py*)", "Bash(python3 bridge/install_service.py*)", "Bash(python bridge/install_service.py*)"]


def step_state(backend, args):
    head("6. Project state and permissions")
    if not CHECK:
        for d in ("state/audio", "state/media", ".claude"):
            os.makedirs(d, exist_ok=True)
    settings = os.path.join(".claude", "settings.json")
    if os.path.exists(settings):
        if "poll.py" in open(settings, encoding="utf-8").read():
            ok(".claude/settings.json already allows the inbox commands")
        else:
            warn(".claude/settings.json exists but has no inbox allowlist; add the entries from `setup.py --print-allowlist` to permissions.allow")
    elif CHECK:
        warn("would write .claude/settings.json (allowlist for the %s backend)" % backend)
    else:
        with open(settings, "w", encoding="utf-8") as f:
            json.dump({"permissions": {"allow": allowlist(backend)}}, f, indent=1)
        ok("wrote .claude/settings.json (no permission prompts for the inbox commands)")
    if args.name:
        if CHECK:
            warn("would personalise CLAUDE.md")
        else:
            text = open("CLAUDE.md", encoding="utf-8").read()
            if not os.path.exists("CLAUDE.md.orig"):
                shutil.copy("CLAUDE.md", "CLAUDE.md.orig")
            with open("CLAUDE.md", "w", encoding="utf-8") as f:
                f.write(text.replace("Yair", args.name))
            ok("CLAUDE.md personalised (original kept as CLAUDE.md.orig); read it once and delete rules that are not yours")
    source = WA_DB if backend == "macapp" else os.path.join("state", "bridge", "inbox.db")
    if os.path.exists(os.path.join("state", "poll_state.json")):
        ok("poller state exists (kept)")
    elif os.path.exists(source):
        if run([sys.executable, "poll.py", "--init"]):
            ok("poller baselined: old messages in the group will not be re-answered")
    else:
        warn("poller not baselined yet (no messages to read); setup does it once the %s is there" % ("database" if backend == "macapp" else "bridge inbox"))


def step_selftest(backend, cfg):
    head("7. Self-test")
    if CHECK:
        warn("skipped (--check)")
        return
    if cfg.get("voice") and os.path.exists(os.path.join(MODEL_DIR, "model.bin")) and os.path.exists(VENV_PY):
        code = r'''
import wave, struct, subprocess, json, os, sys
p = os.path.join("state", "selftest.wav")
with wave.open(p, "w") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
    w.writeframes(struct.pack("<" + "h" * 16000, *([0] * 16000)))
out = subprocess.run([sys.executable, "transcribe.py", p], capture_output=True, text=True)
os.remove(p)
json.loads(out.stdout.strip().splitlines()[-1])
'''
        r = subprocess.run([VENV_PY, "-c", code], capture_output=True, text=True)
        with open(os.path.join("state", "selftest.log"), "w", encoding="utf-8") as f:
            f.write(r.stdout + r.stderr)
        if r.returncode == 0: ok("transcriber loads the model and runs")
        else: warn("transcriber self-test failed, see state/selftest.log")
    source = WA_DB if backend == "macapp" else os.path.join("state", "bridge", "inbox.db")
    if os.path.exists(source):
        rc = subprocess.run([sys.executable, "poll.py", "--once"], capture_output=True).returncode
        if rc in (0, 3): ok("poller reads the group (%s backend)" % backend)
        else: warn("poller exit code %s" % rc)
    if backend == "bridge" and health():
        ok("send.py --health reaches the bridge")


def finish(backend):
    print()
    print("== Still needs a person (cannot be done from a script)")
    if backend == "macapp":
        TODO.append('Sign in to web.whatsapp.com in Chrome (scan the QR code with your phone) and install the "Claude in Chrome" '
                    'extension; the first time Claude opens web.whatsapp.com choose "Always allow" for the site. Keep the WhatsApp Mac app running.')
    else:
        TODO.append('On the phone, WhatsApp → Settings → Linked devices should list "Claude inbox bridge". Linked devices are capped '
                    "at 4; the bridge uses one slot.")
    TODO.append("In the Claude app: open this folder in the Code tab, set the session to auto mode, and turn on the connectors you want "
                "(Gmail, Calendar, Drive) — each is one OAuth sign-in.")
    if IS_MAC:
        TODO.append("Keep the Mac awake with the lid open (Claude asks for keep-awake itself when the inbox starts).")
    elif IS_WIN:
        TODO.append("Keep the PC awake: in an administrator terminal `powercfg /change standby-timeout-ac 0` and "
                    "`powercfg /change hibernate-timeout-ac 0` (or Settings → System → Power → Screen and sleep → Never).")
    else:
        TODO.append("Keep the machine awake (disable automatic suspend in the power settings), and if it has no desktop login, "
                    "`loginctl enable-linger $USER` so the user service runs without you logged in.")
    TODO.append("If Claude is not already running the inbox, send this line in the Code tab:   Set up and start the WhatsApp inbox (see CLAUDE.md)")
    for i, t in enumerate(TODO, 1):
        print("  %d. %s" % (i, t))
    print()


def main():
    global CHECK
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--backend", choices=["macapp", "bridge"])
    ap.add_argument("--accept-bridge-risk", action="store_true")
    ap.add_argument("--no-voice", action="store_true")
    ap.add_argument("--voice", action="store_true")
    ap.add_argument("--name")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--print-allowlist", action="store_true")
    ap.add_argument("-h", "--help", action="store_true")
    args = ap.parse_args()
    if args.help:
        sys.exit(__doc__)
    CHECK = args.check
    cfg = load_config()
    if args.print_allowlist:
        print(json.dumps({"permissions": {"allow": allowlist(args.backend or cfg.get("backend") or "macapp")}}, indent=1))
        return
    backend, cfg = choose_backend(args, cfg)
    print()
    step_machine()
    step_apps(backend)
    if backend == "macapp":
        step_whatsapp_macapp()
    else:
        step_bridge()
    step_python()
    step_model(cfg, args)
    save_config(cfg)
    if not CHECK:
        ok("backend: %s (state/config.json)" % backend)
    step_state(backend, args)
    step_selftest(backend, cfg)
    finish(backend)


if __name__ == "__main__":
    main()

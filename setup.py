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
  python3 setup.py --own-email you@example.com  your own address: mail to it needs no yes (repeat for more than one)
  python3 setup.py --check                      only report status, change nothing
  (on Windows: `python setup.py …`, or `.\\setup.ps1`; on macOS/Linux `./setup.sh` does the same)

The setup also registers guard.py, the prompt-injection guard, as hooks in .claude/settings.json. In a settings file
that already exists it adds only the missing hooks and keeps the old file as settings.json.before-guard.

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
TORCH_REPO = "ivrit-ai/whisper-large-v3-turbo"                              # the same model for the fallback engine
TORCH_DIR = os.path.join("models", "ivrit-whisper-large-v3-turbo-hf")
CONFIG = os.path.join("state", "config.json")
VENV_PY = os.path.join(".venv", "Scripts", "python.exe") if IS_WIN else os.path.join(".venv", "bin", "python")
WA_DB = os.environ.get("INBOX_MACAPP_DB") or os.path.expanduser("~/Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite")
BRIDGE_EXE = os.path.join("bridge", "bridge.exe" if IS_WIN else "bridge")
BRIDGE_SESSION = os.path.join("state", "bridge", "whatsmeow.db")
BRIDGE_API = "http://127.0.0.1:8765"
PY = "python" if IS_WIN else "python3"           # how the user runs the stdlib scripts on this OS
ADMIN = " in a terminal opened as administrator" if IS_WIN else ""          # Task Scheduler wants it for a logon task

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
    try:
        r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=quiet, text=True, encoding="utf-8", errors="replace", **kw)
    except OSError as e:                             # missing, or blocked by the system (Smart App Control on Windows 11)
        warn("cannot start %s: %s" % (cmd if isinstance(cmd, str) else cmd[0], e))
        return False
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
            try:
                ans = input("  Type yes to continue with the bridge, anything else to stop: ").strip().lower()
            except EOFError:                         # Windows reports NUL as a terminal
                sys.exit("\nNo input: run again with --accept-bridge-risk after reading the warning.")
            if ans != "yes":
                sys.exit("Stopped. Run `python3 setup.py --backend macapp` for the official-apps backend (macOS).")
    if requested == "bridge" and not cfg.get("bridge_risk_accepted"):
        cfg["bridge_risk_accepted"] = date.today().isoformat()       # accepted just now, by the flag or by typing yes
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
            if run([sys.executable, os.path.join("bridge", "install_service.py"), "--build"]):
                ok("bridge built (%s)" % BRIDGE_EXE)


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
    sys.path.insert(0, "bridge")
    import install_service
    h = health()
    if not install_service.paired():
        if h:
            todo("The bridge is running but no phone is linked to it yet. Finish the pairing in its terminal (QR code or 8-letter "
                 "code). If it was linked before, the phone removed it: stop it, delete state/bridge/whatsmeow.db and pair again.")
            return
        exe = ("" if IS_WIN else "./") + os.path.basename(BRIDGE_EXE)
        todo("Pair the bridge once: in a terminal run `cd bridge` then `%s` and scan the QR code with the phone "
             "(WhatsApp → Settings → Linked devices → Link a device), or `%s -pair-phone <country code><number>` for an 8-letter "
             "code. Stop it with Ctrl-C after \"Linked\" (while it runs, the background service cannot start), then run "
             "`%s bridge/install_service.py`%s so it starts at login." % (exe, exe, PY, ADMIN))
        return
    ok("bridge paired (state/bridge/whatsmeow.db)")
    if h is None:
        todo("The bridge is not running. Install it as a background service: `%s bridge/install_service.py`%s "
             "(macOS launchd / Windows Task Scheduler / Linux systemd), or start it by hand from the bridge folder." % (PY, ADMIN))
        return
    if h.get("needs_pairing"):
        todo("The phone unlinked the bridge: delete state/bridge/whatsmeow.db and pair again (see bridge/README.md).")
    elif h.get("group_name"):
        ok('bridge running, mirrors group "%s"' % h["group_name"])
        if h.get("others"):
            todo("The group has other members (%s). It must be only you." % ", ".join(h["others"]))
    else:
        warn("bridge running but the group is not resolved yet (first connection can take a minute); see state/bridge/bridge.log")
    try:
        if install_service.OS[2]():
            ok("background service installed (restart: %s)" % " ".join(install_service.restart_command()))
        else:
            warn("the bridge runs but is not installed as a service; stop it, then `%s bridge/install_service.py`%s makes it survive logins and crashes" % (PY, ADMIN))
    except Exception as e:
        warn("could not check the service: %s" % e)


def venv_version():
    """The version the environment's Python reports, or None when it is missing, broken or blocked."""
    try:
        r = subprocess.run([VENV_PY, "--version"], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None
    except OSError:
        return None


def make_venv(uv):
    """uv's own Python 3.12 first. When that fails or the system blocks it (uv's Python is not signed, so Smart App
    Control can refuse it), an environment from the Python that runs this script."""
    tries = [("uv's Python 3.12", [uv, "venv", "--clear", "--python", "3.12", ".venv"]),
             ("this Python %s" % platform.python_version(), [sys.executable, "-m", "venv", "--clear", ".venv"])]
    for name, cmd in tries:
        if run(cmd) and venv_version():
            ok("virtualenv created (%s)" % name)
            return True
        if not CHECK:
            warn("no working environment from %s" % name)
    if not CHECK:
        todo("No working Python environment. Install Python 3.12 from python.org (Windows: winget install Python.Python.3.12), "
             "open a new terminal and run setup again.")
    return False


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
    ver = venv_version()
    if ver:
        ok("virtualenv exists (%s)" % ver)
    else:
        if os.path.exists(".venv"):
            warn("the virtualenv does not start; creating it again")
        if not make_venv(uv):
            return uv
    # looked up, not imported: a DLL the system blocks must not look like a missing package
    probe = "import sys, importlib.util as u; sys.exit(any(u.find_spec(m) is None for m in ('faster_whisper', 'av', 'cryptography', 'huggingface_hub')))"
    if subprocess.run([VENV_PY, "-c", probe], capture_output=True).returncode == 0:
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
    elif not venv_version():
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


def guard_hooks():
    """guard.py as Claude Code hooks. Exec form (args), so a folder name with spaces needs no quoting on any OS."""
    def hook(mode, **extra):
        return dict({"type": "command", "command": PY, "args": ["${CLAUDE_PROJECT_DIR}/guard.py", mode], "timeout": 20}, **extra)
    after = "Bash|PowerShell|Read|Grep|WebFetch|WebSearch|mcp__.*"
    return {"PreToolUse": [{"matcher": "Bash|PowerShell|Monitor|Read|Grep|Glob|Edit|Write|NotebookEdit|mcp__.*",
                            "hooks": [hook("pre", onFailure="block")]}],          # a guard that can't run blocks, it doesn't wave through
            "PostToolUse": [{"matcher": after, "hooks": [hook("post")]}],
            "PostToolUseFailure": [{"matcher": after, "hooks": [hook("post")]}]}


def has_guard(entries):
    return any("guard.py" in json.dumps(h) for e in entries or [] for h in e.get("hooks", []))


def add_guard(path):
    """Add the missing guard hooks to an existing settings file; everything else in it stays."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        hooks = data.get("hooks") or {}
        missing = {event: entries for event, entries in guard_hooks().items() if not has_guard(hooks.get(event))}
    except (ValueError, AttributeError, TypeError) as e:
        todo("%s can't be read as settings (%s), so the prompt-injection guard is OFF. Fix the file and run setup again" % (path, e))
        return
    if not missing:
        ok("prompt-injection guard is on (guard.py)")
    elif CHECK:
        warn("prompt-injection guard is off; setup would add it to .claude/settings.json")
    else:
        if not os.path.exists(path + ".before-guard"):
            shutil.copy(path, path + ".before-guard")
        data["hooks"] = dict(hooks, **{event: (hooks.get(event) or []) + entries for event, entries in missing.items()})
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(path + ".tmp", path)
        ok("prompt-injection guard added to .claude/settings.json (it starts with the next session in this folder)")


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
        add_guard(settings)
    elif CHECK:
        warn("would write .claude/settings.json (allowlist for the %s backend, and the prompt-injection guard)" % backend)
    else:
        with open(settings, "w", encoding="utf-8") as f:
            json.dump({"permissions": {"allow": allowlist(backend)}, "hooks": guard_hooks()}, f, indent=1)
        ok("wrote .claude/settings.json (no permission prompts for the inbox commands; prompt-injection guard on)")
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


def try_transcriber(engine):
    """Run transcribe.py on a second of silence. Returns None when it works, else the last line of its error."""
    import wave
    wav = os.path.join("state", "selftest.wav")
    with wave.open(wav, "w") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(bytes(2 * 16000))
    r = subprocess.run([VENV_PY, "transcribe.py", wav, "--engine", engine], capture_output=True, text=True, encoding="utf-8", errors="replace")
    os.remove(wav)
    with open(os.path.join("state", "selftest.log"), "a", encoding="utf-8") as f:
        f.write("== engine %s, exit code %s\n%s%s\n" % (engine, r.returncode, r.stdout, r.stderr))
    try:
        json.loads(r.stdout.strip().splitlines()[-1])
        return None
    except (IndexError, ValueError):
        return ((r.stderr or r.stdout).strip().splitlines() or ["no output, exit code %s" % r.returncode])[-1]


def ct2_loads():
    return subprocess.run([VENV_PY, "-c", "import faster_whisper"], capture_output=True).returncode == 0


def voice_selftest(uv):
    open(os.path.join("state", "selftest.log"), "w").close()
    error = try_transcriber("ct2")
    if error is None:
        ok("transcriber loads the model and runs")
        return
    warn("transcriber self-test failed: %s (all of it in state/selftest.log)" % error)
    if ct2_loads():
        return                                       # the library is fine, so another engine is not the cure
    warn("faster-whisper does not load on this machine%s; using the slower PyTorch engine instead (about 3.5 GB to download)"
         % (" (Smart App Control on Windows 11 can block its DLL)" if IS_WIN else ""))
    cpu = [] if IS_MAC else ["--index", "https://download.pytorch.org/whl/cpu"]
    if uv and run([uv, "pip", "install", "--python", VENV_PY, "-q", "torch"] + cpu) and \
            run([uv, "pip", "install", "--python", VENV_PY, "-q", "transformers", "numpy", "av<16"]):
        ok("PyTorch and transformers installed")
    code = "from huggingface_hub import snapshot_download; snapshot_download(%r, local_dir=%r, allow_patterns=['*.json', '*.txt', '*.safetensors'])" % (TORCH_REPO, TORCH_DIR)
    if not run([VENV_PY, "-c", code], quiet=False):
        return
    error = try_transcriber("torch")
    if error is None: ok("the PyTorch engine works; transcribe.py picks it by itself")
    else: warn("the PyTorch engine failed too: %s. Voice notes will not work; send tasks as text" % error)


def step_selftest(backend, cfg, uv):
    head("7. Self-test")
    if CHECK:
        warn("skipped (--check)")
        return
    if cfg.get("voice") and os.path.exists(os.path.join(MODEL_DIR, "model.bin")) and venv_version():
        voice_selftest(uv)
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
    ap.add_argument("--own-email", action="append", default=[], metavar="ADDRESS")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--print-allowlist", action="store_true")
    ap.add_argument("-h", "--help", action="store_true")
    args = ap.parse_args()
    if args.help:
        sys.exit(__doc__)
    CHECK = args.check
    cfg = load_config()
    if args.print_allowlist:
        print(json.dumps({"permissions": {"allow": allowlist(args.backend or cfg.get("backend") or "macapp")}, "hooks": guard_hooks()}, indent=1))
        return
    backend, cfg = choose_backend(args, cfg)
    print()
    step_machine()
    step_apps(backend)
    if backend == "macapp":
        step_whatsapp_macapp()
    else:
        step_bridge()
    uv = step_python()
    step_model(cfg, args)
    if args.own_email:
        cfg["own_emails"] = sorted({e.strip().lower() for e in cfg.get("own_emails", []) + args.own_email})
    save_config(cfg)
    if not CHECK:
        ok("backend: %s (state/config.json)" % backend)
    step_state(backend, args)
    step_selftest(backend, cfg, uv)
    finish(backend)


if __name__ == "__main__":
    main()

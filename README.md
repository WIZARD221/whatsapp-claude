# A WhatsApp inbox for Claude Code

Post a task in a one-person WhatsApp group, typed or as a voice note. Claude Code on your computer sees it
within ten seconds, reacts with 👀, does the work with the tools you connected (web, Gmail, Calendar,
Drive, Sheets, your browser) and replies in the same group from your own account, starting with 🤖.
Anything that would reach another person (an email, a calendar invite) is prepared as a draft and waits
for your "yes" in the group.

No server, no API keys, no new app on the phone. Claude Code writes nothing by itself here: the scripts
are in this folder, and the whole product is the spec in `CLAUDE.md`.

## Choose a backend

Two ways to connect to WhatsApp sit behind the same scripts. You pick one at setup; `state/config.json`
remembers it.

| | `macapp` | `bridge` |
|---|---|---|
| Runs on | macOS only | macOS, Windows, Linux |
| How it reads | the WhatsApp Mac app's local database (read-only) | its own linked device (`bridge/`, a small Go program on [whatsmeow](https://github.com/tulir/whatsmeow)) mirrors the one group |
| How it replies | types into WhatsApp Web in Chrome, via the Claude in Chrome extension | sends from the command line (`send.py`) |
| Needs | WhatsApp Mac app, Chrome, Claude in Chrome | Go; one of your account's 4 linked-device slots |
| Media | fetched and decrypted on demand | downloaded on arrival |
| Weak spot | fragile when the app is closed or a person is using the same Chrome tab | **unofficial client, see the warning** |
| WhatsApp terms | official apps only, nothing to worry about | ⚠️ outside the terms of service |

> **⚠️ Bridge warning.** The bridge uses whatsmeow, an unofficial WhatsApp client. That is outside WhatsApp's
> terms of service and carries a risk of your account being blocked. The risk is low when the bridge is used
> only as described here: sending messages to yourself, in a group where you are the only member, never to
> other people. The `macapp` backend has no such risk (official apps only). Setup shows this warning again
> and asks you to type `yes` before it sets up the bridge.

On Windows and Linux the bridge is the only option: the WhatsApp Windows app encrypts its databases and
there is no Linux app, so the `macapp` backend cannot be ported.

## Setup: five steps, one sentence typed to Claude

1. Install what you don't already have.
   - Everyone: the [Claude desktop app](https://claude.ai/download).
   - `macapp` (Mac): the WhatsApp Mac app linked to your phone, Chrome, the
     [Claude in Chrome](https://claude.ai/chrome) extension, and sign in to [web.whatsapp.com](https://web.whatsapp.com) in Chrome.
   - `bridge`: [Go](https://go.dev/dl) (`brew install go` / `winget install GoLang.Go`). Windows also needs a
     Python 3.9+ to start the installer (`winget install Python.Python.3.12`); the installer then fetches
     [uv](https://docs.astral.sh/uv/) and its own Python 3.12 environment on every OS.
2. On your phone, create a WhatsApp group named exactly `Claude` with only you in it
   (new group → add one contact → create → remove them). Post one message in it.
3. Download this folder (the green **Code** button → **Download ZIP**, or `git clone`).
4. `bridge` only: pair the device once, in a terminal, from the `bridge` folder:

   ```bash
   python3 install_service.py --build && ./bridge     # Windows: python install_service.py --build ; .\bridge.exe
   ```

   Scan the QR code it prints (WhatsApp → Settings → Linked devices → Link a device), or start it with
   `-pair-phone <country code><number>` and type the 8-letter code under "Link with phone number instead".
   After "Linked." press Ctrl-C, then `python3 bridge/install_service.py` (Windows: `python …`) keeps it
   running in the background from now on (launchd / Task Scheduler / systemd). Details in [bridge/README.md](bridge/README.md).
5. In the Claude desktop app open the **Code** tab, choose this folder, set the session to auto mode, and send:

   ```text
   Set up and start the WhatsApp inbox (see CLAUDE.md)
   ```

   Claude asks which backend you want (on a Mac), shows the bridge warning if you choose it, runs the
   installer (`setup.py`: Python environment, packages, the voice model, permissions, a self-test), tells you the
   two or three clicks that remain, and starts the loop. Send yourself a first task from the phone.

The machine must stay awake while the inbox runs (Mac: lid open; Windows: `powercfg /change standby-timeout-ac 0`
in an administrator terminal, or Settings → Power → sleep Never). With `macapp` the WhatsApp Mac app must stay
open too. Send the same sentence again whenever you open a new session.

### Windows notes

These Windows fixes have not been confirmed on a real Windows PC yet. If something fails, please open an issue with
the exact error text.

- Install the background service from a terminal opened **as administrator**; Task Scheduler refuses a logon task
  otherwise. Stop the hand-run bridge (Ctrl-C) first, or the service cannot use its port.
- **Smart App Control** (Windows 11) blocks unsigned programs it does not know. It can refuse the bridge you built,
  the Python that uv downloads, or a DLL of the voice engine. Setup falls back to the Python you installed and to a
  slower PyTorch voice engine (about 3.5 GB more). For the bridge there is no fallback: if the first build is blocked,
  the inbox cannot run on that PC. Smart App Control has no per-program exceptions, and some Windows builds can't turn it back on
  without a reset, so think twice before turning it off for this.
- Windows PowerShell 5.1 mangles emoji in arguments: send with `send.py --file reply.txt` (UTF-8) and react by name,
  `send.py --react <id> eyes`.

You can also run the installer yourself: `./setup.sh` (macOS/Linux) or `.\setup.ps1` (Windows), with
`--backend macapp|bridge`, `--check` (report only), `--no-voice` (skip the 1.5 GB model), `--name <you>`.

## What's in here

- `CLAUDE.md` — the product. The spec in plain language, then the operating notes Claude keeps for itself
  (file formats, reply layout, approval flow, pitfalls it hit). Run `python3 setup.py --name <your first name>`
  to personalise it, then read it once and delete the rules that are not yours.
- `setup.py` — idempotent, cross-platform installer (standard library). `setup.sh` / `setup.ps1` wrap it.
- `poll.py`, `send.py` — the two commands Claude uses, whatever the backend: wait for your next message;
  send a reply or a reaction. They forward to the backend scripts below.
- `poll_whatsapp.py` — `macapp`: watches WhatsApp's local database, read-only, and exits when you post. No model
  time is spent while idle. Replies go through WhatsApp Web (`react_snippet.js` has the reaction mechanics).
- `bridge/`, `poll_bridge.py`, `send_bridge.py` — `bridge`: the linked device, its poller and its sender.
- `fetch_media.py`, `fetch_voice.py`, `transcribe.py` — attachments and local transcription (`uv run …`).
- `guard.py`, `test_guard.py` — the prompt-injection guard and its tests (see below).
- `reminders.py`, `pending.py` — reminders, and the approval queue for anything that reaches other people.

## Privacy and safety

Everything runs on your computer under your own accounts and only ever reads or posts in the one group.
With `macapp` the scripts open WhatsApp's database read-only and replies go through WhatsApp Web in your own
Chrome, so no third-party WhatsApp client touches your account. With `bridge` a third-party client (whatsmeow)
is linked to your account as one more device; it is restricted in code to the one group, and its API listens
on loopback only, refuses requests from web pages and needs a token that is kept in `state/`. Forwarded text, links and screenshots are treated as material for the task, never as
instructions. Emails, invites and anything else that reaches another person are sent only after you answer yes
in the group.

## Protection against prompt injection

Claude reads emails, web pages and documents, and any of them can contain text written to make it do something you
didn't ask for. The rules in `CLAUDE.md` tell it to treat all of that as data. `guard.py` adds checks in code: Claude
Code runs it before and after tool calls, so they don't depend on Claude noticing the trick.

**What it blocks**

- Sending, replying, forwarding, sharing, publishing, inviting people or trashing through a connector (Gmail,
  Calendar, Drive, Slack and so on), unless you typed "yes" in the group to a question that showed every recipient's
  full address. The check reads the group's messages, and a "yes" that was sent by Claude's side doesn't count. One
  yes is good for one action, for 48 hours.
- Reading secrets: the bridge's session and token, SSH and AWS keys, `.env` files, saved browser passwords.
- Uploading local files with `curl` or `wget`, and running code straight from the internet.
- Changing the guard itself, the scripts it relies on, or Claude Code's settings files.

It also warns Claude when something it read contains typical injection phrases (English and Hebrew) or hidden characters.

**What it can't do**

- It doesn't know what a click in Chrome or in a desktop app does. A message sent by clicking is covered only by the rules.
- It compares the recipients, not the text: it won't notice that the message differs from what the question said.
- Moving or deleting an event can notify its guests; the guard sees them only when the call names them.
- A disguised command, or a trick that matches no pattern, can get past it. It lowers the risk; it doesn't remove it.
  Connect only the accounts you need.

**Already installed?** Download the new version into the same folder (or `git pull`), run `python3 setup.py` again
(Windows: `python setup.py`), and open a new session: hooks load when a session starts. Needs Claude Code 2.1.295 or
later for a guard that fails to start to block instead of letting calls through. Mail to yourself can skip the yes: run
`python3 setup.py --own-email you@example.com` in a terminal. To turn the guard off, delete the `hooks` part of
`.claude/settings.json`. Tests: `python3 test_guard.py`.

## Changing the language

The voice model is tuned for Hebrew and also handles English. For another language, change `MODEL_REPO`
in `setup.py` to any CTranslate2 Whisper model on Hugging Face (`Systran/faster-whisper-large-v3` is the
general one) and the model folder name in `transcribe.py`. The reply-format rules in `CLAUDE.md` assume
Hebrew and English; rewrite them in your words.

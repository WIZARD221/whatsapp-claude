# Claude inbox bridge (the `bridge` backend)

> **⚠️ Read before using this.** The bridge uses [whatsmeow](https://github.com/tulir/whatsmeow), an
> unofficial WhatsApp client. That is outside WhatsApp's terms of service and carries a risk of your
> account being blocked. The risk is low when the bridge is used only as described here: sending
> messages to yourself, in a group where you are the only member, never to other people. The `macapp`
> backend has no such risk (official apps only), but it exists only on macOS.

A tiny WhatsApp linked device that lets the Claude WhatsApp inbox run without the WhatsApp desktop app
and without Chrome, on macOS, Windows or Linux. It shows up on the phone as "Claude inbox bridge" under
Linked devices and takes one of the account's four linked-device slots.

It mirrors **one group** into a local SQLite inbox, downloads every attachment as it arrives, and exposes
a loopback-only HTTP API for sending text and reactions to that group. Everything else in the project
keeps working unchanged: `poll_bridge.py` prints the same JSON as `poll_whatsapp.py`, media lands in the
same `state/audio` and `state/media` folders, and the transcription, reminders and approval scripts are
untouched. `poll.py` and `send.py` in the project folder pick this backend when `state/config.json`
says `"backend": "bridge"` (written by `setup.py --backend bridge`).

## Build

Pure Go (the SQLite driver is `modernc.org/sqlite`), so no C compiler is needed on any OS.

| OS | install Go | build |
|---|---|---|
| macOS | `brew install go` | `python3 bridge/install_service.py --build` |
| Windows | `winget install GoLang.Go` | `python bridge\install_service.py --build` |
| Linux | distro package or https://go.dev/dl | `python3 bridge/install_service.py --build` |

It runs `go build -trimpath -buildvcs=false` and checks that this machine lets the result start.

## Pair once

Run the bridge by hand the first time, in the `bridge` folder:

```bash
./bridge                                        # macOS / Linux; on Windows: .\bridge.exe
./bridge -pair-phone <country code><number>     # digits only, no + : prints an 8-letter code instead of a QR
```

- **QR**: on the phone open WhatsApp → Settings → Linked devices → Link a device, and scan the code
  printed in the terminal (it refreshes every ~20 s; the bridge keeps asking for new ones).
- **Code**: tap "Link with phone number instead" and type the 8 letters. One code per connection; the bridge
  renews it by itself every ~2 minutes until the phone confirms.

After "Linked." the first history sync takes up to a minute. Stop the process with Ctrl-C before you install the
service: a copy left running holds port 8765 and the service cannot start. The session is
in `state/bridge/whatsmeow.db`; delete that file to pair again.

## Run it in the background

```bash
python3 bridge/install_service.py            # build, install, start, check /health   (Windows: python …)
python3 bridge/install_service.py --status
python3 bridge/install_service.py --remove   # the session store is kept
GROUP="My group" python3 bridge/install_service.py   # mirror a group with another name
```

On Windows use a terminal opened as administrator (Task Scheduler needs it for a logon task).

The installer builds next to the current binary and swaps it in only when the new one starts. On Windows 11 Smart App
Control can block a new build; the installer then keeps the old one and says so. Builds use `-trimpath
-buildvcs=false`, so the same source and Go version give the same file on every machine.

Don't restrict the permissions of `state\bridge` to your user only: on Windows, Claude Code's sandboxed commands run
under a separate restricted identity and would lose access.

| OS | what it installs | restart by hand |
|---|---|---|
| macOS | launchd user agent `~/Library/LaunchAgents/com.claude-inbox.bridge.plist`, RunAtLoad + KeepAlive | `launchctl kickstart -k gui/$UID/com.claude-inbox.bridge` |
| Windows | Task Scheduler task "Claude inbox bridge" at logon, running `bridge\run_bridge.cmd` (a minimised console that restarts the process if it exits) | `schtasks /run /tn "Claude inbox bridge"` |
| Linux | systemd user unit `~/.config/systemd/user/claude-inbox-bridge.service`, Restart=always (`loginctl enable-linger $USER` keeps it up without a login) | `systemctl --user restart claude-inbox-bridge` |

`poll_bridge.py` runs the restart command itself when `/health` fails on two consecutive polls.
Log: `state/bridge/bridge.log`. The machine must stay awake, or the bridge must run on an always-on
machine (it needs only this folder and Go).

## Flags

| flag | default | meaning |
|---|---|---|
| `-group` | `Claude` | the group to mirror; must be the only group with that name |
| `-state` | `../state/bridge` | session store, inbox database, log |
| `-listen` | `127.0.0.1:8765` | API address; loopback only |
| `-pair-phone` | | pair with a code instead of a QR (digits, country code first, no `+`) |
| `-device-name` | `Claude inbox bridge` | name under Linked devices |
| `-mark-unread` | `true` | mark the group as unread after each text the bridge sends; `-mark-unread=false` turns it off |
| `-v` | | verbose whatsmeow logs |

## API

Every call except `/health` needs the header `X-Bridge-Token` with the content of `state/bridge/api_token`. The bridge
writes that file on its first run and `send_bridge.py` reads it. Requests that come from a web page (an `Origin` or
`Sec-Fetch-Site` header) or with a `Host` that is not loopback are refused: without this, any page open in a browser on
the machine could post to the group, and Claude would take the text as a task. After updating from a version without
the token, run `install_service.py` again; until then the old bridge keeps accepting such requests.

| call | body | result |
|---|---|---|
| `GET /health` | | `connected`, `logged_in`, `group`, `group_name`, `others`, `needs_pairing` |
| `GET /messages?limit=N` | | last N stored messages, oldest first |
| `POST /send` | `{"text": "..."}` | `{"id", "ts", "unread"}` |
| `POST /react` | `{"id": "...", "emoji": "👀"}` | `{"ok": true}`; `""` removes the reaction |

The group filter is enforced in the code: other chats are ignored on receive and refused on send.
Replies come from your own account, so WhatsApp never shows them as new. After each text the bridge therefore marks
the group as unread (a dot in the chat list, no sound or notification). `"unread": false` means the text went out but
the mark failed; the reason is in the log.
`send_bridge.py` (normally through `send.py`) wraps `/send`, `/react` and `/health`.

## Inbox schema

`messages(id, chat, sender, from_me, ts, type, text, media_path, media_mime, media_seconds, media_bytes,
media_title, quoted_id, inserted)` with `type` in text, image, video, gif, audio, document, sticker,
reaction, location, contact. `meta(key, value)` holds `group_jid`, `group_name`, `others` (participants that
are not this account), `own_users`.

## Notes

- Linked devices are capped at four per account; the bridge uses one slot.
- If the phone unlinks the device, `/health` reports `needs_pairing: true`; delete `state/bridge/whatsmeow.db`
  and pair again.
- The `LTHash` and `duplicate contacts` warnings printed at startup are harmless.

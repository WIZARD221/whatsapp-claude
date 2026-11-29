#!/bin/bash
# Kept for older notes: the installer is now bridge/install_service.py (macOS launchd, Windows Task
# Scheduler, Linux systemd). Same options: no argument installs, --remove uninstalls, GROUP=... env.
exec python3 "$(dirname "$0")/install_service.py" "$@"

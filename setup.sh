#!/bin/bash
# One-shot setup for the Claude WhatsApp inbox (macOS / Linux). All the logic is in setup.py; this is
# the shell entry point:   ./setup.sh [--backend macapp|bridge] [--accept-bridge-risk] [--no-voice] [--name X] [--check]
cd "$(dirname "$0")" || exit 1
exec python3 setup.py "$@"

#!/usr/bin/env bash
# Starts the server with AI replies, keeping utterances in server/recordings.
# Any arguments replace the defaults, e.g.  ./run.sh --ai --voice-steps 32
set -euo pipefail
cd "$(dirname "$0")"

[ -d .venv ] || { echo "No .venv yet" >&2; exit 1; }
[ -f server/.env ] || { echo "No server/.env yet" >&2; exit 1; }

if [ $# -eq 0 ]; then set -- --ai --save; fi
exec .venv/bin/python server/server.py "$@"

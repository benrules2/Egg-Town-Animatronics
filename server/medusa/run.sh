#!/usr/bin/env bash
# Starts the server with AI replies, keeping utterances in server/recordings.
# The first time, it makes .venv and installs what this machine needs, then
# asks for an API key if server/.env has none. It's ready when it prints the
# config page's URL.
# Any arguments replace the defaults, e.g.  ./run.sh --ai --voice-steps 32
set -euo pipefail
cd "$(dirname "$0")"

# Which requirements: MLX on Apple silicon, PyTorch/CUDA elsewhere.
if [ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ]; then
  reqs=requirements-mlx.txt
elif command -v nvidia-smi >/dev/null 2>&1; then
  reqs=requirements-cuda.txt
else
  echo "Medusa's voice (OmniVoice) needs an Apple silicon Mac or an NVIDIA GPU, and" >&2
  echo "this machine looks like neither (no nvidia-smi). Installing the CUDA build" >&2
  echo "anyway; expect it to be slow or not work." >&2
  reqs=requirements-cuda.txt
fi

# First run (or the requirements changed since): .venv and its packages.
stamp=.venv/.installed
want="$(cat requirements*.txt | cksum | cut -d' ' -f1) $reqs"
if [ ! -f "$stamp" ] || [ "$(cat "$stamp")" != "$want" ]; then
  if [ ! -x .venv/bin/python ]; then
    python=""
    for p in python3.12 python3.11 python3.13 python3.10 python3; do
      if command -v "$p" >/dev/null 2>&1 &&
         "$p" -c 'import sys; sys.exit(not (3, 10) <= sys.version_info[:2] <= (3, 13))' 2>/dev/null; then
        python=$p; break
      fi
    done
    if [ -z "$python" ]; then
      echo "Medusa needs Python 3.10 to 3.13 (python3 is $(python3 --version 2>&1))." >&2
      exit 1
    fi
    echo "Setting up .venv with $($python --version) and $reqs."
    echo "The first time this downloads a few GB and takes several minutes."
    "$python" -m venv .venv
  fi
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install -r "$reqs"
  echo "$want" > "$stamp"
fi

if [ $# -eq 0 ]; then set -- --ai --save; fi

# --ai needs an API key: ask now if there isn't one (Enter leaves it to the
# browser form the server shows instead).
case " $* " in
  *" --ai "*) .venv/bin/python server/keysetup.py ;;
esac

exec .venv/bin/python server/server.py "$@"

#!/usr/bin/env bash
# BuzzPlan launcher for macOS and Linux.
#
#   ./run.sh                  set up (first run only) and open the app at http://127.0.0.1:8000
#   ./run.sh --port 8080      any `serve` option: --port, --no-oscar, --no-llm, --prereqs FILE, --no-browser
#   ./run.sh test             run the test suite (no network or API key needed)
#   ./run.sh check "CS 3510" --completed CS1332    any other `python -m buzzplan` command
#
# Set PYTHON=/path/to/python3 to choose the interpreter used to create the virtual environment.
set -euo pipefail

cd "$(dirname "$0")"
VENV=".venv"
STAMP="$VENV/.buzzplan-requirements"

find_python() {
    for py in "${PYTHON:-}" python3 python; do
        [ -n "$py" ] || continue
        if command -v "$py" >/dev/null 2>&1 &&
           "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
            echo "$py"
            return 0
        fi
    done
    return 1
}

# 1. Virtual environment (created once, in .venv next to this script).
if [ ! -x "$VENV/bin/python" ]; then
    if ! PY="$(find_python)"; then
        echo "BuzzPlan needs Python 3.9 or newer. Install it from https://www.python.org/downloads/ and run ./run.sh again." >&2
        exit 1
    fi
    echo "Creating a virtual environment with $("$PY" --version 2>&1) ..."
    "$PY" -m venv "$VENV"
fi

# 2. Dependencies (installed again only when requirements.txt changes).
if [ ! -f "$STAMP" ] || ! cmp -s requirements.txt "$STAMP"; then
    echo "Installing dependencies (first run only) ..."
    "$VENV/bin/python" -m pip install --disable-pip-version-check -q --upgrade pip
    "$VENV/bin/python" -m pip install --disable-pip-version-check -q -r requirements.txt
    cp requirements.txt "$STAMP"
fi

PYBIN="$VENV/bin/python"

# 3. Run.
if [ "${1:-}" = "test" ]; then
    shift
    exec "$PYBIN" -m pytest -q "$@"
fi

if [ $# -eq 0 ] || [ "${1#-}" != "$1" ]; then
    # No command, or only options: start the web app.
    open_flag="--open"
    args=()
    for a in "$@"; do
        if [ "$a" = "--no-browser" ]; then open_flag=""; else args+=("$a"); fi
    done
    if [ ! -f .env ] && [ -z "${OPENAI_API_KEY:-}" ]; then
        echo "Note: no OpenAI key found, so the LLM features use their rule-based fallbacks (see README, 'OpenAI key')."
    fi
    exec "$PYBIN" -m buzzplan serve ${open_flag:+"$open_flag"} ${args[@]+"${args[@]}"}
fi

exec "$PYBIN" -m buzzplan "$@"

#!/usr/bin/env bash
set -euo pipefail
umask 077
unset OPENROUTER_API_KEY DEEPSEEK_API_KEY KAGGLE_KEY KAGGLE_API_TOKEN
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
PY=/usr/bin/python3.10
[[ -x "$PY" ]] || { echo "BLOCKED: Ubuntu CPython 3.10 required."; exit 2; }
"$PY" "$ROOT/verify_release.py"
"$PY" -m venv "$ROOT/runtime/venv"
"$ROOT/runtime/venv/bin/python" -m pip install -r "$ROOT/requirements-linux.txt"
"$ROOT/runtime/venv/bin/python" -c 'import numpy,pandas,scipy,sklearn; print("Runtime imports OK")'
echo "Setup complete. Dependencies only; no model API calls."

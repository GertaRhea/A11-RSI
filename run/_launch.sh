#!/usr/bin/env bash
set -euo pipefail
umask 077
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
if [[ ! -x "$ROOT/runtime/venv/bin/python" ]]; then echo 'Run bash run/setup.sh first.' >&2; exit 2; fi
"$ROOT/runtime/venv/bin/python" "$ROOT/verify_release.py"
export PYTHONPATH="$ROOT/engine${PYTHONPATH:+:$PYTHONPATH}"
exec "$ROOT/runtime/venv/bin/python" -B -m tools.launch "$@"

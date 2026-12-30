#!/usr/bin/env bash
set -euo pipefail
umask 077
unset OPENROUTER_API_KEY DEEPSEEK_API_KEY KAGGLE_KEY KAGGLE_API_TOKEN
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
exec bash "$ROOT/run/_launch.sh" check "$@"

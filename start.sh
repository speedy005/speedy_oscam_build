#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PYTHON="$ROOT/.venv/bin/python"

if [[ ! -x "$PYTHON" ]]; then
    echo "Speedy OSCam Build: installation incomplete." >&2
    echo "Please run the standalone installer first." >&2
    exit 20
fi

cd "$ROOT"

unset PYTHONPATH
unset PYTHONHOME

export PYTHONNOUSERSITE=1

exec "$PYTHON" -m app "$@"

#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"

cd "$ROOT"

unset PYTHONPATH
unset PYTHONHOME

export PYTHONNOUSERSITE=1
export PYTHONDONTWRITEBYTECODE=1

if ! command -v python3 >/dev/null 2>&1; then
    echo "Speedy OSCam Build: Python 3 fehlt." >&2
    exit 20
fi

if [[ $# -eq 0 ]]; then
    set -- --help
fi

exec python3 -B -m installer.installation_controller "$@"

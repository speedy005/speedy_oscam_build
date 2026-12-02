"""Protected standalone Build Station entry point."""

import importlib
import json
import sys
import signal
from contextlib import contextmanager

from app.core import config
from app.core.build_runtime import managed_build_runtime
from app.core.runtime_state import RuntimeRecoveryRequired
from app.core.instance_lock import (
    InstanceBusyError,
    InstanceLockError,
)



@contextmanager
def _defer_server_exit_signals():
    """Allow protected runtime cleanup after Uvicorn signal replay."""

    previous = {}
    received = []

    def defer(signum, frame):
        received.append(signum)

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.signal(signum, defer)

        yield

    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def run_server():
    """Import and run the API only while owning runtime data."""

    application = None
    bound = False

    def release_binding(runtime):
        nonlocal bound

        if bound:
            application.build_routes.unbind_runtime(runtime)
            bound = False

    with _defer_server_exit_signals():
        with managed_build_runtime(
            config,
            on_stopped=release_binding,
        ) as runtime:
            uvicorn = importlib.import_module("uvicorn")
            application = importlib.import_module("app.main")

            application.build_routes.bind_runtime(runtime)
            bound = True

            uvicorn.run(
                application.app,
                host="127.0.0.1",
                port=8765,
                workers=1,
                reload=False,
                lifespan="on",
            )



def main(argv=None):
    """Handle standalone startup and passive diagnostics."""

    # Direct Python callers retain the existing default behavior.
    args = [] if argv is None else list(argv)

    if args == ["--version"]:
        from app.core.version import APP_VERSION

        print(APP_VERSION)
        return 0

    if args == ["--diagnose"]:
        from app.core.offline_diagnostics import (
            inspect_offline_diagnostics,
        )

        result = inspect_offline_diagnostics(config)

        print(json.dumps(
            result,
            indent=2,
            sort_keys=True,
        ))

        return {
            "ready": 0,
            "recovery_required": 2,
            "busy": 3,
            "unavailable": 4,
        }.get(result["status"], 4)

    if args:
        print(
            "Usage: python -m app [--diagnose | --version]",
            file=sys.stderr,
        )
        return 64

    try:
        run_server()
    except (
        InstanceBusyError,
        InstanceLockError,
        RuntimeRecoveryRequired,
        OSError,
    ) as exc:
        print(
            f"Build Station startup refused: {exc}",
            file=sys.stderr,
        )
        return 1

    return 0

"""Lifespan-owned persistent informational update check."""

import asyncio
import threading

from copy import deepcopy
from pathlib import Path

from app.services.speedy_update_check import (
    current_update_policy,
)

from app.services.speedy_update_persistent_startup import (
    run_persistent_startup_check,
    validate_update_result,
)

from app.services.speedy_update_supervision import (
    UpdateCleanupUnresolved,
)


def _status(state):
    return {
        "service": "Speedy Update",
        "status": state,
        "update_available": False,
        "metadata_authenticated": False,
        "installation_authorized": False,
        "read_only": True,
    }


class SpeedyUpdateRuntimeStartup:
    """Own one persistent update phase per server lifespan."""

    def __init__(self, runtime):
        self._runtime = runtime
        self._task = None
        self._started = False
        self._closed = False
        self._stop = threading.Event()
        self._result = _status("not_checked")

    def status(self):
        return deepcopy(self._result)

    async def start(self):
        if self._closed:
            raise RuntimeError(
                "Update check lifecycle closed"
            )

        if self._started:
            return

        self._started = True

        if self._runtime is None:
            self._result = _status("runtime_unavailable")
            return

        try:
            policy = current_update_policy()
        except (RuntimeError, ValueError, OSError):
            self._result = _status("settings_error")
            return

        if not policy.update_check_enabled:
            self._result = _status("disabled")
            return

        self._result = _status("checking")

        self._task = asyncio.create_task(
            self._run(policy)
        )

    async def _run(self, policy):
        runner = self._runtime.runner

        try:
            result = await asyncio.to_thread(
                run_persistent_startup_check,
                policy,
                process_root=runner._process_root,
                workdir=Path(__file__).resolve().parents[2],
                admission_lock=runner._lock,
                abort_requested=self._stop.is_set,
            )

            if self._stop.is_set():
                self._result = _status("cancelled")

            elif validate_update_result(result):
                self._result = deepcopy(result)

            else:
                self._result = _status("check_failed")

        except UpdateCleanupUnresolved:
            self._result = _status("recovery_required")
            raise

        except Exception:
            self._result = _status("check_failed")

    async def close(self):
        self._closed = True
        self._stop.set()

        if self._task is not None:
            # Never cancel the thread while it owns a
            # persistent supervisor or journal.
            await asyncio.shield(self._task)

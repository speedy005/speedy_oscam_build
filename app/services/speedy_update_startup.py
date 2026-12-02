"""Lifespan-owned, cancellable informational update check."""

import asyncio
import json
import os
import sys

from copy import deepcopy
from pathlib import Path

from app.services.speedy_update_check import (
    current_update_policy,
)


CHECK_TIMEOUT = 20.0
TERMINATE_TIMEOUT = 0.5
MAX_RESULT_BYTES = 16384


def _status(state):
    return {
        "service": "Speedy Update",
        "status": state,
        "update_available": False,
        "metadata_authenticated": False,
        "installation_authorized": False,
        "read_only": True,
    }


def _worker_command(policy):
    return (
        sys.executable,
        "-E",
        "-s",
        "-B",
        "-m",
        "app.services.speedy_update_worker",
        str(os.getpid()),
        "1",
        str(policy.url_check_timeout),
        "1" if policy.native_dvbcsa_enabled else "0",
    )


def _valid_result(result):
    return (
        type(result) is dict
        and result.get("service") == "Speedy Update"
        and type(result.get("status")) is str
        and len(result["status"]) <= 128
        and type(result.get("update_available")) is bool
        and result.get("installation_authorized") is False
        and result.get("metadata_authenticated") is False
        and result.get("read_only") is True
    )


class SpeedyUpdateStartup:
    """Own and reap the read-only metadata worker."""

    def __init__(self):
        self._task = None
        self._process = None
        self._started = False
        self._closed = False
        self._stop = asyncio.Event()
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

    async def _read_result(self, process):
        data = bytearray()

        while True:
            chunk = await process.stdout.read(
                min(
                    4096,
                    MAX_RESULT_BYTES - len(data) + 1,
                )
            )

            if not chunk:
                break

            data.extend(chunk)

            if len(data) > MAX_RESULT_BYTES:
                raise ValueError(
                    "Update result exceeds limit"
                )

        if await process.wait() != 0:
            raise ValueError("Update worker failed")

        return json.loads(data)

    async def _reap(self, process):
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass

            try:
                await asyncio.wait_for(
                    process.wait(),
                    timeout=TERMINATE_TIMEOUT,
                )
            except TimeoutError:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass

        # Do not claim shutdown before actual child exit.
        if process.stdout is not None:
            while await process.stdout.read(4096):
                pass

        await process.wait()

        if process.returncode is None:
            raise RuntimeError(
                "Update worker exit not confirmed"
            )

    async def _run(self, policy):
        process = None
        reader = None
        stopper = None

        try:
            if self._stop.is_set():
                self._result = _status("cancelled")
                return

            process = await asyncio.create_subprocess_exec(
                *_worker_command(policy),
                cwd=str(
                    Path(__file__).resolve().parents[2]
                ),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                close_fds=True,
                limit=MAX_RESULT_BYTES + 4096,
            )

            self._process = process

            reader = asyncio.create_task(
                self._read_result(process)
            )

            stopper = asyncio.create_task(
                self._stop.wait()
            )

            done, _ = await asyncio.wait(
                (reader, stopper),
                timeout=CHECK_TIMEOUT,
                return_when=asyncio.FIRST_COMPLETED,
            )

            if self._stop.is_set():
                self._result = _status("cancelled")

            elif reader not in done:
                self._result = _status("timed_out")

            else:
                result = reader.result()

                if not _valid_result(result):
                    raise ValueError(
                        "Invalid update worker result"
                    )

                self._result = deepcopy(result)

        except Exception:
            self._result = _status("check_failed")

        finally:
            for task in (reader, stopper):
                if task is not None and not task.done():
                    task.cancel()

            tasks = [
                task for task in (reader, stopper)
                if task is not None
            ]

            if tasks:
                await asyncio.gather(
                    *tasks,
                    return_exceptions=True,
                )

            if process is not None:
                await self._reap(process)

            self._process = None

    async def close(self):
        self._closed = True
        self._stop.set()

        if self._task is not None:
            await asyncio.shield(self._task)

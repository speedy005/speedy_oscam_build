"""Bounded supervisor execution for post-build UPX verification."""

import os
import subprocess
import tempfile

from app.core.process_supervisor_launch import (
    supervisor_command,
)

from app.core.process_supervisor_report_v2 import (
    validate_controlled_supervisor_report,
)


class UPXCleanupUnresolved(RuntimeError):
    """Supervisor completion could not be established."""


def require_verified_completion(report_fd, process):
    """Validate cleanup evidence even after cancellation."""
    try:
        size = os.fstat(report_fd).st_size

        if not 0 < size <= 1024 * 1024:
            raise ValueError("Invalid UPX supervisor report size")

        payload = os.pread(report_fd, size, 0)

        if len(payload) != size:
            raise ValueError("Incomplete UPX supervisor report")

        result = validate_controlled_supervisor_report(
            payload,
            expected_pid=process.pid,
            supervisor_returncode=process.returncode,
        )

        if result.no_children_remaining is not True:
            raise ValueError("UPX supervisor children unresolved")

        return result

    except Exception as exc:
        raise UPXCleanupUnresolved(
            "UPX supervisor cleanup unresolved"
        ) from exc


def run_supervised_verification(
    command,
    *,
    directory_fd,
    timeout_seconds=15.0,
    abort_requested=None,
):
    """Require successful execution and verified child cleanup."""

    import time

    if abort_requested is not None and not callable(abort_requested):
        raise TypeError("Invalid UPX abort callback.")

    if abort_requested is not None and abort_requested():
        raise ValueError("UPX verification cancelled.")

    control_read, control_write = os.pipe()
    process = None

    try:
        with tempfile.TemporaryFile(mode="w+b") as report:
            report_fd = report.fileno()

            launch = supervisor_command(
                command,
                report_fd=report_fd,
                control_fd=control_read,
                timeout_seconds=timeout_seconds,
                pass_fds=(directory_fd,),
            )

            process = subprocess.Popen(
                launch,
                stdin=subprocess.DEVNULL,
                close_fds=True,
                pass_fds=(
                    report_fd,
                    control_read,
                    directory_fd,
                ),
                env={
                    "PATH": "/usr/bin:/bin",
                    "LANG": "C",
                    "LC_ALL": "C",
                },
            )

            os.close(control_read)
            control_read = None

            try:
                deadline = time.monotonic() + timeout_seconds + 10

                while True:
                    if abort_requested is not None and abort_requested():
                        raise ValueError("UPX verification cancelled.")

                    remaining = deadline - time.monotonic()

                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(
                            launch, timeout_seconds + 10
                        )

                    try:
                        process.wait(timeout=min(0.05, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
            except BaseException:
                os.close(control_write)
                control_write = None

                try:
                    process.wait(timeout=10)
                except BaseException as exc:
                    raise UPXCleanupUnresolved(
                        "UPX supervisor cleanup unresolved"
                    ) from exc

                require_verified_completion(
                    report_fd, process
                )

                raise

            result = require_verified_completion(
                report_fd, process
            )

            if abort_requested is not None and abort_requested():
                raise ValueError("UPX verification cancelled.")

            if (
                type(result.returncode) is not int
                or result.returncode != 0
                or result.no_children_remaining is not True
                or result.stop_reason is not None
                or result.reaped_children
            ):
                raise ValueError(
                    "UPX verification failed"
                )

    finally:
        if control_read is not None:
            os.close(control_read)

        if control_write is not None:
            os.close(control_write)

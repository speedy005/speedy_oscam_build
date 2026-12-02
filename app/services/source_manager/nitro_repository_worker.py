"""Internal repository worker execution primitive.

The caller must supply a trusted command and a private workdir.
Production use requires persistent supervisor ownership.

This module is not a public command execution interface.
"""

import math
import os
import subprocess
import time

from pathlib import Path

from app.services.source_manager.nitro_repository_capture import (
    collect_repository_pipes,
    RepositoryCaptureCancelled,
    RepositoryCaptureTimeout,
)

from app.services.source_manager.nitro_repository_output import (
    encode_repository_result,
)


MAX_COMMAND_SECONDS = 300.0
MAX_ARGUMENTS = 128
MAX_ARGUMENT_BYTES = 65536


class RepositoryWorkerError(RuntimeError):
    """Repository worker could not produce a valid result."""


class RepositoryWorkerCleanupError(RepositoryWorkerError):
    """Direct child cleanup could not be confirmed."""


def _validate_command(command):
    if (
        type(command) not in (list, tuple)
        or not 1 <= len(command) <= MAX_ARGUMENTS
    ):
        raise ValueError("Invalid repository command")

    total = 0

    for argument in command:
        if (
            type(argument) is not str
            or "\x00" in argument
        ):
            raise ValueError("Invalid repository argument")

        total += len(argument.encode("utf-8"))

        if total > MAX_ARGUMENT_BYTES:
            raise ValueError("Repository argument limit exceeded")

    if command[0] not in (
        "/usr/bin/git",
        "/usr/bin/svn",
    ):
        raise ValueError("Unsupported repository executable")

    return tuple(command)


def execute_repository_worker(
    command,
    *,
    workdir,
    timeout_seconds,
    abort_requested=None,
):
    """Execute a trusted repository command and encode its result.

    Nonzero repository exit codes remain normal result data.
    Collection errors never produce a successful result frame.

    Only direct child cleanup is handled here. The persistent
    supervisor must independently verify descendant cleanup.
    """

    command = _validate_command(command)

    if (
        type(timeout_seconds) not in (int, float)
        or not 0 < timeout_seconds <= MAX_COMMAND_SECONDS
        or not math.isfinite(timeout_seconds)
    ):
        raise ValueError("Invalid repository worker timeout")

    if (
        abort_requested is not None
        and not callable(abort_requested)
    ):
        raise ValueError("Invalid cancellation callback")

    workdir = Path(workdir)

    if not workdir.is_absolute() or not workdir.is_dir():
        raise ValueError("Invalid repository workdir")

    deadline = time.monotonic() + timeout_seconds

    def remaining_time():
        if (
            abort_requested is not None
            and abort_requested()
        ):
            raise RepositoryCaptureCancelled(
                "Repository worker cancelled"
            )

        remaining = deadline - time.monotonic()

        if remaining <= 0:
            raise RepositoryCaptureTimeout(
                "Repository worker timed out"
            )

        return remaining

    remaining_time()

    # Environment is supplied by the trusted worker launcher.
    # No shell and no inherited application descriptors.
    process = subprocess.Popen(
        command,
        cwd=workdir,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        close_fds=True,
        start_new_session=False,
    )

    try:
        stdout_fd = process.stdout.fileno()
        stderr_fd = process.stderr.fileno()

        os.set_blocking(stdout_fd, False)
        os.set_blocking(stderr_fd, False)

        captured = collect_repository_pipes(
            stdout_fd,
            stderr_fd,
            timeout_seconds=remaining_time(),
            abort_requested=abort_requested,
        )

        # EOF alone is not proof of process exit.
        while True:
            remaining = remaining_time()

            try:
                returncode = process.wait(
                    timeout=min(remaining, 0.05)
                )
                break

            except subprocess.TimeoutExpired:
                continue

        remaining_time()

        return encode_repository_result(
            returncode,
            captured.stdout,
            captured.stderr,
        )

    finally:
        try:
            if process.poll() is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass

            try:
                process.wait(timeout=2)

            except subprocess.TimeoutExpired as exc:
                raise RepositoryWorkerCleanupError(
                    "Repository direct child cleanup unresolved"
                ) from exc

        finally:
            process.stdout.close()
            process.stderr.close()

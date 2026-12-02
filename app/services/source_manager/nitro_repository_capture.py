"""Bounded concurrent repository pipe collection.

The caller retains process ownership, termination and reaping.
This module never starts, signals or waits for a process.
"""

import math
import os
import selectors
import stat
import time

from dataclasses import dataclass

from app.services.source_manager.nitro_repository_output import (
    MAX_STREAM_BYTES,
    MAX_TOTAL_BYTES,
)


READ_SIZE = 65536
MAX_CAPTURE_SECONDS = 300.0
POLL_SECONDS = 0.05


class RepositoryCaptureError(RuntimeError):
    """Repository output collection did not complete."""


class RepositoryCaptureLimit(RepositoryCaptureError):
    """Repository output exceeded the configured limit."""


class RepositoryCaptureCancelled(RepositoryCaptureError):
    """Repository output collection was cancelled."""


class RepositoryCaptureTimeout(RepositoryCaptureError):
    """Repository output collection exceeded its deadline."""


@dataclass(frozen=True, slots=True)
class CapturedRepositoryOutput:
    stdout: bytes
    stderr: bytes


def _validate_descriptor(fd):
    if type(fd) is not int or fd < 3:
        raise ValueError("Invalid repository pipe descriptor")

    mode = os.fstat(fd).st_mode

    if not stat.S_ISFIFO(mode):
        raise ValueError("Repository pipe required")

    if os.get_blocking(fd):
        raise ValueError("Nonblocking repository pipe required")


def collect_repository_pipes(
    stdout_fd,
    stderr_fd,
    *,
    timeout_seconds,
    abort_requested=None,
    max_stream_bytes=MAX_STREAM_BYTES,
):
    """Collect both streams until EOF, subject to strict limits.

    Descriptors must be distinct, nonblocking pipe read ends.
    The caller must provide exclusive read ownership.
    Descriptors remain owned by the caller.
    """

    _validate_descriptor(stdout_fd)
    _validate_descriptor(stderr_fd)

    if stdout_fd == stderr_fd:
        raise ValueError("Distinct repository pipes required")

    stdout_stat = os.fstat(stdout_fd)
    stderr_stat = os.fstat(stderr_fd)

    if (
        stdout_stat.st_dev,
        stdout_stat.st_ino,
    ) == (
        stderr_stat.st_dev,
        stderr_stat.st_ino,
    ):
        raise ValueError("Aliased repository pipes forbidden")

    if (
        type(timeout_seconds) not in (int, float)
        or not 0 < timeout_seconds <= MAX_CAPTURE_SECONDS
        or not math.isfinite(timeout_seconds)
    ):
        raise ValueError("Invalid repository capture timeout")

    if (
        type(max_stream_bytes) is not int
        or not 1 <= max_stream_bytes <= MAX_STREAM_BYTES
    ):
        raise ValueError("Invalid repository capture limit")

    if (
        abort_requested is not None
        and not callable(abort_requested)
    ):
        raise ValueError("Invalid repository cancellation callback")

    deadline = time.monotonic() + timeout_seconds

    buffers = {
        stdout_fd: bytearray(),
        stderr_fd: bytearray(),
    }

    total = 0

    def remaining_time():
        if (
            abort_requested is not None
            and abort_requested()
        ):
            raise RepositoryCaptureCancelled(
                "Repository output collection cancelled"
            )

        remaining = deadline - time.monotonic()

        if remaining <= 0:
            raise RepositoryCaptureTimeout(
                "Repository output collection timed out"
            )

        return remaining

    with selectors.DefaultSelector() as selector:
        selector.register(
            stdout_fd,
            selectors.EVENT_READ,
        )

        selector.register(
            stderr_fd,
            selectors.EVENT_READ,
        )

        while selector.get_map():
            remaining = remaining_time()

            events = selector.select(
                min(POLL_SECONDS, remaining)
            )

            for key, _ in events:
                remaining_time()

                fd = key.fd
                buffer = buffers[fd]

                # Read at most one byte beyond the limit.
                # Never retain an excessive result.
                read_size = min(
                    READ_SIZE,
                    max_stream_bytes - len(buffer) + 1,
                    MAX_TOTAL_BYTES - total + 1,
                )

                try:
                    chunk = os.read(fd, read_size)

                except BlockingIOError:
                    continue

                except InterruptedError:
                    continue

                if not chunk:
                    selector.unregister(fd)
                    continue

                if (
                    len(buffer) + len(chunk)
                    > max_stream_bytes
                    or total + len(chunk)
                    > MAX_TOTAL_BYTES
                ):
                    raise RepositoryCaptureLimit(
                        "Repository output limit exceeded"
                    )

                buffer.extend(chunk)
                total += len(chunk)

        remaining_time()

    return CapturedRepositoryOutput(
        stdout=bytes(buffers[stdout_fd]),
        stderr=bytes(buffers[stderr_fd]),
    )

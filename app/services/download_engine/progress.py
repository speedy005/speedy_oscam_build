"""Independent download progress tracking."""

import math
import time

from dataclasses import dataclass

from .streaming import MAX_STREAM_BYTES


class DownloadProgressError(ValueError):
    pass


@dataclass(frozen=True)
class ProgressSnapshot:
    total_bytes: int
    downloaded_bytes: int
    percent: float
    elapsed_seconds: float
    bytes_per_second: float
    remaining_seconds: float | None
    transfer_complete: bool


class DownloadProgress:

    def __init__(
        self,
        total_bytes,
        *,
        clock=time.monotonic,
    ):
        if (
            type(total_bytes) is not int
            or not 0 < total_bytes <= MAX_STREAM_BYTES
        ):
            raise DownloadProgressError(
                "Invalid total size."
            )

        self._total = total_bytes
        self._downloaded = 0
        self._clock = clock
        self._started = self._read_clock()
        self._last_time = self._started

    def _read_clock(self):
        value = self._clock()

        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise DownloadProgressError(
                "Invalid clock value."
            )

        return float(value)

    def update(self, downloaded_bytes):
        if (
            type(downloaded_bytes) is not int
            or downloaded_bytes < self._downloaded
            or downloaded_bytes > self._total
        ):
            raise DownloadProgressError(
                "Invalid progress value."
            )

        now = self._read_clock()

        if now < self._last_time:
            raise DownloadProgressError(
                "Clock moved backwards."
            )

        self._downloaded = downloaded_bytes
        self._last_time = now

        return self._snapshot(now)

    def snapshot(self):
        now = self._read_clock()

        if now < self._last_time:
            raise DownloadProgressError(
                "Clock moved backwards."
            )

        self._last_time = now

        return self._snapshot(now)

    def _snapshot(self, now):
        elapsed = now - self._started

        speed = (
            self._downloaded / elapsed
            if elapsed > 0
            else 0.0
        )

        remaining = self._total - self._downloaded

        if remaining == 0:
            eta = 0.0
        elif speed > 0:
            eta = remaining / speed
        else:
            eta = None

        return ProgressSnapshot(
            total_bytes=self._total,
            downloaded_bytes=self._downloaded,
            percent=(
                self._downloaded / self._total * 100
            ),
            elapsed_seconds=elapsed,
            bytes_per_second=speed,
            remaining_seconds=eta,
            transfer_complete=remaining == 0,
        )

"""Independent download deadline and cancellation control."""

import math
import time

from threading import Event, Lock


DEFAULT_TIMEOUT_SECONDS = 3600
MAX_TIMEOUT_SECONDS = 86400


class DownloadControlError(ValueError):
    pass


class DownloadDeadlineExceeded(TimeoutError):
    pass


class DownloadCancelled(RuntimeError):
    pass


class DownloadControl:

    def __init__(
        self,
        timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
        *,
        clock=time.monotonic,
    ):
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS
        ):
            raise DownloadControlError(
                "Invalid download timeout."
            )

        self._clock = clock
        self._cancelled = Event()
        self._lock = Lock()

        self._started = self._read_clock()
        self._last_time = self._started

        self._deadline = (
            self._started + timeout_seconds
        )

    def _read_clock(self):
        value = self._clock()

        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise DownloadControlError(
                "Invalid clock value."
            )

        return float(value)

    @property
    def cancelled(self):
        return self._cancelled.is_set()

    def cancel(self):
        self._cancelled.set()

    def remaining_seconds(self):
        with self._lock:
            now = self._read_clock()

            if now < self._last_time:
                raise DownloadControlError(
                    "Clock moved backwards."
                )

            self._last_time = now

            return max(
                0.0, self._deadline - now
            )

    def check(self):
        if self.cancelled:
            raise DownloadCancelled(
                "Download cancelled by user."
            )

        remaining = self.remaining_seconds()

        if self.cancelled:
            raise DownloadCancelled(
                "Download cancelled by user."
            )

        if remaining <= 0:
            raise DownloadDeadlineExceeded(
                "Download deadline exceeded."
            )

        return remaining

    def operation_timeout(self, maximum=120.0):
        if (
            isinstance(maximum, bool)
            or not isinstance(maximum, (int, float))
            or not 0 < maximum <= 120
        ):
            raise DownloadControlError(
                "Invalid operation timeout."
            )

        return min(
            float(maximum),
            self.check(),
        )

    def guard_chunks(self, chunks):
        """Check cancellation and time between reads."""

        self.check()
        iterator = iter(chunks)

        while True:
            self.check()

            try:
                chunk = next(iterator)
            except StopIteration:
                self.check()
                return

            self.check()
            yield chunk

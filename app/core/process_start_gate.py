"""Internal one-shot process launch gate."""

import os
import sys
import threading
from pathlib import Path


RELEASE_TOKEN = b"R"
ABORT_EXIT_CODE = 125
EXEC_ERROR_EXIT_CODE = 126


class ProcessStartGateError(RuntimeError):
    """Controlled process launch failed."""


def validate_command(command):
    if not isinstance(command, (list, tuple)):
        raise ProcessStartGateError(
            "Invalid command."
        )

    if not command or not all(
        isinstance(value, str)
        and "\x00" not in value
        for value in command
    ) or not command[0]:
        raise ProcessStartGateError(
            "Invalid command arguments."
        )

    return tuple(command)


class ProcessStartGate:
    """Own both ends of a non-inheritable launch pipe."""

    def __init__(self):
        self._lock = threading.RLock()
        self._read_fd, self._write_fd = os.pipe2(
            os.O_CLOEXEC
        )
        self._state = "waiting"

    @property
    def state(self):
        with self._lock:
            return self._state

    @property
    def child_fd(self):
        with self._lock:
            if (
                self._state != "waiting"
                or self._read_fd is None
            ):
                raise ProcessStartGateError(
                    "Child descriptor unavailable."
                )

            return self._read_fd

    def wrapped_command(self, command):
        arguments = validate_command(command)

        helper = str(
            Path(__file__).resolve(strict=True)
        )

        return (
            sys.executable,
            "-I",
            "-S",
            "-B",
            helper,
            str(self.child_fd),
            *arguments,
        )

    def child_started(self):
        """Close the parent's copy of the read end."""

        with self._lock:
            if (
                self._state != "waiting"
                or self._read_fd is None
            ):
                raise ProcessStartGateError(
                    "Invalid child start transition."
                )

            descriptor = self._read_fd
            self._read_fd = None
            os.close(descriptor)

    def release(self):
        """Release once, after durable registration."""

        with self._lock:
            if (
                self._state != "waiting"
                or self._read_fd is not None
                or self._write_fd is None
            ):
                raise ProcessStartGateError(
                    "Invalid release transition."
                )

            descriptor = self._write_fd
            self._write_fd = None

            try:
                if os.write(
                    descriptor, RELEASE_TOKEN
                ) != len(RELEASE_TOKEN):
                    raise OSError(
                        "Incomplete release token."
                    )

                self._state = "released"

            except OSError as exc:
                self._state = "failed"

                raise ProcessStartGateError(
                    "Process release failed."
                ) from exc

            finally:
                os.close(descriptor)

    def close(self):
        """Abort any unreleased gate and close descriptors."""

        with self._lock:
            descriptors = (
                self._write_fd,
                self._read_fd,
            )

            self._write_fd = None
            self._read_fd = None

            if self._state == "waiting":
                self._state = "aborted"

            error = None

            for descriptor in descriptors:
                if descriptor is not None:
                    try:
                        os.close(descriptor)
                    except OSError as exc:
                        error = exc

            if error is not None:
                raise ProcessStartGateError(
                    "Gate descriptor cleanup failed."
                ) from error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def execute_after_release(descriptor, command):
    """Child-side entry point. Never execute without release."""

    if type(descriptor) is not int or descriptor < 3:
        return ABORT_EXIT_CODE

    try:
        try:
            arguments = validate_command(command)
            token = os.read(descriptor, 2)
        finally:
            os.close(descriptor)

    except (OSError, ProcessStartGateError):
        return ABORT_EXIT_CODE

    if token != RELEASE_TOKEN:
        return ABORT_EXIT_CODE

    try:
        os.execvp(arguments[0], arguments)
    except (OSError, ValueError):
        return EXEC_ERROR_EXIT_CODE

    # execvp must never return on success.
    return EXEC_ERROR_EXIT_CODE


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]

    if len(argv) < 2:
        return ABORT_EXIT_CODE

    try:
        descriptor = int(argv[0])
    except (ValueError, TypeError):
        return ABORT_EXIT_CODE

    return execute_after_release(
        descriptor, argv[1:]
    )


if __name__ == "__main__":
    raise SystemExit(main())

"""Nonblocking cancellation channel for a dedicated supervisor."""

import os
import threading


CANCEL_TOKEN = b"C"
SHUTDOWN_TOKEN = b"S"


class SupervisorChannelError(RuntimeError):
    """Supervisor communication could not be established."""


class SupervisorChannel:
    """Own the parent side of a one-shot control pipe."""

    def __init__(self):
        self._lock = threading.RLock()

        self._read_fd, self._write_fd = os.pipe2(
            os.O_CLOEXEC | os.O_NONBLOCK
        )

        self._sent = False

    @property
    def child_fd(self):
        with self._lock:
            if self._read_fd is None:
                raise SupervisorChannelError(
                    "Child descriptor unavailable."
                )

            return self._read_fd

    def child_started(self):
        with self._lock:
            if self._read_fd is None:
                raise SupervisorChannelError(
                    "Invalid child start transition."
                )

            fd = self._read_fd
            self._read_fd = None
            os.close(fd)

    def request_stop(self, reason="cancelled"):
        tokens = {
            "cancelled": CANCEL_TOKEN,
            "shutdown": SHUTDOWN_TOKEN,
        }

        if reason not in tokens:
            raise ValueError("Invalid stop reason.")

        with self._lock:
            if self._sent:
                return False

            if self._read_fd is not None:
                raise SupervisorChannelError(
                    "Child start not confirmed."
                )

            if self._write_fd is None:
                raise SupervisorChannelError(
                    "Control channel closed."
                )

            try:
                written = os.write(
                    self._write_fd,
                    tokens[reason],
                )
            except OSError as exc:
                raise SupervisorChannelError(
                    "Stop request delivery failed."
                ) from exc

            if written != 1:
                raise SupervisorChannelError(
                    "Incomplete stop request."
                )

            self._sent = True

            return True

    def close(self):
        with self._lock:
            descriptors = (
                self._write_fd,
                self._read_fd,
            )

            self._write_fd = None
            self._read_fd = None

            error = None

            for fd in descriptors:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError as exc:
                        error = exc

            if error is not None:
                raise SupervisorChannelError(
                    "Control descriptor cleanup failed."
                ) from error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class SupervisorControlReader:
    """Own the supervisor side of the control channel."""

    def __init__(self, fd):
        if type(fd) is not int or fd < 3:
            raise ValueError("Invalid control descriptor.")

        os.fstat(fd)
        os.set_inheritable(fd, False)
        os.set_blocking(fd, False)

        self._fd = fd
        self._reason = None

    def poll(self):
        if self._fd is None:
            raise SupervisorChannelError(
                "Control reader closed."
            )

        if self._reason is not None:
            return self._reason

        try:
            data = os.read(self._fd, 2)

        except (BlockingIOError, InterruptedError):
            return None

        except OSError as exc:
            raise SupervisorChannelError(
                "Control channel read failed."
            ) from exc

        if data == CANCEL_TOKEN:
            self._reason = "cancelled"

        elif data == SHUTDOWN_TOKEN:
            self._reason = "shutdown"

        elif data == b"":
            self._reason = "parent_lost"

        else:
            raise SupervisorChannelError(
                "Invalid supervisor control message."
            )

        return self._reason

    def close(self):
        if self._fd is not None:
            fd = self._fd
            self._fd = None
            os.close(fd)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

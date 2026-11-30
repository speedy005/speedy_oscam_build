"""Owned, bounded supervisor report reception."""

import os
import stat
import tempfile
from threading import RLock

from app.core.process_supervisor_report import (
    MAX_REPORT_BYTES,
    SupervisorReportError,
)
from app.core.process_supervisor_report_v2 import (
    validate_controlled_supervisor_report,
)


class SupervisorReportReceiver:
    """Own one private report file for one supervisor."""

    def __init__(self):
        self._lock = RLock()
        self._file = tempfile.TemporaryFile(mode="w+b")
        self._process = None
        self._consumed = False
        self._closed = False

        try:
            fd = self._file.fileno()

            os.fchmod(fd, 0o600)
            os.set_inheritable(fd, False)

            info = os.fstat(fd)

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 0
                or info.st_size != 0
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise SupervisorReportError(
                    "Private report file required."
                )

            self._identity = (
                info.st_dev,
                info.st_ino,
            )

        except BaseException:
            self._file.close()
            raise

    def _require_open(self):
        if self._closed:
            raise SupervisorReportError(
                "Report receiver closed."
            )

    @property
    def child_fd(self):
        with self._lock:
            self._require_open()

            if self._process is not None:
                raise SupervisorReportError(
                    "Supervisor already bound."
                )

            return self._file.fileno()

    def bind_process(self, process):
        with self._lock:
            self._require_open()

            if self._process is not None:
                raise SupervisorReportError(
                    "Supervisor already bound."
                )

            pid = getattr(process, "pid", None)

            if (
                type(pid) is not int
                or pid <= 0
                or pid == os.getpid()
                or not callable(
                    getattr(process, "poll", None)
                )
            ):
                raise SupervisorReportError(
                    "Invalid supervisor process."
                )

            self._process = process
            self._expected_pid = pid

    def _inspect_file(self):
        info = os.fstat(self._file.fileno())

        if (
            not stat.S_ISREG(info.st_mode)
            or (info.st_dev, info.st_ino)
                != self._identity
            or info.st_nlink != 0
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise SupervisorReportError(
                "Report file identity changed."
            )

        if not 0 < info.st_size <= MAX_REPORT_BYTES:
            raise SupervisorReportError(
                "Invalid report file size."
            )

        return info

    def receive(self):
        with self._lock:
            self._require_open()

            if self._process is None:
                raise SupervisorReportError(
                    "Supervisor not bound."
                )

            if self._consumed:
                raise SupervisorReportError(
                    "Report already consumed."
                )

            if self._process.pid != self._expected_pid:
                raise SupervisorReportError(
                    "Supervisor identity changed."
                )

            returncode = self._process.poll()

            if returncode is None:
                raise SupervisorReportError(
                    "Supervisor still running."
                )

            # Terminal reports are single-use, including
            # malformed or failed reports.
            self._consumed = True

            if type(returncode) is not int or returncode != 0:
                raise SupervisorReportError(
                    "Supervisor execution failed."
                )

            try:
                before = self._inspect_file()

                fd = self._file.fileno()

                payload = os.pread(
                    fd,
                    MAX_REPORT_BYTES + 1,
                    0,
                )

                after = self._inspect_file()

                if (
                    len(payload) != before.st_size
                    or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                    or before.st_ctime_ns != after.st_ctime_ns
                ):
                    raise SupervisorReportError(
                        "Report changed during reception."
                    )

            except OSError as exc:
                raise SupervisorReportError(
                    "Report reception failed."
                ) from exc

            return validate_controlled_supervisor_report(
                payload,
                expected_pid=self._expected_pid,
                supervisor_returncode=returncode,
            )

    def close(self):
        with self._lock:
            if self._closed:
                return

            self._closed = True
            self._file.close()

    def __enter__(self):
        self._require_open()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()

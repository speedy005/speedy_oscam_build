"""Bounded installer process diagnostics.

Diagnostic output is not installation authorization.
No process execution is performed by this module.
"""

import json


MAX_LOG_BYTES = 4 * 1024 * 1024
MAX_LINE_BYTES = 16 * 1024

PHASES = (
    "runtime_scheme_probe",
    "offline_bootstrap",
    "offline_dependencies",
    "dependency_check",
)

EVENTS = (
    "prepared",
    "registered",
    "released",
    "output_received",
    "output_truncated",
    "completion_verified",
    "resources_closed",
    "archive_pending",
    "archived",
    "failed",
)


class InstallerProcessLogError(RuntimeError):
    """Installer diagnostic evidence unavailable."""


def encode_process_log_event(
    build_id,
    phase,
    sequence,
    event,
):
    """Encode bounded structured diagnostic metadata.

    Raw process output and command arguments are
    deliberately excluded from persistent metadata.
    """

    if (
        type(build_id) is not str
        or len(build_id) != 32
        or any(
            char not in "0123456789abcdef"
            for char in build_id
        )
    ):
        raise InstallerProcessLogError(
            "Invalid installer log identity."
        )

    if type(phase) is not str or phase not in PHASES:
        raise InstallerProcessLogError(
            "Invalid installer log phase."
        )

    if (
        type(sequence) is not int
        or not 0 <= sequence <= 1000000
    ):
        raise InstallerProcessLogError(
            "Invalid installer log sequence."
        )

    if type(event) is not str or event not in EVENTS:
        raise InstallerProcessLogError(
            "Invalid installer log event."
        )

    payload = {
        "schema": 1,
        "build_id": build_id,
        "phase": phase,
        "sequence": sequence,
        "event": event,
        "evidence_only": True,
    }

    encoded = (
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ) + "\n"
    ).encode("ascii")

    if len(encoded) > MAX_LINE_BYTES:
        raise InstallerProcessLogError(
            "Installer log event too large."
        )

    return encoded

class InstallerProcessLog:
    """Exclusive, bounded diagnostic file.

    The caller must hold the original runtime reservation.
    This class does not establish installation authorization.
    """

    def __init__(self, directory, build_id, phase):
        import os
        import stat
        from pathlib import Path

        encode_process_log_event(
            build_id, phase, 0, "prepared"
        )

        if (
            not isinstance(directory, Path)
            or not directory.is_absolute()
            or directory == Path("/")
            or directory.resolve() != directory
        ):
            raise InstallerProcessLogError(
                "Invalid installer log directory."
            )

        self._directory = directory
        self._build_id = build_id
        self._phase = phase
        self._name = build_id + ".jsonl"
        self._sequence = 0
        self._size = 0
        self._fd = None
        self._directory_fd = None
        self._failed = False
        self._binding_verifier = None

        try:
            self._directory_fd = os.open(
                directory,
                os.O_RDONLY
                | os.O_DIRECTORY
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
            )

            info = os.fstat(self._directory_fd)

            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700
            ):
                raise InstallerProcessLogError(
                    "Unsafe installer log directory."
                )

            self._directory_identity = (
                info.st_dev,
                info.st_ino,
            )

            self._fd = os.open(
                self._name,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
                0o600,
                dir_fd=self._directory_fd,
            )

            os.fchmod(self._fd, 0o600)

            info = os.fstat(self._fd)

            self._identity = (
                info.st_dev,
                info.st_ino,
            )

            self._verify()

            os.fsync(self._fd)
            os.fsync(self._directory_fd)

        except BaseException:
            self.close()
            raise

    def _verify(self):
        import os
        import stat

        if (
            self._failed
            or self._fd is None
            or self._directory_fd is None
        ):
            raise InstallerProcessLogError(
                "Installer log unavailable."
            )

        if self._binding_verifier is not None:
            self._binding_verifier()

        directory_info = os.fstat(
            self._directory_fd
        )

        current_directory = self._directory.lstat()

        for info in (
            directory_info,
            current_directory,
        ):
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700
                or (
                    info.st_dev,
                    info.st_ino,
                ) != self._directory_identity
            ):
                raise InstallerProcessLogError(
                    "Installer log directory changed."
                )

        if (
            self._directory.resolve()
            != self._directory
        ):
            raise InstallerProcessLogError(
                "Installer log path changed."
            )

        actual = os.fstat(self._fd)

        named = os.stat(
            self._name,
            dir_fd=self._directory_fd,
            follow_symlinks=False,
        )

        for info in (actual, named):
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
                or info.st_size != self._size
                or (
                    info.st_dev,
                    info.st_ino,
                ) != self._identity
            ):
                raise InstallerProcessLogError(
                    "Installer log identity changed."
                )

        if (
            os.get_inheritable(self._fd)
            or os.get_inheritable(
                self._directory_fd
            )
        ):
            raise InstallerProcessLogError(
                "Inheritable log descriptor refused."
            )

    def append(self, event):
        import os

        try:
            self._verify()

            encoded = encode_process_log_event(
                self._build_id,
                self._phase,
                self._sequence,
                event,
            )

            if (
                self._size + len(encoded)
                > MAX_LOG_BYTES
            ):
                raise InstallerProcessLogError(
                    "Installer log size limit reached."
                )

            remaining = memoryview(encoded)

            while remaining:
                written = os.write(
                    self._fd,
                    remaining,
                )

                if written <= 0:
                    raise InstallerProcessLogError(
                        "Installer log write failed."
                    )

                remaining = remaining[written:]

            self._size += len(encoded)

            self._verify()

            os.fsync(self._fd)

            self._verify()

            self._sequence += 1

        except BaseException:
            self._failed = True
            raise

    def close(self):
        import os

        errors = []

        for attribute in (
            "_fd",
            "_directory_fd",
        ):
            descriptor = getattr(
                self, attribute, None
            )

            if descriptor is not None:
                setattr(self, attribute, None)

                try:
                    os.close(descriptor)
                except OSError as exc:
                    errors.append(exc)

        if errors:
            raise InstallerProcessLogError(
                "Installer log cleanup failed."
            ) from errors[0]

    def __enter__(self):
        self._verify()
        return self

    def __exit__(
        self,
        exc_type,
        exc_value,
        traceback,
    ):
        try:
            self.close()
        except BaseException as cleanup_error:
            if exc_value is None:
                raise

            exc_value.add_note(
                "Installer log cleanup failed: "
                + type(cleanup_error).__name__
            )

        return False

def open_bound_installer_process_log(
    preparation,
    capability,
    reservation,
    phase,
):
    """Open diagnostics for the original process journal.

    The runtime reservation must remain active.
    This function does not authorize process execution.
    """

    import os
    import stat
    from pathlib import Path

    from installer.process_transaction_binding import (
        verify_installer_process_journal,
    )

    root, owner = verify_installer_process_journal(
        preparation,
        capability,
        reservation,
    )

    encode_process_log_event(
        reservation.build_id,
        phase,
        0,
        "prepared",
    )

    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root == Path("/")
        or root.resolve() != root
    ):
        raise InstallerProcessLogError(
            "Invalid installer runtime root."
        )

    root_fd = None
    log = None

    try:
        root_fd = os.open(
            root,
            os.O_RDONLY
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
        )

        initial = os.fstat(root_fd)

        if (
            not stat.S_ISDIR(initial.st_mode)
            or initial.st_uid != os.geteuid()
            or stat.S_IMODE(initial.st_mode) != 0o700
        ):
            raise InstallerProcessLogError(
                "Unsafe installer runtime root."
            )

        identity = (
            initial.st_dev,
            initial.st_ino,
        )

        def verify_root():
            checked_root, checked_owner = (
                verify_installer_process_journal(
                    preparation,
                    capability,
                    reservation,
                )
            )

            if (
                checked_root != root
                or checked_owner is not owner
            ):
                raise InstallerProcessLogError(
                    "Installer log binding changed."
                )

            for info in (
                os.fstat(root_fd),
                root.lstat(),
            ):
                if (
                    not stat.S_ISDIR(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o700
                    or (
                        info.st_dev,
                        info.st_ino,
                    ) != identity
                ):
                    raise InstallerProcessLogError(
                        "Installer runtime identity changed."
                    )

        verify_root()

        name = "installer-process-logs"

        try:
            os.mkdir(
                name,
                mode=0o700,
                dir_fd=root_fd,
            )
        except FileExistsError:
            pass

        directory_info = os.stat(
            name,
            dir_fd=root_fd,
            follow_symlinks=False,
        )

        if (
            not stat.S_ISDIR(directory_info.st_mode)
            or directory_info.st_uid != os.geteuid()
            or stat.S_IMODE(directory_info.st_mode) != 0o700
        ):
            raise InstallerProcessLogError(
                "Unsafe installer log storage."
            )

        os.fsync(root_fd)

        verify_root()

        log = InstallerProcessLog(
            root / name,
            reservation.build_id,
            phase,
        )

        actual = os.fstat(log._directory_fd)

        if (
            actual.st_dev,
            actual.st_ino,
        ) != (
            directory_info.st_dev,
            directory_info.st_ino,
        ):
            raise InstallerProcessLogError(
                "Installer log storage changed."
            )

        def verify_live_log_binding():
            checked_root, checked_owner = (
                verify_installer_process_journal(
                    preparation,
                    capability,
                    reservation,
                )
            )

            if (
                checked_root != root
                or checked_owner is not owner
                or reservation.build_id != log._build_id
            ):
                raise InstallerProcessLogError(
                    "Installer log transaction changed."
                )

            current_root = root.lstat()

            if (
                not stat.S_ISDIR(current_root.st_mode)
                or current_root.st_uid != os.geteuid()
                or stat.S_IMODE(current_root.st_mode) != 0o700
                or (
                    current_root.st_dev,
                    current_root.st_ino,
                ) != identity
                or root.resolve() != root
            ):
                raise InstallerProcessLogError(
                    "Installer log runtime changed."
                )

        log._binding_verifier = verify_live_log_binding

        verify_root()

        log.append("prepared")

        verify_root()

        os.close(root_fd)
        root_fd = None

        return log

    except BaseException as exc:
        if log is not None:
            try:
                log.close()
            except BaseException as cleanup_error:
                exc.add_note(
                    "Log cleanup failed: "
                    + type(cleanup_error).__name__
                )

        raise

    finally:
        if root_fd is not None:
            os.close(root_fd)

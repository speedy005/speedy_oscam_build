"""Prepare an isolated, gated supervisor launch."""

import os
import stat
import sys
from pathlib import Path

from app.core.process_supervisor_control import (
    validate_interval,
)


class SupervisorLaunchError(RuntimeError):
    """Protected supervisor launch preparation failed."""


BOOTSTRAP = (
    "import sys, runpy; "
    "sys.path.insert(0, sys.argv.pop(1)); "
    "runpy.run_module("
    "'app.core.process_supervisor_entry_v2', "
    "run_name='__main__', alter_sys=True)"
)


def validate_launch_child_descriptors(
    pass_fds,
    *,
    report_fd,
    control_fd,
    command=None,
):
    """Validate directory descriptors for the supervisor CLI."""

    if type(pass_fds) is not tuple:
        raise SupervisorLaunchError(
            "Invalid supervisor child descriptor collection."
        )

    if len(pass_fds) > 4:
        raise SupervisorLaunchError(
            "Supervisor child descriptor limit exceeded."
        )

    if any(
        type(fd) is not int or fd < 3
        for fd in pass_fds
    ):
        raise SupervisorLaunchError(
            "Invalid supervisor child descriptor."
        )

    if len(set(pass_fds)) != len(pass_fds):
        raise SupervisorLaunchError(
            "Duplicate supervisor child descriptor."
        )

    if any(
        fd in (report_fd, control_fd)
        for fd in pass_fds
    ):
        raise SupervisorLaunchError(
            "Supervisor child descriptors overlap control channels."
        )

    from app.core.nitro_repository_fd_policy import (
        NitroRepositoryFDPolicyError,
        validate_repository_fd_request,
    )

    try:
        if validate_repository_fd_request(command, pass_fds):
            return pass_fds

    except NitroRepositoryFDPolicyError:
        raise SupervisorLaunchError(
            "Invalid protected Nitro repository launch request."
        ) from None

    from app.core.nitro_url_fd_policy import (
        NitroURLFDPolicyError,
        validate_url_fd_request,
    )

    try:
        if validate_url_fd_request(command, pass_fds):
            return pass_fds

    except NitroURLFDPolicyError:
        raise SupervisorLaunchError(
            "Invalid protected Nitro URL launch request."
        ) from None

    for index, fd in enumerate(pass_fds):
        try:
            info = os.fstat(fd)

            if index == 3:
                _validate_sealed_supervisor_archive(fd)
            elif not stat.S_ISDIR(info.st_mode):
                raise SupervisorLaunchError(
                    "Supervisor child directory descriptor required."
                )

            if os.get_inheritable(fd):
                raise SupervisorLaunchError(
                    "Unexpected inheritable child descriptor."
                )

        except OSError as exc:
            raise SupervisorLaunchError(
                "Supervisor child descriptor unavailable."
            ) from exc

    return pass_fds


def supervisor_command(
    command,
    *,
    report_fd,
    control_fd,
    timeout_seconds=None,
    grace_seconds=2.0,
    cleanup_seconds=5.0,
    pass_fds=(),
):
    """Construct the trusted supervisor command."""

    if (
        not isinstance(command, (list, tuple))
        or not command
        or any(
            not isinstance(arg, str)
            or "\x00" in arg
            for arg in command
        )
        or not command[0]
    ):
        raise SupervisorLaunchError(
            "Invalid supervisor build command."
        )

    for fd in (report_fd, control_fd):
        if type(fd) is not int or fd < 3:
            raise SupervisorLaunchError(
                "Invalid supervisor descriptor."
            )

        os.fstat(fd)

    if report_fd == control_fd:
        raise SupervisorLaunchError(
            "Supervisor descriptors overlap."
        )

    child_descriptors = (
        validate_launch_child_descriptors(
            pass_fds,
            report_fd=report_fd,
            control_fd=control_fd,
            command=command,
        )
    )

    from app.core.nitro_repository_fd_policy import (
        validate_repository_fd_request,
    )

    if validate_repository_fd_request(
        command, child_descriptors
    ):
        if (
            type(timeout_seconds) not in (int, float)
            or timeout_seconds != int(command[9])
        ):
            raise SupervisorLaunchError(
                "Repository worker and supervisor timeout mismatch."
            )

    if timeout_seconds is not None:
        validate_interval(timeout_seconds)

    validate_interval(grace_seconds)
    validate_interval(cleanup_seconds)

    root = Path(__file__).resolve().parents[2]

    entry = (
        root
        / "app"
        / "core"
        / "process_supervisor_entry_v2.py"
    )

    if not entry.is_file():
        raise SupervisorLaunchError(
            "Trusted supervisor entry unavailable."
        )

    executable = sys.executable

    if (
        not executable
        or not os.path.isabs(executable)
        or not os.path.isfile(executable)
    ):
        raise SupervisorLaunchError(
            "Trusted Python executable unavailable."
        )

    result = [
        executable,
        "-I",
        "-S",
        "-B",
        "-c",
        BOOTSTRAP,
        str(root),
        "--report-fd",
        str(report_fd),
        "--control-fd",
        str(control_fd),
        "--grace",
        str(grace_seconds),
        "--cleanup",
        str(cleanup_seconds),
    ]

    if timeout_seconds is not None:
        result.extend([
            "--timeout",
            str(timeout_seconds),
        ])

    for fd in child_descriptors:
        result.extend([
            "--child-fd",
            str(fd),
        ])

    result.append("--")
    result.extend(command)

    return result


def supervisor_descriptors(
    *,
    report_fd,
    control_fd,
    gate_fd,
    inherited_fds=(),
):
    """Combine explicitly owned launch descriptors."""

    if not isinstance(inherited_fds, (list, tuple)):
        raise SupervisorLaunchError(
            "Invalid inherited descriptors."
        )

    descriptors = (
        report_fd,
        control_fd,
        gate_fd,
        *inherited_fds,
    )

    if any(
        type(fd) is not int or fd < 3
        for fd in descriptors
    ):
        raise SupervisorLaunchError(
            "Invalid launch descriptor."
        )

    if len(set(descriptors)) != len(descriptors):
        raise SupervisorLaunchError(
            "Launch descriptors overlap."
        )

    for fd in descriptors:
        os.fstat(fd)

    return descriptors


def _validate_sealed_supervisor_archive(fd):
    """Validate the optional fourth, immutable archive descriptor."""
    import fcntl
    import io
    import zipfile

    try:
        info = os.fstat(fd)

        if (
            not stat.S_ISREG(info.st_mode)
            or not 0 < info.st_size <= 8 * 1024 * 1024
        ):
            raise SupervisorLaunchError(
                "Invalid supervisor archive descriptor."
            )

        required_seals = (
            fcntl.F_SEAL_WRITE
            | fcntl.F_SEAL_GROW
            | fcntl.F_SEAL_SHRINK
            | fcntl.F_SEAL_SEAL
        )

        actual_seals = fcntl.fcntl(
            fd, fcntl.F_GET_SEALS
        )

        if actual_seals != required_seals:
            raise SupervisorLaunchError(
                "Supervisor archive must be sealed."
            )

        payload = os.pread(fd, info.st_size, 0)

        if len(payload) != info.st_size:
            raise SupervisorLaunchError(
                "Incomplete supervisor archive."
            )

        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]

            if (
                not 1 <= len(entries) <= 515
                or len(names) != len(set(names))
                or "__main__.py" not in names
                or "app/core/process_supervisor_execution.py"
                    not in names
                or "app/core/process_supervisor_cleanup.py"
                    not in names
                or sum(entry.file_size for entry in entries)
                    > 9 * 1024 * 1024
                or any(
                    entry.file_size > 1024 * 1024
                    or not entry.filename.endswith(".py")
                    or entry.filename.startswith("/")
                    or ".." in entry.filename.split("/")
                    or entry.flag_bits & 1
                    for entry in entries
                )
            ):
                raise SupervisorLaunchError(
                    "Invalid supervisor archive structure."
                )

            if archive.testzip() is not None:
                raise SupervisorLaunchError(
                    "Corrupted supervisor archive."
                )

    except (OSError, ValueError, RuntimeError,
            zipfile.BadZipFile, NotImplementedError) as exc:
        if isinstance(exc, SupervisorLaunchError):
            raise

        raise SupervisorLaunchError(
            "Supervisor archive verification failed."
        ) from exc

"""Dedicated entry point for controlled supervisor execution."""

import argparse
import json
import os
import stat
import sys

from app.core.process_supervisor_channel import (
    SupervisorControlReader,
)
from app.core.process_supervisor_execution import (
    execute_controlled_build,
    validate_supervisor_pass_fds,
)
from app.core.process_supervisor_entry import (
    write_report,
)
from app.core.process_supervisor_report_v2 import (
    validate_controlled_supervisor_report,
)
from app.core.process_supervisor_control import (
    validate_interval,
)


def validate_descriptors(report_fd, control_fd):
    for fd in (report_fd, control_fd):
        if type(fd) is not int or fd < 3:
            raise ValueError("Invalid supervisor descriptor.")

    if report_fd == control_fd:
        raise ValueError("Supervisor descriptors overlap.")

    report_info = os.fstat(report_fd)
    control_info = os.fstat(control_fd)

    if not stat.S_ISREG(report_info.st_mode):
        raise ValueError("Regular report file required.")

    if not stat.S_ISFIFO(control_info.st_mode):
        raise ValueError("Control pipe required.")

    if report_info.st_size != 0:
        raise ValueError("Report file must be empty.")

    if os.lseek(report_fd, 0, os.SEEK_CUR) != 0:
        raise ValueError("Invalid report file position.")

    os.set_inheritable(report_fd, False)
    os.set_inheritable(control_fd, False)



def prepare_supervisor_child_descriptors(
    pass_fds,
    *,
    report_fd,
    control_fd,
    command=None,
):
    """Restrict inherited descriptors to explicit directory handles."""

    if type(pass_fds) is not tuple:
        raise ValueError(
            "Invalid supervisor child descriptor collection."
        )

    if len(pass_fds) > 4:
        raise ValueError(
            "Supervisor child descriptor limit exceeded."
        )

    if any(
        type(fd) is not int or fd < 3
        for fd in pass_fds
    ):
        raise ValueError(
            "Invalid supervisor child descriptor."
        )

    if len(set(pass_fds)) != len(pass_fds):
        raise ValueError(
            "Duplicate supervisor child descriptor."
        )

    if any(
        fd in (report_fd, control_fd)
        for fd in pass_fds
    ):
        raise ValueError(
            "Supervisor child descriptors overlap control channels."
        )

    from app.core.nitro_repository_fd_policy import (
        REPOSITORY_FD_PROTOCOL,
        REPOSITORY_WORKER_MODULE,
        NitroRepositoryFDPolicyError,
        validate_repository_fd_request,
    )

    repository_request = (
        type(command) in (tuple, list)
        and any(
            type(item) is str
            and item in (
                REPOSITORY_FD_PROTOCOL,
                REPOSITORY_WORKER_MODULE,
            )
            for item in command
        )
    )

    if repository_request:
        for fd in pass_fds:
            os.set_inheritable(fd, False)

        try:
            if validate_repository_fd_request(
                command, pass_fds
            ):
                return validate_supervisor_pass_fds(
                    pass_fds
                )

        except NitroRepositoryFDPolicyError:
            raise ValueError(
                "Invalid protected Nitro repository supervisor request."
            ) from None

        raise ValueError(
            "Invalid dedicated repository descriptor protocol."
        )

    from app.core.nitro_url_fd_policy import (
        FD_PROTOCOL,
        NitroURLFDPolicyError,
        validate_url_fd_request,
    )

    dedicated_request = (
        type(command) in (tuple, list)
        and FD_PROTOCOL in command
    )

    if dedicated_request:
        # Popen pass_fds transfers the descriptor across exec.
        # Restore close-on-exec before validating its identity.
        for fd in pass_fds:
            os.set_inheritable(fd, False)

        try:
            if validate_url_fd_request(command, pass_fds):
                return validate_supervisor_pass_fds(pass_fds)

        except NitroURLFDPolicyError:
            raise ValueError(
                "Invalid protected Nitro URL supervisor request."
            ) from None

        raise ValueError(
            "Invalid dedicated URL descriptor protocol."
        )

    for index, fd in enumerate(pass_fds):
        info = os.fstat(fd)

        if index == 3:
            from app.core.process_supervisor_launch import (
                _validate_sealed_supervisor_archive,
                SupervisorLaunchError,
            )

            if stat.S_ISDIR(info.st_mode):
                raise ValueError(
                    "Supervisor child descriptor limit exceeded."
                )

            try:
                _validate_sealed_supervisor_archive(fd)
            except SupervisorLaunchError as exc:
                raise ValueError(
                    "Invalid supervisor archive descriptor."
                ) from exc

        elif not stat.S_ISDIR(info.st_mode):
            raise ValueError(
                "Supervisor child directory descriptor required."
            )

    for fd in pass_fds:
        os.set_inheritable(fd, False)

    return validate_supervisor_pass_fds(pass_fds)


def run_controlled_supervisor(
    command,
    *,
    report_fd,
    control_fd,
    timeout_seconds=None,
    grace_seconds=2.0,
    cleanup_seconds=5.0,
    pass_fds=(),
):
    validate_descriptors(report_fd, control_fd)

    try:
        with SupervisorControlReader(control_fd) as reader:
            try:
                if timeout_seconds is not None:
                    validate_interval(timeout_seconds)

                validate_interval(grace_seconds)
                validate_interval(cleanup_seconds)

                child_descriptors = (
                    prepare_supervisor_child_descriptors(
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
                        raise ValueError(
                            "Repository worker and supervisor timeout mismatch."
                        )

                child_options = {}

                if child_descriptors:
                    child_options["pass_fds"] = (
                        child_descriptors
                    )

                result = execute_controlled_build(
                    command,
                    supervisor_pid=os.getpid(),
                    reader=reader,
                    timeout_seconds=timeout_seconds,
                    grace_seconds=grace_seconds,
                    cleanup_seconds=cleanup_seconds,
                    **child_options,
                )

                report = {
                    "version": 2,
                    "status": "completed",
                    "supervisor_pid": os.getpid(),
                    "returncode": result.returncode,
                    "reaped_children": (
                        result.reaped_children
                    ),
                    "no_children_remaining": (
                        result.no_children_remaining
                    ),
                    "stop_reason": result.stop_reason,
                }

                payload = (
                    json.dumps(
                        report,
                        separators=(",", ":"),
                        allow_nan=False,
                    ) + "\n"
                ).encode("utf-8")

                validate_controlled_supervisor_report(
                    payload,
                    expected_pid=os.getpid(),
                    supervisor_returncode=0,
                )

            except Exception as exc:
                write_report(
                    report_fd,
                    {
                        "version": 2,
                        "status": "unresolved",
                        "supervisor_pid": os.getpid(),
                        "no_children_remaining": False,
                        "error_type": type(exc).__name__,
                    },
                )

                return 1

            write_report(report_fd, report)

            return 0

    finally:
        os.close(report_fd)


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--report-fd",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--control-fd",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
    )

    parser.add_argument(
        "--grace",
        type=float,
        default=2.0,
    )

    parser.add_argument(
        "--cleanup",
        type=float,
        default=5.0,
    )

    parser.add_argument(
        "--child-fd",
        type=int,
        action="append",
        default=None,
    )

    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
    )

    args = parser.parse_args()

    command = args.command

    if command and command[0] == "--":
        command = command[1:]

    if not command:
        parser.error("Build command required.")

    child_options = {}

    if args.child_fd is not None:
        if len(args.child_fd) > 4:
            parser.error(
                "Supervisor child descriptor limit exceeded."
            )

        if len(args.child_fd) == 4:
            from app.core.process_supervisor_launch import (
                _validate_sealed_supervisor_archive,
                SupervisorLaunchError,
            )

            try:
                fd = args.child_fd[3]

                if (
                    fd < 3
                    or len(set(args.child_fd)) != 4
                    or any(
                        item < 3
                        or item in (
                            args.report_fd,
                            args.control_fd,
                        )
                        for item in args.child_fd
                    )
                ):
                    raise ValueError(
                        "Invalid supervisor descriptors."
                    )

                for directory_fd in args.child_fd[:3]:
                    if not stat.S_ISDIR(
                        os.fstat(directory_fd).st_mode
                    ):
                        raise ValueError(
                            "Directory descriptor required."
                        )

                _validate_sealed_supervisor_archive(fd)

            except (
                OSError,
                ValueError,
                SupervisorLaunchError,
            ):
                parser.error(
                    "Invalid supervisor archive descriptor."
                )

        child_options["pass_fds"] = tuple(
            args.child_fd
        )

    return run_controlled_supervisor(
        command,
        report_fd=args.report_fd,
        control_fd=args.control_fd,
        timeout_seconds=args.timeout,
        grace_seconds=args.grace,
        cleanup_seconds=args.cleanup,
        **child_options,
    )


if __name__ == "__main__":
    sys.exit(main())

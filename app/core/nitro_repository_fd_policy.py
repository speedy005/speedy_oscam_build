"""Dedicated sealed descriptor admission for repository workers.

This internal policy does not grant repository authority.
Persistent supervisor ownership remains mandatory.
"""

import os
import sys

from app.services.source_manager.nitro_repository_cli_arguments import (
    REPOSITORY_FD_PROTOCOL,
    MAX_REPOSITORY_TIMEOUT_SECONDS,
    parse_repository_cli_arguments,
)

from app.services.source_manager.nitro_repository_command_fd import (
    read_repository_command_fd,
    RepositoryCommandTransportError,
)


REPOSITORY_WORKER_MODULE = (
    "app.services.source_manager.nitro_repository_cli"
)

SUPERVISOR_PARENT = "@speedy-supervisor-parent"

REPOSITORY_MEMFD_TARGET = (
    "/memfd:speedy-nitro-repository-command (deleted)"
)


class NitroRepositoryFDPolicyError(ValueError):
    """Invalid dedicated repository descriptor request."""


def worker_prefix():
    return (
        sys.executable,
        "-E",
        "-s",
        "-B",
        "-m",
        REPOSITORY_WORKER_MODULE,
    )


def validate_repository_fd_request(command, pass_fds):
    """Recognize the exact internal repository worker protocol."""

    if type(command) not in (tuple, list):
        return False

    dedicated = any(
        type(item) is str
        and item in (
            REPOSITORY_WORKER_MODULE,
            REPOSITORY_FD_PROTOCOL,
        )
        for item in command
    )

    if not dedicated:
        return False

    if (
        len(command) != 10
        or any(type(item) is not str for item in command)
        or tuple(command[:6]) != worker_prefix()
        or command[6] != SUPERVISOR_PARENT
        or command[7] != REPOSITORY_FD_PROTOCOL
    ):
        raise NitroRepositoryFDPolicyError(
            "Invalid protected repository worker command."
        )

    try:
        args = parse_repository_cli_arguments([
            "2",
            command[7],
            command[8],
            command[9],
        ])

    except ValueError:
        raise NitroRepositoryFDPolicyError(
            "Invalid repository worker arguments."
        ) from None

    if (
        type(pass_fds) is not tuple
        or len(pass_fds) != 1
        or type(pass_fds[0]) is not int
        or pass_fds[0] != args.command_fd
    ):
        raise NitroRepositoryFDPolicyError(
            "Repository worker descriptor mismatch."
        )

    fd = args.command_fd

    try:
        if os.get_inheritable(fd):
            raise NitroRepositoryFDPolicyError(
                "Repository descriptor unexpectedly inheritable."
            )

        if os.readlink(
            f"/proc/self/fd/{fd}"
        ) != REPOSITORY_MEMFD_TARGET:
            raise NitroRepositoryFDPolicyError(
                "Unexpected repository descriptor identity."
            )

        read_repository_command_fd(fd)

    except (OSError, RepositoryCommandTransportError):
        raise NitroRepositoryFDPolicyError(
            "Invalid protected repository descriptor."
        ) from None

    return True


def build_repository_fd_command(fd, timeout_seconds):
    if type(fd) is not int or fd < 3:
        raise NitroRepositoryFDPolicyError(
            "Invalid repository descriptor number."
        )

    if (
        type(timeout_seconds) is not int
        or not 1 <= timeout_seconds
        <= MAX_REPOSITORY_TIMEOUT_SECONDS
    ):
        raise NitroRepositoryFDPolicyError(
            "Invalid repository timeout."
        )

    command = (
        *worker_prefix(),
        SUPERVISOR_PARENT,
        REPOSITORY_FD_PROTOCOL,
        str(fd),
        str(timeout_seconds),
    )

    validate_repository_fd_request(command, (fd,))

    return command


def bind_repository_fd_parent(command, pass_fds):
    if not validate_repository_fd_request(
        command, pass_fds
    ):
        raise NitroRepositoryFDPolicyError(
            "Dedicated repository worker required."
        )

    parent = os.getpid()

    if type(parent) is not int or parent <= 1:
        raise NitroRepositoryFDPolicyError(
            "Invalid supervisor identity."
        )

    return (
        *command[:6],
        str(parent),
        *command[7:],
    )

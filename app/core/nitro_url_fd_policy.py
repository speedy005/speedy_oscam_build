"""Dedicated descriptor policy for the Nitro URL worker.

This module does not grant network or installation authority.
It does not replace the ordinary supervisor descriptor policy.
"""

import os
import sys

from app.core.nitro_url_descriptor import (
    NitroURLDescriptorError,
    read_url_descriptor,
)


URL_WORKER_MODULE = (
    "app.services.nitro_url_worker"
)

SUPERVISOR_PARENT = (
    "@speedy-supervisor-parent"
)

FD_PROTOCOL = "--sealed-url-fd"

MAX_TIMEOUT_SECONDS = 20


class NitroURLFDPolicyError(ValueError):
    """Invalid dedicated URL worker descriptor request."""


def _positive_decimal(value, *, minimum, maximum):
    if (
        type(value) is not str
        or not value
        or len(value) > 10
        or not value.isascii()
        or not value.isdecimal()
    ):
        raise NitroURLFDPolicyError(
            "Invalid numeric URL worker argument."
        )

    number = int(value)

    if (
        str(number) != value
        or not minimum <= number <= maximum
    ):
        raise NitroURLFDPolicyError(
            "URL worker argument outside allowed range."
        )

    return number


def worker_prefix():
    return (
        sys.executable,
        "-E",
        "-s",
        "-B",
        "-m",
        URL_WORKER_MODULE,
    )


def build_url_fd_command(fd, timeout_seconds):
    """Construct the dedicated sealed-descriptor protocol."""

    if type(fd) is not int or fd < 3:
        raise NitroURLFDPolicyError(
            "Invalid URL descriptor number."
        )

    if (
        type(timeout_seconds) is not int
        or not 1 <= timeout_seconds <= MAX_TIMEOUT_SECONDS
    ):
        raise NitroURLFDPolicyError(
            "Invalid URL worker timeout."
        )

    command = (
        *worker_prefix(),
        SUPERVISOR_PARENT,
        FD_PROTOCOL,
        str(fd),
        str(timeout_seconds),
    )

    validate_url_fd_request(
        command,
        (fd,),
    )

    return command


def validate_url_fd_request(command, pass_fds):
    """Recognize only the exact dedicated URL worker protocol.

    Return False for unrelated commands. Malformed requests
    for this protocol are rejected rather than downgraded.
    """

    if type(command) not in (tuple, list):
        return False

    if not any(
        type(item) is str and item == FD_PROTOCOL
        for item in command
    ):
        return False

    if (
        len(command) != 10
        or any(type(item) is not str for item in command)
        or tuple(command[:6]) != worker_prefix()
        or command[6] != SUPERVISOR_PARENT
        or command[7] != FD_PROTOCOL
    ):
        raise NitroURLFDPolicyError(
            "Invalid dedicated URL worker command."
        )

    fd = _positive_decimal(
        command[8],
        minimum=3,
        maximum=2147483647,
    )

    _positive_decimal(
        command[9],
        minimum=1,
        maximum=MAX_TIMEOUT_SECONDS,
    )

    if (
        type(pass_fds) is not tuple
        or len(pass_fds) != 1
        or type(pass_fds[0]) is not int
        or pass_fds[0] != fd
    ):
        raise NitroURLFDPolicyError(
            "URL worker descriptor mismatch."
        )

    try:
        # Validate both the kernel object and its bounded
        # immutable UTF-8 payload without logging the URL.
        read_url_descriptor(fd)

    except NitroURLDescriptorError:
        raise NitroURLFDPolicyError(
            "Invalid protected URL worker descriptor."
        ) from None

    return True


def bind_url_fd_parent(command, pass_fds):
    """Bind the parent inside the actual trusted supervisor."""

    if not validate_url_fd_request(
        command, pass_fds
    ):
        raise NitroURLFDPolicyError(
            "Dedicated URL worker command required."
        )

    parent = os.getpid()

    if type(parent) is not int or parent <= 1:
        raise NitroURLFDPolicyError(
            "Invalid supervisor identity."
        )

    return (
        *command[:6],
        str(parent),
        *command[7:],
    )

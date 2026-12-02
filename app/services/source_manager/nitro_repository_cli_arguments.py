"""Internal repository worker CLI argument validation."""

from dataclasses import dataclass


REPOSITORY_FD_PROTOCOL = "--repository-command-fd-v1"

MAX_REPOSITORY_TIMEOUT_SECONDS = 300
MAX_DESCRIPTOR_NUMBER = 2147483647


@dataclass(frozen=True, slots=True)
class RepositoryCLIArguments:
    parent_pid: int
    command_fd: int
    timeout_seconds: int


def _decimal(value, minimum, maximum):
    if (
        type(value) is not str
        or not value
        or len(value) > 10
        or not value.isascii()
        or not value.isdecimal()
    ):
        raise ValueError("Invalid repository CLI number")

    number = int(value)

    if (
        str(number) != value
        or not minimum <= number <= maximum
    ):
        raise ValueError("Invalid repository CLI range")

    return number


def parse_repository_cli_arguments(argv):
    if (
        type(argv) not in (tuple, list)
        or len(argv) != 4
        or any(type(item) is not str for item in argv)
    ):
        raise ValueError("Invalid repository CLI arguments")

    parent, protocol, descriptor, timeout = argv

    if protocol != REPOSITORY_FD_PROTOCOL:
        raise ValueError("Invalid repository CLI protocol")

    return RepositoryCLIArguments(
        parent_pid=_decimal(
            parent, 2, MAX_DESCRIPTOR_NUMBER
        ),
        command_fd=_decimal(
            descriptor, 3, MAX_DESCRIPTOR_NUMBER
        ),
        timeout_seconds=_decimal(
            timeout, 1, MAX_REPOSITORY_TIMEOUT_SECONDS
        ),
    )

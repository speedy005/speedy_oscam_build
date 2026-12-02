"""Sealed internal repository command transport.

This transport preserves command arguments without placing them
in the Python worker command line.

It does not authorize commands or replace supervisor ownership.
"""

import fcntl
import json
import os
import stat

from app.services.source_manager.nitro_repository_worker import (
    _validate_command,
)


MAX_COMMAND_WIRE_BYTES = 512 * 1024

REQUIRED_SEALS = (
    fcntl.F_SEAL_WRITE
    | fcntl.F_SEAL_GROW
    | fcntl.F_SEAL_SHRINK
    | fcntl.F_SEAL_SEAL
)


class RepositoryCommandTransportError(ValueError):
    """Invalid sealed repository command transport."""


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise RepositoryCommandTransportError(
                "Duplicate repository command key"
            )

        result[key] = value

    return result


def _reject_constant(value):
    raise RepositoryCommandTransportError(
        "Invalid repository command constant"
    )


def encode_repository_command(command):
    command = _validate_command(command)

    payload = json.dumps(
        {
            "schema_version": 1,
            "command": list(command),
        },
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")

    if not payload or len(payload) > MAX_COMMAND_WIRE_BYTES:
        raise RepositoryCommandTransportError(
            "Repository command transport size exceeded"
        )

    return payload


def decode_repository_command(payload):
    if (
        type(payload) is not bytes
        or not payload
        or len(payload) > MAX_COMMAND_WIRE_BYTES
    ):
        raise RepositoryCommandTransportError(
            "Invalid repository command transport size"
        )

    try:
        result = json.loads(
            payload.decode("ascii"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )

        if type(result) is not dict or set(result) != {
            "schema_version",
            "command",
        }:
            raise RepositoryCommandTransportError(
                "Invalid repository command fields"
            )

        if (
            type(result["schema_version"]) is not int
            or result["schema_version"] != 1
        ):
            raise RepositoryCommandTransportError(
                "Invalid repository command schema"
            )

        command = _validate_command(
            result["command"]
        )

        if encode_repository_command(command) != payload:
            raise RepositoryCommandTransportError(
                "Noncanonical repository command transport"
            )

        return command

    except (
        ValueError,
        TypeError,
        UnicodeError,
        RecursionError,
    ) as exc:
        raise RepositoryCommandTransportError(
            "Invalid repository command transport"
        ) from exc


def create_repository_command_fd(command):
    """Create an immutable, close-on-exec command descriptor."""

    payload = encode_repository_command(command)

    fd = os.memfd_create(
        "speedy-nitro-repository-command",
        os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING,
    )

    try:
        offset = 0

        while offset < len(payload):
            written = os.write(fd, payload[offset:])

            if written <= 0:
                raise RepositoryCommandTransportError(
                    "Incomplete repository command write"
                )

            offset += written

        fcntl.fcntl(
            fd,
            fcntl.F_ADD_SEALS,
            REQUIRED_SEALS,
        )

        actual = fcntl.fcntl(
            fd,
            fcntl.F_GET_SEALS,
        )

        if actual & REQUIRED_SEALS != REQUIRED_SEALS:
            raise RepositoryCommandTransportError(
                "Repository command seals incomplete"
            )

        if os.get_inheritable(fd):
            raise RepositoryCommandTransportError(
                "Repository descriptor unexpectedly inheritable"
            )

        os.lseek(fd, 0, os.SEEK_SET)

        return fd

    except BaseException:
        os.close(fd)
        raise


def read_repository_command_fd(fd):
    """Read an immutable command without changing its offset.

    Descriptor ownership remains with the caller.
    """

    if type(fd) is not int or fd < 3:
        raise RepositoryCommandTransportError(
            "Invalid repository command descriptor"
        )

    try:
        before = os.fstat(fd)

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or before.st_nlink != 0
            or not 1 <= before.st_size <= MAX_COMMAND_WIRE_BYTES
        ):
            raise RepositoryCommandTransportError(
                "Invalid repository command descriptor identity"
            )

        seals = fcntl.fcntl(
            fd,
            fcntl.F_GET_SEALS,
        )

        if seals & REQUIRED_SEALS != REQUIRED_SEALS:
            raise RepositoryCommandTransportError(
                "Repository command descriptor not sealed"
            )

        chunks = []
        offset = 0

        while offset < before.st_size:
            chunk = os.pread(
                fd,
                min(65536, before.st_size - offset),
                offset,
            )

            if not chunk:
                raise RepositoryCommandTransportError(
                    "Incomplete repository command descriptor"
                )

            chunks.append(chunk)
            offset += len(chunk)

        after = os.fstat(fd)

        if (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_uid,
            before.st_nlink,
            before.st_mode,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_uid,
            after.st_nlink,
            after.st_mode,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise RepositoryCommandTransportError(
                "Repository command descriptor changed"
            )

        return decode_repository_command(
            b"".join(chunks)
        )

    except OSError as exc:
        raise RepositoryCommandTransportError(
            "Repository command descriptor unavailable"
        ) from exc

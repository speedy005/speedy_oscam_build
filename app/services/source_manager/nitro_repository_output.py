"""Bounded repository result transport.

This module encodes and validates completed command results.
It does not launch processes or grant repository authority.
"""

import base64
import binascii
import json
import subprocess


MAX_STREAM_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 2 * MAX_STREAM_BYTES
MAX_WIRE_BYTES = 4 * MAX_TOTAL_BYTES // 3 + 4096


class RepositoryOutputError(ValueError):
    """Invalid or excessive repository command output."""


def _validate_returncode(value):
    if type(value) is not int or not -64 <= value <= 255:
        raise RepositoryOutputError(
            "Invalid repository return code"
        )

    return value


def _validate_streams(stdout, stderr):
    if type(stdout) is not bytes or type(stderr) is not bytes:
        raise RepositoryOutputError(
            "Repository output must contain bytes"
        )

    if (
        len(stdout) > MAX_STREAM_BYTES
        or len(stderr) > MAX_STREAM_BYTES
        or len(stdout) + len(stderr) > MAX_TOTAL_BYTES
    ):
        raise RepositoryOutputError(
            "Repository output limit exceeded"
        )


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise RepositoryOutputError(
                "Duplicate repository result key"
            )

        result[key] = value

    return result


def _reject_constant(value):
    raise RepositoryOutputError(
        "Invalid repository result constant"
    )


def encode_repository_result(returncode, stdout, stderr):
    """Encode separate byte streams without losing information."""

    _validate_returncode(returncode)
    _validate_streams(stdout, stderr)

    payload = {
        "schema_version": 1,
        "returncode": returncode,
        "stdout": base64.b64encode(stdout).decode("ascii"),
        "stderr": base64.b64encode(stderr).decode("ascii"),
    }

    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")

    if len(encoded) > MAX_WIRE_BYTES:
        raise RepositoryOutputError(
            "Repository transport limit exceeded"
        )

    return encoded


def _decode_stream(value):
    if type(value) is not str:
        raise RepositoryOutputError(
            "Invalid repository output field"
        )

    if len(value) > 4 * ((MAX_STREAM_BYTES + 2) // 3):
        raise RepositoryOutputError(
            "Encoded repository output limit exceeded"
        )

    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise RepositoryOutputError(
            "Invalid repository output encoding"
        ) from exc

    if base64.b64encode(raw).decode("ascii") != value:
        raise RepositoryOutputError(
            "Noncanonical repository output encoding"
        )

    return raw


def decode_repository_result(payload, command):
    """Decode a result into the existing subprocess contract."""

    if type(payload) is not bytes:
        raise RepositoryOutputError(
            "Repository transport must contain bytes"
        )

    if not payload or len(payload) > MAX_WIRE_BYTES:
        raise RepositoryOutputError(
            "Invalid repository transport size"
        )

    if (
        type(command) not in (list, tuple)
        or not command
        or not command[0]
        or any(
            type(item) is not str or "\x00" in item
            for item in command
        )
    ):
        raise RepositoryOutputError(
            "Invalid repository command identity"
        )

    try:
        result = json.loads(
            payload.decode("ascii"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (
        UnicodeError,
        ValueError,
        RecursionError,
    ) as exc:
        raise RepositoryOutputError(
            "Invalid repository transport"
        ) from exc

    if type(result) is not dict or set(result) != {
        "schema_version",
        "returncode",
        "stdout",
        "stderr",
    }:
        raise RepositoryOutputError(
            "Invalid repository result fields"
        )

    if (
        type(result["schema_version"]) is not int
        or result["schema_version"] != 1
    ):
        raise RepositoryOutputError(
            "Unsupported repository result schema"
        )

    returncode = _validate_returncode(
        result["returncode"]
    )

    stdout = _decode_stream(result["stdout"])
    stderr = _decode_stream(result["stderr"])

    _validate_streams(stdout, stderr)

    try:
        stdout_text = stdout.decode("utf-8", errors="strict")
        stderr_text = stderr.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise RepositoryOutputError(
            "Invalid repository output text"
        ) from exc

    # Match subprocess.run(text=True) newline handling.
    stdout_text = stdout_text.replace(
        "\r\n", "\n"
    ).replace("\r", "\n")

    stderr_text = stderr_text.replace(
        "\r\n", "\n"
    ).replace("\r", "\n")

    return subprocess.CompletedProcess(
        list(command),
        returncode,
        stdout_text,
        stderr_text,
    )

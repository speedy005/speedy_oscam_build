"""Regression tests for installer supervisor NUL validation."""

import os

import pytest

from installer.process_supervisor_execution import (
    _validate_handoff,
    InstallerSupervisorExecutionError,
)


@pytest.fixture
def descriptors(tmp_path):
    opened = []

    try:
        for index in range(3):
            directory = tmp_path / str(index)
            directory.mkdir()

            opened.append(
                os.open(
                    directory,
                    os.O_RDONLY
                    | os.O_DIRECTORY
                    | os.O_CLOEXEC,
                )
            )

        yield tuple(opened)

    finally:
        for descriptor in opened:
            os.close(descriptor)


@pytest.mark.parametrize(
    "argument",
    [
        "\x00",
        "before\x00",
        "\x00after",
        "before\x00after",
        "a\x00b\x00c",
        "/tmp/path\x00",
        "--argument=\x00",
    ],
)
def test_actual_nul_rejected(argument, descriptors):
    with pytest.raises(
        InstallerSupervisorExecutionError,
        match="Invalid installer supervisor handoff",
    ):
        _validate_handoff(
            ("/usr/bin/bwrap", argument),
            descriptors,
            300,
        )


@pytest.mark.parametrize(
    "argument",
    [
        r"\x00",
        r"literal\x00text",
        "ordinary",
        "/tmp/example",
        "--argument=value",
    ],
)
def test_valid_argument_accepted(argument, descriptors):
    _validate_handoff(
        ("/usr/bin/bwrap", argument),
        descriptors,
        300,
    )


@pytest.mark.parametrize(
    "timeout",
    [0, -1, 1801, True, None, "300"],
)
def test_invalid_timeout_rejected(timeout, descriptors):
    with pytest.raises(
        InstallerSupervisorExecutionError
    ):
        _validate_handoff(
            ("/usr/bin/bwrap", "--"),
            descriptors,
            timeout,
        )


@pytest.mark.parametrize(
    "timeout",
    [1, 300, 1800],
)
def test_valid_timeout_accepted(timeout, descriptors):
    _validate_handoff(
        ("/usr/bin/bwrap", "--"),
        descriptors,
        timeout,
    )

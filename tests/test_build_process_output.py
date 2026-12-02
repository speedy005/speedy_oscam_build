"""Offline output tests using local pipes, not builds."""

import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.process_output import (
    collect_process_output,
    ProcessOutputError,
)


def test_output_lines_and_final_fragment():
    read_fd, write_fd = os.pipe()

    try:
        os.write(write_fd, b"first\nsecond")
        os.close(write_fd)
        write_fd = None

        with os.fdopen(read_fd, "rb") as stream:
            read_fd = None
            output = []
            finish = Mock()

            collect_process_output(
                SimpleNamespace(stdout=stream),
                output.append,
                lambda: True,
                finish,
            )

            assert output == ["first\n", "second"]
            finish.assert_called_once()
            assert os.get_blocking(stream.fileno())

    finally:
        if read_fd is not None:
            os.close(read_fd)
        if write_fd is not None:
            os.close(write_fd)


def test_inherited_pipe_cannot_block_forever():
    read_fd, write_fd = os.pipe()

    try:
        with os.fdopen(read_fd, "rb") as stream:
            finish = Mock()

            with pytest.raises(
                ProcessOutputError,
                match="remained open",
            ):
                collect_process_output(
                    SimpleNamespace(stdout=stream),
                    Mock(),
                    lambda: True,
                    finish,
                    drain_seconds=0.01,
                )

            finish.assert_called_once()
            assert os.get_blocking(stream.fileno())

    finally:
        os.close(write_fd)


def test_invalid_utf8_is_replaced():
    read_fd, write_fd = os.pipe()
    os.write(write_fd, b"invalid: \xff\n")
    os.close(write_fd)

    with os.fdopen(read_fd, "rb") as stream:
        output = []

        collect_process_output(
            SimpleNamespace(stdout=stream),
            output.append,
            lambda: True,
            Mock(),
        )

        assert output == ["invalid: \ufffd\n"]


def test_missing_output_rejected():
    with pytest.raises(ProcessOutputError):
        collect_process_output(
            SimpleNamespace(stdout=None),
            Mock(),
            Mock(),
            Mock(),
        )


@pytest.mark.parametrize("seconds", [
    0, -1, float("inf"), float("nan")
])
def test_invalid_drain_timeout(seconds):
    with pytest.raises(ValueError):
        collect_process_output(
            SimpleNamespace(stdout=None),
            Mock(),
            Mock(),
            Mock(),
            drain_seconds=seconds,
        )

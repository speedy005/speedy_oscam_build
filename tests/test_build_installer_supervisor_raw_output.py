"""Raw supervisor output tests without external processes."""

import os
from types import SimpleNamespace

import pytest

from app.core.process_output import (
    collect_process_output,
    ProcessOutputError,
)

from installer.runtime_scheme_capture import (
    RuntimeSchemeCapture,
    RuntimeSchemeCaptureError,
)

from installer.runtime_scheme_report import (
    MAX_REPORT_BYTES,
)


def collect(payload, callback, *, raw_output):
    read_fd, write_fd = os.pipe()

    try:
        if payload:
            assert os.write(
                write_fd, payload
            ) == len(payload)
    finally:
        os.close(write_fd)

    with os.fdopen(read_fd, "rb") as stream:
        collect_process_output(
            SimpleNamespace(stdout=stream),
            callback,
            lambda: True,
            lambda: None,
            raw_output=raw_output,
        )

        assert os.get_blocking(
            stream.fileno()
        ) is True


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"{}\n",
        b"abc",
        b"\xff\xfe\n",
        b"\x00\r\n",
        b"a\nb\nc\n",
        bytes(range(256)),
        b"x" * 4096,
    ],
)
def test_exact_raw_bytes(payload):
    received = []

    collect(
        payload,
        received.append,
        raw_output=True,
    )

    assert b"".join(received) == payload

    assert all(
        type(chunk) is bytes
        and 0 < len(chunk) <= 4096
        for chunk in received
    )


@pytest.mark.parametrize(
    "payload, expected",
    [
        (b"", ""),
        (b"abc", "abc"),
        (b"abc\n", "abc\n"),
        (b"\xff\n", "\ufffd\n"),
        (b"a\nb\n", "a\nb\n"),
        (b"\xc3\xa4\n", "\u00e4\n"),
    ],
)
def test_legacy_text_output(payload, expected):
    received = []

    collect(
        payload,
        received.append,
        raw_output=False,
    )

    assert "".join(received) == expected

    assert all(
        type(chunk) is str
        for chunk in received
    )


@pytest.mark.parametrize(
    "mode",
    [None, 0, 1, "true", [], {}],
)
def test_invalid_raw_mode(mode):
    with pytest.raises(
        ValueError,
        match="Invalid raw output mode",
    ):
        collect(
            b"test",
            lambda chunk: None,
            raw_output=mode,
        )


@pytest.mark.parametrize(
    "payload",
    [
        b"{}\n{}\n",
        b"{}\nextra",
        b"\x00",
        b"\r",
    ],
)
def test_capture_rejects_invalid_output(payload):
    capture = RuntimeSchemeCapture()

    with pytest.raises(
        RuntimeSchemeCaptureError
    ):
        collect(
            payload,
            capture.append,
            raw_output=True,
        )

    assert capture.state == "failed"
    assert capture.size == 0


def test_capture_receives_original_bytes():
    capture = RuntimeSchemeCapture()

    collect(
        b'{"version":1}\n',
        capture.append,
        raw_output=True,
    )

    assert capture.state == "collecting"
    assert capture.size == len(
        b'{"version":1}\n'
    )

    capture.abort()

    assert capture.size == 0
    assert capture.state == "failed"


def test_capture_cumulative_limit():
    capture = RuntimeSchemeCapture()

    remaining = MAX_REPORT_BYTES

    while remaining:
        size = min(remaining, 4096)

        collect(
            b"x" * size,
            capture.append,
            raw_output=True,
        )

        remaining -= size

    assert capture.size == MAX_REPORT_BYTES

    with pytest.raises(
        RuntimeSchemeCaptureError,
        match="limit exceeded",
    ):
        collect(
            b"x",
            capture.append,
            raw_output=True,
        )

    assert capture.size == 0
    assert capture.state == "failed"


def test_callback_failure_restores_descriptor():
    read_fd, write_fd = os.pipe()

    try:
        os.write(write_fd, b"test")
    finally:
        os.close(write_fd)

    def reject(chunk):
        raise RuntimeError("Test callback failure")

    with os.fdopen(read_fd, "rb") as stream:
        with pytest.raises(
            RuntimeError,
            match="Test callback failure",
        ):
            collect_process_output(
                SimpleNamespace(stdout=stream),
                reject,
                lambda: True,
                lambda: None,
                raw_output=True,
            )

        assert os.get_blocking(
            stream.fileno()
        ) is True


def test_abort_rejects_output():
    read_fd, write_fd = os.pipe()
    os.close(write_fd)

    with os.fdopen(read_fd, "rb") as stream:
        with pytest.raises(ProcessOutputError):
            collect_process_output(
                SimpleNamespace(stdout=stream),
                lambda chunk: None,
                lambda: True,
                lambda: None,
                abort_requested=lambda: True,
                raw_output=True,
            )

        assert os.get_blocking(
            stream.fileno()
        ) is True


def test_supervisor_rejects_invalid_mode():
    from app.core.process_supervisor_output import (
        collect_supervisor_output,
    )

    with pytest.raises(
        ValueError,
        match="Invalid raw output mode",
    ):
        collect_supervisor_output(
            None,
            lambda chunk: None,
            raw_output=1,
        )


@pytest.mark.parametrize(
    "raw_output",
    [False, True],
)
def test_open_pipe_timeout(raw_output):
    read_fd, write_fd = os.pipe()

    try:
        with os.fdopen(read_fd, "rb") as stream:
            with pytest.raises(
                ProcessOutputError,
                match="Output pipe remained open",
            ):
                collect_process_output(
                    SimpleNamespace(stdout=stream),
                    lambda chunk: None,
                    lambda: True,
                    lambda: None,
                    drain_seconds=0.01,
                    raw_output=raw_output,
                )

            assert os.get_blocking(
                stream.fileno()
            ) is True

    finally:
        os.close(write_fd)


def test_default_mode_remains_text():
    read_fd, write_fd = os.pipe()

    try:
        os.write(write_fd, b"legacy\n")
    finally:
        os.close(write_fd)

    received = []

    with os.fdopen(read_fd, "rb") as stream:
        collect_process_output(
            SimpleNamespace(stdout=stream),
            received.append,
            lambda: True,
            lambda: None,
        )

    assert received == ["legacy\n"]

"""Verify supervisor raw forwarding without external processes."""

import os
from threading import RLock
from types import SimpleNamespace

import pytest

from app.core import process_supervisor_output as output

from installer.runtime_scheme_capture import (
    RuntimeSchemeCapture,
    RuntimeSchemeCaptureError,
)


@pytest.fixture
def owner():
    return SimpleNamespace(
        _lock=RLock(),
        state="released",
        process=SimpleNamespace(
            pid=12345,
            returncode=None,
        ),
        registered=SimpleNamespace(
            registration=SimpleNamespace(pid=12345),
            identity=SimpleNamespace(pid=12345),
        ),
        handle=SimpleNamespace(closed=False),
    )


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"{}\n",
        b"abc",
        b"\xff\xfe",
        b"\x00",
        b"\r\n",
        bytes(range(256)),
        b"x" * 4096,
    ],
)
def test_original_bytes_forwarded(
    monkeypatch, owner, payload
):
    received = []
    calls = []

    monkeypatch.setattr(
        output,
        "supervisor_exited",
        lambda process: True,
    )

    def collect(
        process, callback, exited, on_exit, **kwargs
    ):
        assert process is owner.process
        assert kwargs["raw_output"] is True
        assert exited() is True
        assert on_exit() is None

        calls.append(process)

        if payload:
            callback(payload)

    monkeypatch.setattr(
        output,
        "collect_process_output",
        collect,
    )

    output.collect_supervisor_output(
        owner,
        received.append,
        raw_output=True,
    )

    assert len(calls) == 1
    assert b"".join(received) == payload


@pytest.mark.parametrize(
    "explicit",
    [False, True],
)
def test_legacy_interface(
    monkeypatch, owner, explicit
):
    received = []

    monkeypatch.setattr(
        output,
        "supervisor_exited",
        lambda process: True,
    )

    def collect(
        process, callback, exited, on_exit, **kwargs
    ):
        assert "raw_output" not in kwargs
        callback("legacy\n")

    monkeypatch.setattr(
        output,
        "collect_process_output",
        collect,
    )

    options = (
        {"raw_output": False}
        if explicit else {}
    )

    output.collect_supervisor_output(
        owner,
        received.append,
        **options,
    )

    assert received == ["legacy\n"]


@pytest.mark.parametrize(
    "damage",
    [
        "state",
        "process",
        "registration",
        "handle",
        "closed",
        "pid",
        "identity",
        "returncode",
    ],
)
def test_invalid_owner_rejected(
    monkeypatch, owner, damage
):
    if damage == "state":
        owner.state = "registered"
    elif damage == "process":
        owner.process = None
    elif damage == "registration":
        owner.registered = None
    elif damage == "handle":
        owner.handle = None
    elif damage == "closed":
        owner.handle.closed = True
    elif damage == "pid":
        owner.registered.registration.pid = 12346
    elif damage == "identity":
        owner.registered.identity.pid = 12346
    elif damage == "returncode":
        owner.process.returncode = 0

    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected output collection")

    monkeypatch.setattr(
        output,
        "collect_process_output",
        forbidden,
    )

    with pytest.raises(output.ProcessOutputError):
        output.collect_supervisor_output(
            owner,
            lambda chunk: None,
            raw_output=True,
        )


@pytest.mark.parametrize(
    "payload",
    [
        b"\x00",
        b"{}\n{}\n",
        b"{}\nextra",
    ],
)
def test_capture_failure_propagates(
    monkeypatch, owner, payload
):
    capture = RuntimeSchemeCapture()

    monkeypatch.setattr(
        output,
        "supervisor_exited",
        lambda process: True,
    )

    def collect(
        process, callback, exited, on_exit, **kwargs
    ):
        assert kwargs["raw_output"] is True
        callback(payload)

    monkeypatch.setattr(
        output,
        "collect_process_output",
        collect,
    )

    with pytest.raises(RuntimeSchemeCaptureError):
        output.collect_supervisor_output(
            owner,
            capture.append,
            raw_output=True,
        )

    assert capture.state == "failed"
    assert capture.size == 0


def test_real_pipe_through_supervisor(
    monkeypatch, owner
):
    payload = b'{"version":1}\n'

    read_fd, write_fd = os.pipe()

    try:
        assert os.write(
            write_fd, payload
        ) == len(payload)
    finally:
        os.close(write_fd)

    capture = RuntimeSchemeCapture()

    monkeypatch.setattr(
        output,
        "supervisor_exited",
        lambda process: True,
    )

    with os.fdopen(read_fd, "rb") as stream:
        owner.process.stdout = stream

        output.collect_supervisor_output(
            owner,
            capture.append,
            raw_output=True,
        )

        assert os.get_blocking(
            stream.fileno()
        ) is True

    assert capture.state == "collecting"
    assert capture.size == len(payload)

    capture.abort()

    assert capture.size == 0
    assert capture.state == "failed"


def test_unconfirmed_exit_rejected(
    monkeypatch, owner
):
    monkeypatch.setattr(
        output,
        "supervisor_exited",
        lambda process: False,
    )

    monkeypatch.setattr(
        output,
        "collect_process_output",
        lambda *args, **kwargs: None,
    )

    with pytest.raises(
        output.ProcessOutputError,
        match="termination not observed",
    ):
        output.collect_supervisor_output(
            owner,
            lambda chunk: None,
            raw_output=True,
        )


@pytest.mark.parametrize(
    "damage",
    ["state", "process", "handle"],
)
def test_ownership_change_rejected(
    monkeypatch, owner, damage
):
    monkeypatch.setattr(
        output,
        "supervisor_exited",
        lambda process: True,
    )

    def collect(
        process, callback, exited, on_exit, **kwargs
    ):
        if damage == "state":
            owner.state = "failed"
        elif damage == "process":
            owner.process = None
        elif damage == "handle":
            owner.handle.closed = True

        exited()

    monkeypatch.setattr(
        output,
        "collect_process_output",
        collect,
    )

    with pytest.raises(
        output.ProcessOutputError,
        match="ownership changed",
    ):
        output.collect_supervisor_output(
            owner,
            lambda chunk: None,
            raw_output=True,
        )



def test_invalid_utf8_forwarded_and_rejected(
    monkeypatch, owner, tmp_path
):
    import sys

    from installer.bootstrap_target import BootstrapTargets
    from installer.runtime_scheme_report import RuntimeSchemeReportError

    root = tmp_path / "program" / ".venv"
    version = tuple(sys.version_info[:3])
    site = (
        root / "lib"
        / f"python{version[0]}.{version[1]}"
        / "site-packages"
    )

    targets = BootstrapTargets(
        environment_root=root,
        purelib=site,
        platlib=site,
        scripts=root / "bin",
        data=root,
        headers_root=root / "include",
        python_version=version,
    )

    capture = RuntimeSchemeCapture()
    received = []

    monkeypatch.setattr(
        output,
        "supervisor_exited",
        lambda process: True,
    )

    def collect(
        process, callback, exited, on_exit, **kwargs
    ):
        assert kwargs["raw_output"] is True
        callback(b"\xff")
        callback(b"\n")

    monkeypatch.setattr(
        output,
        "collect_process_output",
        collect,
    )

    def receive(chunk):
        assert type(chunk) is bytes
        received.append(chunk)
        capture.append(chunk)

    output.collect_supervisor_output(
        owner,
        receive,
        raw_output=True,
    )

    assert received == [b"\xff", b"\n"]
    assert capture.state == "collecting"
    assert capture.size == 2

    with pytest.raises(
        RuntimeSchemeReportError,
        match="Invalid runtime report encoding",
    ) as error:
        capture.finish(targets)

    assert isinstance(
        error.value.__cause__,
        UnicodeDecodeError,
    )

    assert capture.state == "failed"
    assert capture.size == 0

    with pytest.raises(RuntimeSchemeCaptureError):
        capture.finish(targets)

    with pytest.raises(RuntimeSchemeCaptureError):
        capture.append(b"{}\n")

"""Offline regression tests for gated supervisor descriptors."""

import os
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from app.core import process_supervisor_start as start
from app.core.process_supervisor_launch import (
    SupervisorLaunchError,
)
from installer.process_isolation import (
    ProcessIsolationError,
    require_production_isolation,
)


@pytest.fixture
def harness(monkeypatch, tmp_path):
    events = []
    calls = []

    with ExitStack() as resources:
        def directory():
            fd = os.open(
                tmp_path,
                os.O_RDONLY
                | os.O_DIRECTORY
                | os.O_CLOEXEC,
            )
            resources.callback(os.close, fd)
            return fd

        report_fd = directory()
        control_fd = directory()
        gate_fd = directory()

        child_fds = tuple(
            directory() for _ in range(3)
        )

        legacy_fd = directory()

        class Resource:
            def __init__(self, name, fd=None):
                self.name = name
                self.child_fd = fd
                self.closed = False

            def __enter__(self):
                events.append(
                    self.name + ":enter"
                )
                return self

            def __exit__(self, *args):
                self.closed = True
                events.append(
                    self.name + ":close"
                )

            def child_started(self):
                events.append(
                    self.name + ":started"
                )

            def bind_process(self, process):
                events.append("receiver:bind")

            def wrapped_command(self, command):
                events.append("gate:wrap")
                return tuple(command)

            def release(self):
                events.append("gate:release")

            def close(self):
                self.closed = True
                events.append(
                    self.name + ":close"
                )

        receiver = Resource(
            "receiver", report_fd
        )

        channel = Resource(
            "channel", control_fd
        )

        gate = Resource(
            "gate", gate_fd
        )

        handle = Resource("handle")

        process = SimpleNamespace(stdout=None, 
            pid=12345,
            returncode=None,
        )

        registered = SimpleNamespace(
            identity=object()
        )

        def popen(command, **kwargs):
            events.append("popen")
            calls.append(
                (tuple(command), kwargs)
            )
            return process

        def register(root, reservation, child):
            assert child is process
            events.append("register")
            return registered

        def process_handle(identity):
            assert identity is registered.identity
            events.append("handle:create")
            return handle

        monkeypatch.setattr(
            start,
            "SupervisorReportReceiver",
            lambda: receiver,
        )

        monkeypatch.setattr(
            start,
            "SupervisorChannel",
            lambda: channel,
        )

        monkeypatch.setattr(
            start,
            "ProcessStartGate",
            lambda: gate,
        )

        monkeypatch.setattr(
            start.subprocess,
            "Popen",
            popen,
        )

        monkeypatch.setattr(
            start,
            "register_supervisor",
            register,
        )

        monkeypatch.setattr(
            start,
            "ProcessHandle",
            process_handle,
        )

        owner = start.ProtectedSupervisorStart()

        resources.callback(owner.close)

        def prepare(**kwargs):
            return owner.prepare(
                tmp_path,
                object(),
                ("/usr/bin/true",),
                workdir=tmp_path,
                **kwargs,
            )

        yield SimpleNamespace(
            owner=owner,
            prepare=prepare,
            events=events,
            calls=calls,
            receiver=receiver,
            channel=channel,
            gate=gate,
            handle=handle,
            process=process,
            child_fds=child_fds,
            legacy_fd=legacy_fd,
            base_fds=(
                report_fd,
                control_fd,
                gate_fd,
            ),
            tmp_path=tmp_path,
        )


def cli_descriptors(command):
    boundary = command.index("--")
    arguments = command[:boundary]

    return tuple(
        int(arguments[index + 1])
        for index, value in enumerate(arguments)
        if value == "--child-fd"
    )


def assert_rejected(harness):
    assert harness.calls == []
    assert harness.owner.process is None
    assert harness.owner.state == "failed"
    assert harness.receiver.closed
    assert harness.channel.closed
    assert harness.gate.closed
    assert "register" not in harness.events
    assert "gate:release" not in harness.events


@pytest.mark.parametrize("count", range(4))
def test_exact_child_forwarding(harness, count):
    selected = harness.child_fds[:count]

    assert harness.prepare(
        child_fds=selected
    ) is harness.owner

    assert harness.owner.state == "registered"
    assert len(harness.calls) == 1

    command, options = harness.calls[0]

    assert cli_descriptors(command) == selected

    assert options["pass_fds"] == (
        harness.base_fds + selected
    )

    assert options["shell"] is False
    assert options["close_fds"] is True
    assert options["start_new_session"] is True

    assert command[-2:] == (
        "--", "/usr/bin/true"
    )

    assert "gate:release" not in harness.events

    for fd in selected:
        assert not os.get_inheritable(fd)


def test_legacy_default(harness):
    harness.prepare()

    command, options = harness.calls[0]

    assert cli_descriptors(command) == ()
    assert options["pass_fds"] == harness.base_fds


@pytest.mark.parametrize("as_list", [False, True])
def test_legacy_inherited_descriptors(
    harness, as_list
):
    inherited = (harness.legacy_fd,)

    if as_list:
        inherited = list(inherited)

    harness.prepare(
        inherited_fds=inherited
    )

    command, options = harness.calls[0]

    assert cli_descriptors(command) == ()

    assert options["pass_fds"] == (
        harness.base_fds
        + (harness.legacy_fd,)
    )


@pytest.mark.parametrize("count", range(4))
def test_separate_descriptor_groups(
    harness, count
):
    selected = harness.child_fds[:count]

    harness.prepare(
        inherited_fds=(harness.legacy_fd,),
        child_fds=selected,
    )

    command, options = harness.calls[0]

    assert cli_descriptors(command) == selected

    assert options["pass_fds"] == (
        harness.base_fds
        + (harness.legacy_fd,)
        + selected
    )


@pytest.mark.parametrize(
    "value",
    [None, [], {}, True, False, "3", 3],
)
def test_invalid_child_collection(harness, value):
    with pytest.raises(SupervisorLaunchError):
        harness.prepare(child_fds=value)

    assert_rejected(harness)


@pytest.mark.parametrize(
    "value",
    [None, True, False, -1, 0, 1, 2, "3", 3.0],
)
def test_invalid_child_descriptor(harness, value):
    with pytest.raises(SupervisorLaunchError):
        harness.prepare(child_fds=(value,))

    assert_rejected(harness)


@pytest.mark.parametrize(
    "kind",
    [
        "duplicate",
        "limit",
        "report",
        "control",
        "gate",
        "legacy_overlap",
    ],
)
def test_descriptor_overlap(harness, kind):
    fd = harness.child_fds[0]
    options = {}

    if kind == "duplicate":
        selected = (fd, fd)

    elif kind == "limit":
        selected = (
            *harness.child_fds,
            harness.legacy_fd,
        )

    elif kind == "report":
        selected = (harness.base_fds[0],)

    elif kind == "control":
        selected = (harness.base_fds[1],)

    elif kind == "gate":
        selected = (harness.base_fds[2],)

    else:
        selected = (fd,)
        options["inherited_fds"] = (fd,)

    with pytest.raises(SupervisorLaunchError):
        harness.prepare(
            child_fds=selected,
            **options,
        )

    assert_rejected(harness)


@pytest.mark.parametrize(
    "value",
    [None, True, False, 3, "3", {}],
)
def test_invalid_legacy_collection(
    harness, value
):
    with pytest.raises(start.SupervisorStartError):
        harness.prepare(inherited_fds=value)

    assert_rejected(harness)


def test_inheritable_child_rejected(harness):
    fd = harness.child_fds[0]

    os.set_inheritable(fd, True)

    try:
        with pytest.raises(SupervisorLaunchError):
            harness.prepare(child_fds=(fd,))
    finally:
        os.set_inheritable(fd, False)

    assert_rejected(harness)


def test_closed_child_rejected(harness):
    fd = os.dup(harness.child_fds[0])
    os.close(fd)

    with pytest.raises(SupervisorLaunchError):
        harness.prepare(child_fds=(fd,))

    assert_rejected(harness)


def test_regular_file_rejected(harness):
    path = harness.tmp_path / "regular-file"

    path.write_bytes(b"offline-test")

    fd = os.open(
        path,
        os.O_RDONLY | os.O_CLOEXEC,
    )

    try:
        with pytest.raises(SupervisorLaunchError):
            harness.prepare(child_fds=(fd,))
    finally:
        os.close(fd)

    assert_rejected(harness)


def test_pipe_rejected(harness):
    reader, writer = os.pipe2(os.O_CLOEXEC)

    try:
        with pytest.raises(SupervisorLaunchError):
            harness.prepare(child_fds=(reader,))
    finally:
        os.close(reader)
        os.close(writer)

    assert_rejected(harness)


def test_registration_before_release(harness):
    harness.prepare(
        child_fds=harness.child_fds
    )

    events = harness.events

    assert (
        events.index("popen")
        < events.index("register")
        < events.index("handle:create")
        < events.index("receiver:bind")
    )

    assert "gate:release" not in events

    harness.owner.release()

    assert harness.owner.state == "released"

    assert (
        events.index("receiver:bind")
        < events.index("gate:release")
    )


def test_duplicate_prepare_rejected(harness):
    harness.prepare(
        child_fds=harness.child_fds
    )

    with pytest.raises(start.SupervisorStartError):
        harness.prepare()

    assert len(harness.calls) == 1


def test_launcher_failure_cleanup(
    harness, monkeypatch
):
    def reject(*args, **kwargs):
        raise SupervisorLaunchError(
            "Simulated launcher failure."
        )

    monkeypatch.setattr(
        start,
        "supervisor_command",
        reject,
    )

    with pytest.raises(
        SupervisorLaunchError,
        match="Simulated launcher failure",
    ):
        harness.prepare(
            child_fds=harness.child_fds
        )

    assert_rejected(harness)


def test_spawn_failure_cleanup(
    harness, monkeypatch
):
    def reject(*args, **kwargs):
        raise OSError(
            "Simulated spawn failure."
        )

    monkeypatch.setattr(
        start.subprocess,
        "Popen",
        reject,
    )

    with pytest.raises(
        OSError,
        match="Simulated spawn failure",
    ):
        harness.prepare(
            child_fds=harness.child_fds
        )

    assert_rejected(harness)


def test_registration_failure_retains_process(
    harness, monkeypatch
):
    def reject(*args, **kwargs):
        raise RuntimeError(
            "Simulated registration failure."
        )

    monkeypatch.setattr(
        start,
        "register_supervisor",
        reject,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated registration failure",
    ):
        harness.prepare(
            child_fds=harness.child_fds
        )

    assert len(harness.calls) == 1

    assert harness.owner.process is harness.process
    assert harness.owner.state == "failed"

    assert harness.receiver.closed
    assert harness.channel.closed
    assert harness.gate.closed

    assert "gate:release" not in harness.events


def test_child_descriptors_remain_caller_owned(
    harness
):
    harness.prepare(
        child_fds=harness.child_fds
    )

    harness.owner.close()

    for fd in harness.child_fds:
        os.fstat(fd)
        assert not os.get_inheritable(fd)


def test_production_gate_remains_active():
    with pytest.raises(
        ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        require_production_isolation()

"""Regression tests for explicit supervisor descriptor handoff."""

import errno
import os
import signal
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from app.core import process_supervisor_execution as execution

SupervisorError = execution.SupervisorError


@pytest.fixture
def descriptors(tmp_path):
    with ExitStack() as stack:
        result = []

        for index in range(4):
            directory = tmp_path / str(index)
            directory.mkdir()

            fd = os.open(
                directory,
                os.O_RDONLY
                | os.O_DIRECTORY
                | os.O_CLOEXEC,
            )

            stack.callback(os.close, fd)
            result.append(fd)

        yield tuple(result)


def test_empty_collection():
    assert execution.validate_supervisor_pass_fds(()) == ()


@pytest.mark.parametrize("count", [1, 2, 3])
def test_valid_descriptors(descriptors, count):
    selected = descriptors[:count]

    assert (
        execution.validate_supervisor_pass_fds(selected)
        is selected
    )

    for fd in selected:
        assert not os.get_inheritable(fd)


@pytest.mark.parametrize(
    "value",
    [None, [], [3], {}, "3", 3, True, False],
)
def test_invalid_collection(value):
    with pytest.raises(
        SupervisorError,
        match="Invalid supervisor descriptor collection",
    ):
        execution.validate_supervisor_pass_fds(value)


@pytest.mark.parametrize(
    "value",
    [None, True, False, -1, 0, 1, 2, "3", 3.0],
)
def test_invalid_descriptor(value):
    with pytest.raises(
        SupervisorError,
        match="Invalid supervisor child descriptor",
    ):
        execution.validate_supervisor_pass_fds((value,))


def test_descriptor_limit(descriptors):
    with pytest.raises(
        SupervisorError,
        match="Supervisor descriptor limit exceeded",
    ):
        execution.validate_supervisor_pass_fds(
            descriptors
        )


def test_duplicate_descriptor(descriptors):
    fd = descriptors[0]

    with pytest.raises(
        SupervisorError,
        match="Duplicate supervisor child descriptor",
    ):
        execution.validate_supervisor_pass_fds(
            (fd, fd)
        )


def test_closed_descriptor(tmp_path):
    fd = os.open(
        tmp_path,
        os.O_RDONLY | os.O_DIRECTORY,
    )

    os.close(fd)

    with pytest.raises(
        SupervisorError,
        match="Supervisor child descriptor unavailable",
    ):
        execution.validate_supervisor_pass_fds((fd,))


def test_inheritable_descriptor(descriptors):
    fd = descriptors[0]

    os.set_inheritable(fd, True)

    try:
        with pytest.raises(
            SupervisorError,
            match="Unexpected inheritable child descriptor",
        ):
            execution.validate_supervisor_pass_fds((fd,))

        assert os.get_inheritable(fd)

    finally:
        os.set_inheritable(fd, False)


def test_fstat_failure(monkeypatch, descriptors):
    def fail(fd):
        raise OSError(errno.EBADF, "invalid descriptor")

    with monkeypatch.context() as patch:
        patch.setattr(execution.os, "fstat", fail)

        with pytest.raises(
            SupervisorError,
            match="Supervisor child descriptor unavailable",
        ) as error:
            execution.validate_supervisor_pass_fds(
                descriptors[:1]
            )

    assert isinstance(error.value.__cause__, OSError)


def test_inheritability_check_failure(
    monkeypatch, descriptors
):
    def fail(fd):
        raise OSError(errno.EBADF, "invalid descriptor")

    with monkeypatch.context() as patch:
        patch.setattr(
            execution.os,
            "get_inheritable",
            fail,
        )

        with pytest.raises(
            SupervisorError,
            match="Supervisor child descriptor unavailable",
        ):
            execution.validate_supervisor_pass_fds(
                descriptors[:1]
            )


@pytest.fixture
def simulated_supervisor(monkeypatch):
    calls = []

    monkeypatch.setattr(
        execution,
        "activate_supervisor_subreaper",
        lambda **kwargs: True,
    )

    monkeypatch.setattr(
        execution,
        "discover_supervisor_children",
        lambda **kwargs: (),
    )

    monkeypatch.setattr(
        execution.signal,
        "getsignal",
        lambda sig: signal.SIG_DFL,
    )

    def no_children(*args, **kwargs):
        raise ChildProcessError(
            errno.ECHILD,
            "No child processes",
        )

    monkeypatch.setattr(
        execution.os,
        "waitid",
        no_children,
    )

    # Use the original completion type.
    # Do not bypass the production isinstance check.
    completion = execution.SupervisorCompletion(
        reaped_children=(),
        no_children_remaining=True,
    )

    assert isinstance(
        completion,
        execution.SupervisorCompletion,
    )

    monkeypatch.setattr(
        execution,
        "cleanup_supervisor_children",
        lambda **kwargs: completion,
    )

    class FakeChild:
        pid = 12345

        def poll(self):
            return 0

    class FakeTermination:
        def __init__(self, child):
            assert isinstance(child, FakeChild)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def apply(self, state):
            pytest.fail(
                "Unexpected termination request"
            )

    monkeypatch.setattr(
        execution,
        "SupervisorChildTermination",
        FakeTermination,
    )

    def fake_popen(command, **kwargs):
        calls.append((command, kwargs))
        return FakeChild()

    monkeypatch.setattr(
        execution.subprocess,
        "Popen",
        fake_popen,
    )

    return calls


@pytest.mark.parametrize("count", [0, 1, 2, 3])
def test_exact_launch_options(
    simulated_supervisor,
    descriptors,
    count,
):
    selected = descriptors[:count]

    command = (
        "/usr/bin/bwrap",
        "--",
        "/usr/bin/false",
    )

    result = execution.execute_controlled_build(
        command,
        supervisor_pid=os.getpid(),
        reader=SimpleNamespace(
            poll=lambda: None
        ),
        pass_fds=selected,
    )

    expected = {
        "stdin": execution.subprocess.DEVNULL,
        "close_fds": True,
        "shell": False,
    }

    if selected:
        expected["pass_fds"] = selected

    assert simulated_supervisor == [
        (command, expected)
    ]

    assert result.returncode == 0
    assert result.no_children_remaining is True
    assert result.reaped_children == ()
    assert result.stop_reason is None

    for fd in selected:
        os.fstat(fd)
        assert not os.get_inheritable(fd)


def test_legacy_default_launch(
    simulated_supervisor,
):
    command = ("/usr/bin/false",)

    result = execution.execute_controlled_build(
        command,
        supervisor_pid=os.getpid(),
        reader=SimpleNamespace(
            poll=lambda: None
        ),
    )

    assert result.returncode == 0

    assert simulated_supervisor == [
        (
            command,
            {
                "stdin": execution.subprocess.DEVNULL,
                "close_fds": True,
                "shell": False,
            },
        )
    ]


def test_invalid_handoff_prevents_launch(
    simulated_supervisor,
):
    with pytest.raises(SupervisorError):
        execution.execute_controlled_build(
            ("/usr/bin/false",),
            supervisor_pid=os.getpid(),
            reader=SimpleNamespace(
                poll=lambda: None
            ),
            pass_fds=(True,),
        )

    assert simulated_supervisor == []


def test_descriptor_revalidation(
    monkeypatch,
    simulated_supervisor,
    descriptors,
):
    selected = descriptors[:3]

    original = execution.validate_supervisor_pass_fds
    calls = []

    def validate(value):
        calls.append(value)

        if len(calls) == 2:
            raise SupervisorError(
                "Descriptor changed before launch."
            )

        return original(value)

    monkeypatch.setattr(
        execution,
        "validate_supervisor_pass_fds",
        validate,
    )

    with pytest.raises(
        SupervisorError,
        match="Descriptor changed before launch",
    ):
        execution.execute_controlled_build(
            ("/usr/bin/false",),
            supervisor_pid=os.getpid(),
            reader=SimpleNamespace(
                poll=lambda: None
            ),
            pass_fds=selected,
        )

    assert calls == [selected, selected]
    assert simulated_supervisor == []


def test_cancelled_before_launch(
    simulated_supervisor,
    descriptors,
):
    result = execution.execute_controlled_build(
        ("/usr/bin/false",),
        supervisor_pid=os.getpid(),
        reader=SimpleNamespace(
            poll=lambda: "cancelled"
        ),
        pass_fds=descriptors[:3],
    )

    assert result.returncode == 125
    assert result.stop_reason == "cancelled"
    assert result.no_children_remaining is True
    assert simulated_supervisor == []


@pytest.mark.parametrize(
    "scenario",
    ["foreign_type", "unconfirmed", "missing"],
)
def test_invalid_completion_rejected(
    monkeypatch,
    simulated_supervisor,
    descriptors,
    scenario,
):
    if scenario == "foreign_type":
        completion = SimpleNamespace(
            reaped_children=(),
            no_children_remaining=True,
        )

    elif scenario == "unconfirmed":
        completion = execution.SupervisorCompletion(
            reaped_children=(),
            no_children_remaining=False,
        )

    else:
        completion = None

    cleanup_calls = []

    def cleanup(**kwargs):
        cleanup_calls.append(kwargs)
        return completion

    monkeypatch.setattr(
        execution,
        "cleanup_supervisor_children",
        cleanup,
    )

    with pytest.raises(
        SupervisorError,
        match="Child completion not confirmed",
    ):
        execution.execute_controlled_build(
            ("/usr/bin/false",),
            supervisor_pid=os.getpid(),
            reader=SimpleNamespace(
                poll=lambda: None
            ),
            pass_fds=descriptors[:3],
        )

    assert len(simulated_supervisor) == 1
    assert len(cleanup_calls) == 2


def test_production_isolation_still_blocked():
    from installer.process_isolation import (
        ProcessIsolationError,
        require_production_isolation,
    )

    with pytest.raises(
        ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        require_production_isolation()

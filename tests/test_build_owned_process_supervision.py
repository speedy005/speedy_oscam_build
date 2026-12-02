"""Simulated tests for owned installer child supervision."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from installer import owned_process_supervision as supervision


@pytest.fixture
def simulated(monkeypatch):
    state = SimpleNamespace(
        clock=0.0,
        observations=[],
        waits=[],
        sleeps=[],
        signals=[],
        contexts=[],
        returncode=0,
        wait_error=None,
        signal_error=None,
        open_error=None,
    )

    class Process:
        pid = 987654

        def wait(self, *, timeout):
            state.waits.append(timeout)

            if state.wait_error is not None:
                raise state.wait_error

            return state.returncode

    class Reference:
        def observe_exit(self):
            if state.observations:
                value = state.observations.pop(0)

                if isinstance(value, BaseException):
                    raise value

                return value

            return None

        def terminate(self):
            state.signals.append("PIDFD")

            if state.signal_error is not None:
                raise state.signal_error

            return True

    @contextmanager
    def open_reference(pid):
        assert pid == Process.pid

        if state.open_error is not None:
            raise state.open_error

        state.contexts.append("open")

        try:
            yield Reference()
        finally:
            state.contexts.append("close")

    def sleep(seconds):
        assert 0 < seconds <= 0.05

        state.sleeps.append(seconds)
        state.clock += seconds

    monkeypatch.setattr(
        supervision,
        "open_owned_process_reference",
        open_reference,
    )

    monkeypatch.setattr(
        supervision.time,
        "monotonic",
        lambda: state.clock,
    )

    monkeypatch.setattr(
        supervision.time,
        "sleep",
        sleep,
    )

    state.process = Process()

    return state


def evidence(returncode=0, pid=987654):
    return SimpleNamespace(
        pid=pid,
        returncode=returncode,
    )


def run(state, **kwargs):
    return supervision.supervise_owned_process(
        state.process,
        **kwargs,
    )


@pytest.mark.parametrize(
    "returncode", [0, 7, -9]
)
def test_normal_completion(simulated, returncode):
    simulated.returncode = returncode
    simulated.observations = [evidence(returncode)]

    result = run(simulated)

    assert result.pid == 987654
    assert result.returncode == returncode
    assert result.timed_out is False
    assert simulated.waits == [1]
    assert simulated.signals == []
    assert simulated.contexts == ["open", "close"]


def test_delayed_completion(simulated):
    simulated.observations = [
        None, None, evidence()
    ]

    result = run(simulated)

    assert result.returncode == 0
    assert result.timed_out is False
    assert len(simulated.sleeps) == 2
    assert simulated.signals == []


def test_timeout_completion(simulated):
    simulated.returncode = -9

    simulated.observations = (
        [None] * 21 + [evidence(-9)]
    )

    result = run(
        simulated,
        timeout=1,
        cleanup_timeout=1,
    )

    assert result.returncode == -9
    assert result.timed_out is True
    assert simulated.signals == ["PIDFD"]
    assert simulated.waits == [1]
    assert simulated.contexts == ["open", "close"]


def test_unconfirmed_termination(simulated):
    with pytest.raises(
        supervision.OwnedProcessSupervisionError,
        match="recovery required",
    ):
        run(
            simulated,
            timeout=1,
            cleanup_timeout=1,
        )

    assert simulated.signals == ["PIDFD"]
    assert simulated.waits == []
    assert simulated.contexts == ["open", "close"]


def test_signal_failure(simulated):
    simulated.signal_error = PermissionError()

    with pytest.raises(
        supervision.OwnedProcessSupervisionError,
        match="recovery required",
    ):
        run(
            simulated,
            timeout=1,
            cleanup_timeout=1,
        )

    assert simulated.signals == ["PIDFD"]
    assert simulated.waits == []


def test_keyboard_interrupt_cleanup(simulated):
    simulated.returncode = -9

    simulated.observations = [
        KeyboardInterrupt(),
        evidence(-9),
    ]

    with pytest.raises(KeyboardInterrupt):
        run(simulated)

    assert simulated.signals == ["PIDFD"]
    assert simulated.waits == [1]
    assert simulated.contexts == ["open", "close"]


def test_observation_failure_cleanup(simulated):
    simulated.returncode = -9

    simulated.observations = [
        OSError("observation failure"),
        evidence(-9),
    ]

    with pytest.raises(
        OSError,
        match="observation failure",
    ):
        run(simulated)

    assert simulated.signals == ["PIDFD"]
    assert simulated.waits == [1]


def test_interrupt_cleanup_failure(simulated):
    simulated.observations = [
        KeyboardInterrupt(),
    ]

    simulated.signal_error = PermissionError()

    with pytest.raises(
        supervision.OwnedProcessSupervisionError,
        match="recovery required",
    ):
        run(simulated)

    assert simulated.contexts == ["open", "close"]


def test_exit_status_mismatch(simulated):
    simulated.observations = [evidence(7)]

    with pytest.raises(
        supervision.OwnedProcessSupervisionError,
        match="evidence mismatch",
    ):
        run(simulated)

    assert simulated.waits == [1]
    assert simulated.contexts == ["open", "close"]


@pytest.mark.parametrize(
    "observation",
    [
        evidence(pid=123),
        evidence(pid=True),
        evidence(returncode=True),
        evidence(returncode=None),
    ],
)
def test_invalid_exit_evidence(
    simulated, observation
):
    simulated.observations = [observation]

    with pytest.raises(
        supervision.OwnedProcessSupervisionError,
        match="Invalid child exit evidence",
    ):
        run(simulated)

    assert simulated.waits == []
    assert simulated.contexts == ["open", "close"]


@pytest.mark.parametrize(
    "returncode", [None, False, True, "0"]
)
def test_invalid_reaped_status(
    simulated, returncode
):
    simulated.returncode = returncode
    simulated.observations = [evidence()]

    with pytest.raises(
        supervision.OwnedProcessSupervisionError,
        match="evidence mismatch",
    ):
        run(simulated)

    assert simulated.waits == [1]


def test_reaping_failure(simulated):
    simulated.observations = [evidence()]
    simulated.wait_error = OSError()

    with pytest.raises(
        supervision.OwnedProcessSupervisionError,
        match="reaping unconfirmed",
    ):
        run(simulated)

    assert simulated.contexts == ["open", "close"]


def test_reference_failure(simulated):
    simulated.open_error = RuntimeError(
        "reference unavailable"
    )

    with pytest.raises(
        RuntimeError,
        match="reference unavailable",
    ):
        run(simulated)

    assert simulated.waits == []
    assert simulated.signals == []


@pytest.mark.parametrize(
    "value", [None, True, 0, -1, 1801, 1.5, "10"]
)
@pytest.mark.parametrize(
    "parameter", ["timeout", "cleanup_timeout"]
)
def test_invalid_timeout(
    simulated, value, parameter
):
    with pytest.raises(
        supervision.OwnedProcessSupervisionError,
        match="Invalid supervision timeout",
    ):
        run(simulated, **{parameter: value})

    assert simulated.contexts == []
    assert simulated.waits == []
    assert simulated.signals == []

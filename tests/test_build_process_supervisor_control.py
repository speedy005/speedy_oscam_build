"""Deterministic supervisor deadline tests."""

import pytest

from app.core.process_supervisor_control import (
    SupervisorControl,
)


class Clock:
    def __init__(self):
        self.value = 100.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


@pytest.fixture
def environment():
    clock = Clock()

    control = SupervisorControl(
        timeout_seconds=10,
        grace_seconds=2,
        cleanup_seconds=5,
        clock=clock,
    )

    return clock, control


def test_initial_running_state(environment):
    _, control = environment

    state = control.snapshot()

    assert state.phase == "running"
    assert state.reason is None
    assert state.termination_required is False
    assert state.escalation_required is False
    assert state.recovery_required is False


@pytest.mark.parametrize("reason", [
    "cancelled", "shutdown", "parent_lost",
])
def test_stop_request(environment, reason):
    _, control = environment

    assert control.request_stop(reason) is True

    state = control.snapshot()

    assert state.phase == "terminating"
    assert state.reason == reason
    assert state.termination_required is True
    assert state.escalation_required is False


def test_timeout_boundary(environment):
    clock, control = environment

    clock.advance(9.5)
    assert control.snapshot().phase == "running"

    clock.advance(0.5)

    state = control.snapshot()

    assert state.phase == "terminating"
    assert state.reason == "timeout"


def test_escalation_boundary(environment):
    clock, control = environment

    control.request_stop()

    clock.advance(1.5)
    assert control.snapshot().phase == "terminating"

    clock.advance(0.5)

    state = control.snapshot()

    assert state.phase == "escalating"
    assert state.escalation_required is True
    assert state.recovery_required is False


def test_cleanup_deadline(environment):
    clock, control = environment

    control.request_stop()
    clock.advance(7)

    state = control.snapshot()

    assert state.phase == "unresolved"
    assert state.recovery_required is True


def test_repeated_stop_never_extends_deadline(environment):
    clock, control = environment

    assert control.request_stop() is True

    clock.advance(1)

    assert control.request_stop("shutdown") is False

    clock.advance(1)

    assert control.snapshot().phase == "escalating"

    clock.advance(5)

    assert control.snapshot().phase == "unresolved"


def test_first_stop_reason_preserved(environment):
    clock, control = environment

    control.request_stop("shutdown")
    clock.advance(20)

    assert control.snapshot().reason == "shutdown"


def test_late_timeout_observation(environment):
    clock, control = environment

    clock.advance(17)

    state = control.snapshot()

    assert state.reason == "timeout"
    assert state.phase == "unresolved"


def test_timeout_precedes_late_cancellation(environment):
    clock, control = environment

    clock.advance(11)

    assert control.request_stop() is False
    assert control.snapshot().reason == "timeout"


def test_unlimited_build_duration():
    clock = Clock()

    control = SupervisorControl(clock=clock)

    clock.advance(100000)

    assert control.snapshot().phase == "running"

    control.request_stop()

    assert control.snapshot().phase == "terminating"


@pytest.mark.parametrize("value", [
    0, -1, True, "5", float("inf"), float("nan"),
])
@pytest.mark.parametrize("field", [
    "timeout_seconds",
    "grace_seconds",
    "cleanup_seconds",
])
def test_invalid_intervals(field, value):
    with pytest.raises(ValueError):
        SupervisorControl(**{field: value})


@pytest.mark.parametrize("reason", [
    None, "", "timeout", "unknown",
])
def test_invalid_stop_reason(environment, reason):
    _, control = environment

    with pytest.raises(ValueError):
        control.request_stop(reason)

    assert control.snapshot().phase == "running"


def test_backward_clock_refused(environment):
    clock, control = environment

    clock.advance(-1)

    with pytest.raises(RuntimeError):
        control.snapshot()


@pytest.mark.parametrize("value", [
    float("nan"), float("inf"), -1, True,
])
def test_invalid_clock_value(value):
    with pytest.raises(RuntimeError):
        SupervisorControl(clock=lambda: value)


def test_invalid_clock_callback():
    with pytest.raises(TypeError):
        SupervisorControl(clock=None)


def test_deadline_overflow():
    with pytest.raises(RuntimeError):
        SupervisorControl(
            timeout_seconds=1e308,
            clock=lambda: 1e308,
        )


def test_unresolved_state_cannot_be_reset(environment):
    clock, control = environment

    control.request_stop()
    clock.advance(10)

    assert control.snapshot().recovery_required is True

    assert control.request_stop("shutdown") is False

    clock.advance(10)

    assert control.snapshot().recovery_required is True

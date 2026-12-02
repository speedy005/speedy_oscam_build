"""Absolute supervisor cleanup budget tests."""

import pytest

from app.core.process_supervisor_control import (
    SupervisorControl,
)


@pytest.fixture
def environment():
    now = [0.0]

    control = SupervisorControl(
        timeout_seconds=10,
        grace_seconds=2,
        cleanup_seconds=5,
        clock=lambda: now[0],
    )

    return control, now


def test_normal_cleanup_budget(environment):
    control, now = environment

    assert control.remaining_cleanup_budget() == 5

    now[0] = 8

    assert control.remaining_cleanup_budget() == 5


@pytest.mark.parametrize("reason", [
    "cancelled", "shutdown", "parent_lost",
])
def test_stop_budget(environment, reason):
    control, now = environment

    control.request_stop(reason)

    assert control.remaining_cleanup_budget() == 5

    now[0] = 2

    assert control.remaining_cleanup_budget() == 5

    now[0] = 4

    assert control.remaining_cleanup_budget() == 3

    now[0] = 6

    assert control.remaining_cleanup_budget() == 1


@pytest.mark.parametrize("elapsed", [7, 8, 100])
def test_expired_budget(environment, elapsed):
    control, now = environment

    control.request_stop()

    now[0] = elapsed

    with pytest.raises(RuntimeError, match="deadline"):
        control.remaining_cleanup_budget()


def test_timeout_budget(environment):
    control, now = environment

    now[0] = 14

    assert control.remaining_cleanup_budget() == 3
    assert control.snapshot().reason == "timeout"


def test_late_timeout_observation(environment):
    control, now = environment

    now[0] = 16

    assert control.remaining_cleanup_budget() == 1


def test_timeout_deadline_not_extended(environment):
    control, now = environment

    now[0] = 17

    with pytest.raises(RuntimeError, match="deadline"):
        control.remaining_cleanup_budget()


def test_repeated_cancel_does_not_extend(environment):
    control, now = environment

    assert control.request_stop() is True

    now[0] = 5

    assert control.request_stop() is False
    assert control.remaining_cleanup_budget() == 2


def test_shutdown_does_not_extend_cancel(environment):
    control, now = environment

    control.request_stop("cancelled")

    now[0] = 6

    assert control.request_stop("shutdown") is False
    assert control.remaining_cleanup_budget() == 1
    assert control.snapshot().reason == "cancelled"


def test_parent_loss_does_not_extend_shutdown(environment):
    control, now = environment

    control.request_stop("shutdown")

    now[0] = 6

    assert control.request_stop("parent_lost") is False
    assert control.remaining_cleanup_budget() == 1


def test_repeated_reads_do_not_extend(environment):
    control, now = environment

    control.request_stop()

    now[0] = 3

    for _ in range(100):
        assert control.remaining_cleanup_budget() == 4

    now[0] = 6

    assert control.remaining_cleanup_budget() == 1


def test_fractional_remaining_budget(environment):
    control, now = environment

    control.request_stop()

    now[0] = 6.75

    assert control.remaining_cleanup_budget() == 0.25


def test_backward_clock_refused(environment):
    control, now = environment

    now[0] = 3

    control.remaining_cleanup_budget()

    now[0] = 2

    with pytest.raises(RuntimeError, match="backwards"):
        control.remaining_cleanup_budget()


@pytest.mark.parametrize("value", [
    float("nan"),
    float("inf"),
    -1,
    True,
])
def test_invalid_clock_refused(environment, value):
    control, now = environment

    now[0] = value

    with pytest.raises(RuntimeError):
        control.remaining_cleanup_budget()


def test_timeout_precedes_late_cancel(environment):
    control, now = environment

    now[0] = 15

    assert control.request_stop("cancelled") is False
    assert control.remaining_cleanup_budget() == 2
    assert control.snapshot().reason == "timeout"


def test_expired_budget_cannot_be_reopened(environment):
    control, now = environment

    control.request_stop()

    now[0] = 8

    assert control.request_stop("shutdown") is False

    with pytest.raises(RuntimeError, match="deadline"):
        control.remaining_cleanup_budget()

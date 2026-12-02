import pytest

from app.services.download_engine.control import (
    DEFAULT_TIMEOUT_SECONDS,
    MAX_TIMEOUT_SECONDS,
    DownloadControl,
    DownloadControlError,
    DownloadDeadlineExceeded,
    DownloadCancelled,
)


class FakeClock:

    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def test_default_timeout():
    control = DownloadControl(
        clock=FakeClock()
    )

    assert control.remaining_seconds() == (
        DEFAULT_TIMEOUT_SECONDS
    )


def test_remaining_time():
    clock = FakeClock()
    control = DownloadControl(
        60, clock=clock
    )

    clock.advance(15)

    assert control.remaining_seconds() == 45
    assert control.check() == 45


def test_deadline_reached():
    clock = FakeClock()
    control = DownloadControl(
        10, clock=clock
    )

    clock.advance(10)

    with pytest.raises(DownloadDeadlineExceeded):
        control.check()


def test_deadline_exceeded():
    clock = FakeClock()
    control = DownloadControl(
        10, clock=clock
    )

    clock.advance(20)

    assert control.remaining_seconds() == 0

    with pytest.raises(DownloadDeadlineExceeded):
        control.check()


def test_cancel_download():
    control = DownloadControl(
        clock=FakeClock()
    )

    assert not control.cancelled

    control.cancel()

    assert control.cancelled

    with pytest.raises(DownloadCancelled):
        control.check()


def test_repeated_cancel():
    control = DownloadControl(
        clock=FakeClock()
    )

    control.cancel()
    control.cancel()

    assert control.cancelled


def test_cancellation_priority():
    clock = FakeClock()
    control = DownloadControl(
        10, clock=clock
    )

    clock.advance(20)
    control.cancel()

    with pytest.raises(DownloadCancelled):
        control.check()


def test_operation_timeout():
    control = DownloadControl(
        3600, clock=FakeClock()
    )

    assert control.operation_timeout() == 120
    assert control.operation_timeout(15) == 15


def test_operation_timeout_remaining():
    clock = FakeClock()
    control = DownloadControl(
        60, clock=clock
    )

    clock.advance(55)

    assert control.operation_timeout() == 5


def test_operation_timeout_expired():
    clock = FakeClock()
    control = DownloadControl(
        10, clock=clock
    )

    clock.advance(10)

    with pytest.raises(DownloadDeadlineExceeded):
        control.operation_timeout()


def test_guard_normal_stream():
    control = DownloadControl(
        clock=FakeClock()
    )

    assert list(control.guard_chunks(
        [b"abc", b"def"]
    )) == [b"abc", b"def"]


def test_guard_empty_stream():
    control = DownloadControl(
        clock=FakeClock()
    )

    assert list(
        control.guard_chunks([])
    ) == []


def test_guard_cancelled_before_read():
    control = DownloadControl(
        clock=FakeClock()
    )

    def chunks():
        pytest.fail("Stream must not be read.")
        yield b"abc"

    control.cancel()

    with pytest.raises(DownloadCancelled):
        list(control.guard_chunks(chunks()))


def test_guard_cancelled_during_read():
    control = DownloadControl(
        clock=FakeClock()
    )

    def chunks():
        yield b"abc"
        control.cancel()
        yield b"def"

    iterator = control.guard_chunks(chunks())

    assert next(iterator) == b"abc"

    with pytest.raises(DownloadCancelled):
        next(iterator)


def test_guard_timeout_during_read():
    clock = FakeClock()
    control = DownloadControl(
        10, clock=clock
    )

    def chunks():
        yield b"abc"
        clock.advance(11)
        yield b"def"

    iterator = control.guard_chunks(chunks())

    assert next(iterator) == b"abc"

    with pytest.raises(DownloadDeadlineExceeded):
        next(iterator)


def test_guard_timeout_after_final_chunk():
    clock = FakeClock()
    control = DownloadControl(
        10, clock=clock
    )

    def chunks():
        yield b"abc"
        clock.advance(11)

    with pytest.raises(DownloadDeadlineExceeded):
        list(control.guard_chunks(chunks()))


def test_clock_backwards():
    clock = FakeClock()
    control = DownloadControl(
        clock=clock
    )

    clock.advance(-1)

    with pytest.raises(DownloadControlError):
        control.check()


@pytest.mark.parametrize("value", [
    0, -1, True, False,
    None, "60",
    float("nan"),
    float("inf"),
    float("-inf"),
    MAX_TIMEOUT_SECONDS + 1,
])
def test_invalid_timeout(value):
    with pytest.raises(DownloadControlError):
        DownloadControl(
            value, clock=FakeClock()
        )


@pytest.mark.parametrize("value", [
    0, -1, True, False,
    None, "15", 121,
    float("nan"),
    float("inf"),
])
def test_invalid_operation_timeout(value):
    control = DownloadControl(
        clock=FakeClock()
    )

    with pytest.raises(DownloadControlError):
        control.operation_timeout(value)


@pytest.mark.parametrize("value", [
    None, True, "100",
    float("nan"),
    float("inf"),
    float("-inf"),
])
def test_invalid_clock(value):
    with pytest.raises(DownloadControlError):
        DownloadControl(
            clock=lambda: value
        )


def test_maximum_timeout():
    control = DownloadControl(
        MAX_TIMEOUT_SECONDS,
        clock=FakeClock(),
    )

    assert control.check() == MAX_TIMEOUT_SECONDS

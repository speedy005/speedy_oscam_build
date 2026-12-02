import pytest

from app.services.download_engine.progress import (
    DownloadProgress,
    DownloadProgressError,
)

from app.services.download_engine.streaming import (
    MAX_STREAM_BYTES,
)


class FakeClock:

    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def test_initial_progress():
    progress = DownloadProgress(
        1000, clock=FakeClock()
    )

    result = progress.snapshot()

    assert result.percent == 0
    assert result.downloaded_bytes == 0
    assert result.bytes_per_second == 0
    assert result.remaining_seconds is None
    assert not result.transfer_complete


def test_half_complete():
    clock = FakeClock()

    progress = DownloadProgress(
        1000, clock=clock
    )

    clock.advance(5)

    result = progress.update(500)

    assert result.percent == 50
    assert result.elapsed_seconds == 5
    assert result.bytes_per_second == 100
    assert result.remaining_seconds == 5


def test_complete_transfer():
    clock = FakeClock()

    progress = DownloadProgress(
        1000, clock=clock
    )

    clock.advance(10)

    result = progress.update(1000)

    assert result.percent == 100
    assert result.transfer_complete
    assert result.remaining_seconds == 0


def test_multiple_updates():
    clock = FakeClock()

    progress = DownloadProgress(
        1000, clock=clock
    )

    clock.advance(2)
    progress.update(200)

    clock.advance(3)
    result = progress.update(600)

    assert result.percent == 60
    assert result.bytes_per_second == 120
    assert result.remaining_seconds == pytest.approx(
        400 / 120
    )


def test_zero_elapsed_time():
    progress = DownloadProgress(
        1000, clock=FakeClock()
    )

    result = progress.update(500)

    assert result.bytes_per_second == 0
    assert result.remaining_seconds is None


def test_no_data_received():
    clock = FakeClock()

    progress = DownloadProgress(
        1000, clock=clock
    )

    clock.advance(10)

    result = progress.snapshot()

    assert result.percent == 0
    assert result.remaining_seconds is None


def test_maximum_archive_size():
    progress = DownloadProgress(
        MAX_STREAM_BYTES,
        clock=FakeClock(),
    )

    result = progress.update(
        MAX_STREAM_BYTES // 2
    )

    assert result.percent == 50


@pytest.mark.parametrize("size", [
    0, -1, True, False, None,
    1.5, "1000", MAX_STREAM_BYTES + 1,
])
def test_invalid_total_size(size):
    with pytest.raises(DownloadProgressError):
        DownloadProgress(
            size, clock=FakeClock()
        )


@pytest.mark.parametrize("value", [
    -1, 1001, True, False,
    None, 1.5, "500",
])
def test_invalid_progress(value):
    progress = DownloadProgress(
        1000, clock=FakeClock()
    )

    with pytest.raises(DownloadProgressError):
        progress.update(value)

    assert progress.snapshot().downloaded_bytes == 0


def test_progress_cannot_decrease():
    progress = DownloadProgress(
        1000, clock=FakeClock()
    )

    progress.update(500)

    with pytest.raises(DownloadProgressError):
        progress.update(400)

    assert progress.snapshot().downloaded_bytes == 500


def test_same_progress_allowed():
    progress = DownloadProgress(
        1000, clock=FakeClock()
    )

    progress.update(500)

    assert progress.update(500).percent == 50


def test_clock_cannot_move_backwards():
    clock = FakeClock()

    progress = DownloadProgress(
        1000, clock=clock
    )

    clock.advance(-1)

    with pytest.raises(DownloadProgressError):
        progress.update(500)


@pytest.mark.parametrize("value", [
    float("nan"),
    float("inf"),
    float("-inf"),
    None,
    True,
    "100",
])
def test_invalid_clock(value):
    with pytest.raises(DownloadProgressError):
        DownloadProgress(
            1000, clock=lambda: value
        )


def test_snapshot_after_idle_time():
    clock = FakeClock()

    progress = DownloadProgress(
        1000, clock=clock
    )

    clock.advance(5)
    progress.update(500)

    clock.advance(5)
    result = progress.snapshot()

    assert result.bytes_per_second == 50
    assert result.remaining_seconds == 10

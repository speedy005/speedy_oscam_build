"""Offline supervisor control channel tests."""

import os

import pytest

from app.core import process_supervisor_channel as module


@pytest.fixture
def channel():
    with module.SupervisorChannel() as parent:
        fd = os.dup(parent.child_fd)

        with module.SupervisorControlReader(fd) as reader:
            parent.child_started()
            yield parent, reader


def test_idle_channel_is_nonblocking(channel):
    _, reader = channel

    assert reader.poll() is None
    assert reader.poll() is None


@pytest.mark.parametrize("reason", [
    "cancelled", "shutdown",
])
def test_stop_delivery(channel, reason):
    parent, reader = channel

    assert parent.request_stop(reason) is True
    assert reader.poll() == reason


def test_stop_request_is_one_shot(channel):
    parent, reader = channel

    assert parent.request_stop() is True
    assert parent.request_stop("shutdown") is False

    assert reader.poll() == "cancelled"


def test_stop_reason_is_retained(channel):
    parent, reader = channel

    parent.request_stop("shutdown")

    assert reader.poll() == "shutdown"
    assert reader.poll() == "shutdown"


def test_parent_disconnect_detected(channel):
    parent, reader = channel

    parent.close()

    assert reader.poll() == "parent_lost"


def test_stop_survives_parent_disconnect(channel):
    parent, reader = channel

    parent.request_stop()
    parent.close()

    assert reader.poll() == "cancelled"


def test_parent_disconnect_retained(channel):
    parent, reader = channel

    parent.close()

    assert reader.poll() == "parent_lost"
    assert reader.poll() == "parent_lost"


def test_descriptor_not_inheritable(channel):
    parent, reader = channel

    assert os.get_inheritable(
        parent._write_fd
    ) is False

    assert os.get_inheritable(
        reader._fd
    ) is False


def test_descriptors_nonblocking(channel):
    parent, reader = channel

    assert os.get_blocking(
        parent._write_fd
    ) is False

    assert os.get_blocking(
        reader._fd
    ) is False


def test_request_before_child_start_refused():
    with module.SupervisorChannel() as parent:
        with pytest.raises(module.SupervisorChannelError):
            parent.request_stop()


def test_duplicate_child_start_refused(channel):
    parent, _ = channel

    with pytest.raises(module.SupervisorChannelError):
        parent.child_started()


def test_child_descriptor_unavailable_after_start(channel):
    parent, _ = channel

    with pytest.raises(module.SupervisorChannelError):
        _ = parent.child_fd


def test_request_after_close_refused(channel):
    parent, _ = channel

    parent.close()

    with pytest.raises(module.SupervisorChannelError):
        parent.request_stop()


def test_poll_after_close_refused(channel):
    _, reader = channel

    reader.close()

    with pytest.raises(module.SupervisorChannelError):
        reader.poll()


def test_reader_disconnect_blocks_delivery(channel):
    parent, reader = channel

    reader.close()

    with pytest.raises(module.SupervisorChannelError):
        parent.request_stop()


def test_close_is_idempotent(channel):
    parent, reader = channel

    parent.close()
    parent.close()

    reader.close()
    reader.close()


@pytest.mark.parametrize("reason", [
    None, "", "timeout", "unknown",
])
def test_invalid_stop_reason(channel, reason):
    parent, reader = channel

    with pytest.raises(ValueError):
        parent.request_stop(reason)

    assert reader.poll() is None


@pytest.mark.parametrize("payload", [
    b"X", b"CC", b"CS", b"SC", b"SS",
])
def test_invalid_control_message(channel, payload):
    parent, reader = channel

    os.write(parent._write_fd, payload)

    with pytest.raises(module.SupervisorChannelError):
        reader.poll()


@pytest.mark.parametrize("fd", [
    None, True, -1, 0, 1, 2,
])
def test_invalid_reader_descriptor(fd):
    with pytest.raises(ValueError):
        module.SupervisorControlReader(fd)


def test_failed_write_is_not_confirmed(channel, monkeypatch):
    parent, _ = channel

    monkeypatch.setattr(
        module.os,
        "write",
        lambda fd, payload: 0,
    )

    with pytest.raises(module.SupervisorChannelError):
        parent.request_stop()

    assert parent._sent is False


def test_read_error_is_not_completion(channel, monkeypatch):
    _, reader = channel

    def fail(*args):
        raise OSError("Read failed")

    monkeypatch.setattr(module.os, "read", fail)

    with pytest.raises(module.SupervisorChannelError):
        reader.poll()

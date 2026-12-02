"""Offline tests: no actual build command execution."""

import os
import sys
from unittest.mock import Mock

import pytest

from app.core import process_start_gate as gate


COMMAND = ("make", "-j4", "all")


@pytest.fixture
def exec_mock(monkeypatch):
    execute = Mock(
        side_effect=OSError("Simulated exec")
    )

    monkeypatch.setattr(
        gate.os, "execvp", execute
    )

    return execute


def test_initial_state():
    with gate.ProcessStartGate() as control:
        assert control.state == "waiting"


def test_descriptors_not_inheritable():
    with gate.ProcessStartGate() as control:
        assert not os.get_inheritable(
            control.child_fd
        )

        assert not os.get_inheritable(
            control._write_fd
        )


def test_wrapped_command():
    with gate.ProcessStartGate() as control:
        command = control.wrapped_command(
            COMMAND
        )

        assert command[0] == sys.executable
        assert command[1:4] == ("-I", "-S", "-B")
        assert command[4].endswith(
            "process_start_gate.py"
        )
        assert command[5] == str(
            control.child_fd
        )
        assert command[6:] == COMMAND


def test_release_requires_child_started():
    with gate.ProcessStartGate() as control:
        with pytest.raises(
            gate.ProcessStartGateError
        ):
            control.release()

        assert control.state == "waiting"


def test_release_token():
    with gate.ProcessStartGate() as control:
        child = os.dup(control.child_fd)

        try:
            control.child_started()
            control.release()

            assert control.state == "released"
            assert os.read(child, 2) == b"R"
            assert os.read(child, 2) == b""

        finally:
            os.close(child)


def test_abort_closes_pipe():
    with gate.ProcessStartGate() as control:
        child = os.dup(control.child_fd)

        try:
            control.child_started()
            control.close()

            assert control.state == "aborted"
            assert os.read(child, 2) == b""

        finally:
            os.close(child)


def test_release_only_once():
    with gate.ProcessStartGate() as control:
        child = os.dup(control.child_fd)

        try:
            control.child_started()
            control.release()

            with pytest.raises(
                gate.ProcessStartGateError
            ):
                control.release()

        finally:
            os.close(child)


def test_release_after_abort():
    with gate.ProcessStartGate() as control:
        control.close()

        with pytest.raises(
            gate.ProcessStartGateError
        ):
            control.release()


def test_duplicate_child_started():
    with gate.ProcessStartGate() as control:
        control.child_started()

        with pytest.raises(
            gate.ProcessStartGateError
        ):
            control.child_started()


def test_child_descriptor_after_start():
    with gate.ProcessStartGate() as control:
        control.child_started()

        with pytest.raises(
            gate.ProcessStartGateError
        ):
            _ = control.child_fd


def test_close_is_idempotent():
    control = gate.ProcessStartGate()

    control.close()
    control.close()

    assert control.state == "aborted"


def test_context_exception_aborts():
    with pytest.raises(RuntimeError):
        with gate.ProcessStartGate() as control:
            raise RuntimeError("Simulated failure")

    assert control.state == "aborted"


def test_release_without_reader():
    with gate.ProcessStartGate() as control:
        control.child_started()

        with pytest.raises(
            gate.ProcessStartGateError
        ):
            control.release()

        assert control.state == "failed"


@pytest.mark.parametrize(
    "command",
    [
        [],
        (),
        "",
        "make",
        None,
        [""],
        [123],
        ["make", None],
        ["make", "bad\x00argument"],
    ],
)
def test_invalid_command(command):
    with gate.ProcessStartGate() as control:
        with pytest.raises(
            gate.ProcessStartGateError
        ):
            control.wrapped_command(command)


def test_command_arguments_preserved():
    command = [
        "make",
        "value with spaces",
        "$(literal)",
        ";",
        "",
    ]

    with gate.ProcessStartGate() as control:
        wrapped = control.wrapped_command(
            command
        )

        assert wrapped[6:] == tuple(command)


@pytest.mark.parametrize(
    "token",
    [b"", b"X", b"RR", b"RX", b"\x00"],
)
def test_invalid_release_never_executes(
    token, exec_mock
):
    reader, writer = os.pipe()

    try:
        if token:
            os.write(writer, token)
    finally:
        os.close(writer)

    result = gate.execute_after_release(
        reader, COMMAND
    )

    assert result == gate.ABORT_EXIT_CODE
    exec_mock.assert_not_called()

    with pytest.raises(OSError):
        os.fstat(reader)


def test_valid_release_executes_original_command(
    exec_mock,
):
    reader, writer = os.pipe()

    try:
        os.write(writer, b"R")
    finally:
        os.close(writer)

    result = gate.execute_after_release(
        reader, COMMAND
    )

    assert result == gate.EXEC_ERROR_EXIT_CODE

    exec_mock.assert_called_once_with(
        COMMAND[0], COMMAND
    )

    with pytest.raises(OSError):
        os.fstat(reader)


def test_closed_descriptor_aborts(exec_mock):
    reader, writer = os.pipe()

    os.close(reader)
    os.close(writer)

    result = gate.execute_after_release(
        reader, COMMAND
    )

    assert result == gate.ABORT_EXIT_CODE
    exec_mock.assert_not_called()


@pytest.mark.parametrize(
    "descriptor",
    [-1, 0, 1, 2, True, None, "3"],
)
def test_invalid_descriptor(
    descriptor, exec_mock
):
    assert gate.execute_after_release(
        descriptor, COMMAND
    ) == gate.ABORT_EXIT_CODE

    exec_mock.assert_not_called()


@pytest.mark.parametrize(
    "argv",
    [[], ["3"], ["invalid", "make"]],
)
def test_invalid_helper_arguments(
    argv, exec_mock
):
    assert gate.main(argv) == gate.ABORT_EXIT_CODE
    exec_mock.assert_not_called()


def test_invalid_child_command(exec_mock):
    reader, writer = os.pipe()
    os.close(writer)

    assert gate.execute_after_release(
        reader, []
    ) == gate.ABORT_EXIT_CODE

    exec_mock.assert_not_called()

    with pytest.raises(OSError):
        os.fstat(reader)


def test_parent_abort_prevents_execution(
    exec_mock,
):
    with gate.ProcessStartGate() as control:
        child = os.dup(control.child_fd)

        control.child_started()
        control.close()

        assert gate.execute_after_release(
            child, COMMAND
        ) == gate.ABORT_EXIT_CODE

    exec_mock.assert_not_called()


def test_parent_release_permits_execution(
    exec_mock,
):
    with gate.ProcessStartGate() as control:
        child = os.dup(control.child_fd)

        control.child_started()
        control.release()

        assert gate.execute_after_release(
            child, COMMAND
        ) == gate.EXEC_ERROR_EXIT_CODE

    exec_mock.assert_called_once_with(
        COMMAND[0], COMMAND
    )

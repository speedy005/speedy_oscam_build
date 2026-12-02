"""Offline tests for direct child exit evidence."""

import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import process_exit_evidence as evidence


PID = 123456


def observation(code, status, pid=PID):
    return SimpleNamespace(
        si_pid=pid,
        si_code=code,
        si_status=status,
    )


@pytest.mark.parametrize("status", [0, 1, 2, 125, 126, 255])
def test_normal_exit(status):
    result = evidence.decode_exit_observation(
        PID, observation(os.CLD_EXITED, status)
    )

    assert result.pid == PID
    assert result.returncode == status


@pytest.mark.parametrize(
    "code", [os.CLD_KILLED, os.CLD_DUMPED]
)
@pytest.mark.parametrize("status", [1, 9, 15, 64])
def test_signal_exit(code, status):
    result = evidence.decode_exit_observation(
        PID, observation(code, status)
    )

    assert result.returncode == -status


@pytest.mark.parametrize(
    "pid", [None, True, False, 0, -1, "123", 2147483648]
)
def test_invalid_pid(pid):
    with pytest.raises(evidence.ProcessExitEvidenceError):
        evidence.decode_exit_observation(
            pid, observation(os.CLD_EXITED, 0)
        )


@pytest.mark.parametrize(
    "result",
    [
        None,
        object(),
        observation(os.CLD_EXITED, 0, PID + 1),
        observation(os.CLD_EXITED, 0, True),
        observation(os.CLD_EXITED, -1),
        observation(os.CLD_EXITED, 256),
        observation(os.CLD_EXITED, True),
        observation(os.CLD_EXITED, "0"),
        observation(os.CLD_KILLED, 0),
        observation(os.CLD_KILLED, 65),
        observation(os.CLD_STOPPED, 19),
        observation(os.CLD_CONTINUED, 18),
        observation(os.CLD_TRAPPED, 5),
        observation(999, 0),
    ],
)
def test_invalid_observation(result):
    with pytest.raises(evidence.ProcessExitEvidenceError):
        evidence.decode_exit_observation(PID, result)


def test_observe_without_reaping(monkeypatch):
    waitid = Mock(
        return_value=observation(os.CLD_EXITED, 7)
    )

    monkeypatch.setattr(evidence.os, "waitid", waitid)

    result = evidence.observe_child_exit(PID)

    waitid.assert_called_once_with(
        os.P_PID,
        PID,
        os.WEXITED | os.WNOHANG | os.WNOWAIT,
    )

    assert result.returncode == 7


@pytest.mark.parametrize(
    "error",
    [
        ChildProcessError("No child"),
        PermissionError("Denied"),
        OSError("Unavailable"),
    ],
)
def test_observation_failure(monkeypatch, error):
    monkeypatch.setattr(
        evidence.os,
        "waitid",
        Mock(side_effect=error),
    )

    with pytest.raises(evidence.ProcessExitEvidenceError):
        evidence.observe_child_exit(PID)


@pytest.mark.parametrize("code", [0, 1, 255, -9, -15])
def test_matching_completion(code):
    record = evidence.ProcessExitEvidence(PID, code)

    result = evidence.confirm_reaped_child(
        record,
        pid=PID,
        wait_returncode=code,
        process_returncode=code,
    )

    assert result is record


@pytest.mark.parametrize(
    "wait_code, process_code",
    [
        (1, 0),
        (0, 1),
        (1, 1),
        (False, 0),
        (0, False),
        (None, 0),
        (0, None),
        ("0", 0),
        (0, "0"),
    ],
)
def test_mismatched_completion(wait_code, process_code):
    record = evidence.ProcessExitEvidence(PID, 0)

    with pytest.raises(evidence.ProcessExitEvidenceError):
        evidence.confirm_reaped_child(
            record,
            pid=PID,
            wait_returncode=wait_code,
            process_returncode=process_code,
        )


@pytest.mark.parametrize(
    "record",
    [
        None,
        object(),
        evidence.ProcessExitEvidence(PID + 1, 0),
        evidence.ProcessExitEvidence(PID, True),
        evidence.ProcessExitEvidence(PID, 256),
        evidence.ProcessExitEvidence(PID, -65),
    ],
)
def test_invalid_completion_evidence(record):
    with pytest.raises(evidence.ProcessExitEvidenceError):
        evidence.confirm_reaped_child(
            record,
            pid=PID,
            wait_returncode=0,
            process_returncode=0,
        )

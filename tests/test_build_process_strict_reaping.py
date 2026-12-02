"""Strict direct-child reaping tests without real processes."""

import errno
import os
from unittest.mock import Mock

import pytest

from app.core import process_exit_evidence as evidence


PID = 12345


@pytest.mark.parametrize(
    "status, returncode",
    [
        (0, 0),
        (1 << 8, 1),
        (2 << 8, 2),
        (125 << 8, 125),
        (255 << 8, 255),
        (9, -9),
        (15, -15),
        (11 | 128, -11),
    ],
)
def test_matching_terminal_status(
    monkeypatch, status, returncode
):
    waitpid = Mock(return_value=(PID, status))
    monkeypatch.setattr(os, "waitpid", waitpid)

    observed = evidence.ProcessExitEvidence(
        PID, returncode
    )

    assert evidence.reap_observed_child(
        observed
    ) == observed

    waitpid.assert_called_once_with(
        PID, os.WNOHANG
    )


@pytest.mark.parametrize(
    "error",
    [
        ChildProcessError(errno.ECHILD, "No child"),
        ProcessLookupError(errno.ESRCH, "Missing"),
        PermissionError(errno.EPERM, "Denied"),
        InterruptedError(errno.EINTR, "Interrupted"),
        OSError(errno.EIO, "Unavailable"),
    ],
)
def test_wait_failure_never_becomes_success(
    monkeypatch, error
):
    waitpid = Mock(side_effect=error)
    monkeypatch.setattr(os, "waitpid", waitpid)

    with pytest.raises(
        evidence.ProcessExitEvidenceError
    ):
        evidence.reap_observed_child(
            evidence.ProcessExitEvidence(PID, 0)
        )


@pytest.mark.parametrize(
    "result",
    [
        (0, 0),
        (PID + 1, 0),
        (True, 0),
        (PID, True),
        (PID, None),
        (PID, -1),
        (PID, 65536),
        (PID, (19 << 8) | 127),
        (PID, 65535),
    ],
)
def test_invalid_wait_result(monkeypatch, result):
    monkeypatch.setattr(
        os, "waitpid", Mock(return_value=result)
    )

    with pytest.raises(
        evidence.ProcessExitEvidenceError
    ):
        evidence.reap_observed_child(
            evidence.ProcessExitEvidence(PID, 0)
        )


@pytest.mark.parametrize(
    "observed, status",
    [
        (0, 1 << 8),
        (1, 0),
        (0, 9),
        (-15, 9),
        (-9, 0),
    ],
)
def test_returncode_mismatch(
    monkeypatch, observed, status
):
    monkeypatch.setattr(
        os, "waitpid",
        Mock(return_value=(PID, status)),
    )

    with pytest.raises(
        evidence.ProcessExitEvidenceError
    ):
        evidence.reap_observed_child(
            evidence.ProcessExitEvidence(
                PID, observed
            )
        )


@pytest.mark.parametrize(
    "observed",
    [
        None,
        object(),
        evidence.ProcessExitEvidence(0, 0),
        evidence.ProcessExitEvidence(True, 0),
        evidence.ProcessExitEvidence(PID, True),
        evidence.ProcessExitEvidence(PID, 256),
        evidence.ProcessExitEvidence(PID, -65),
    ],
)
def test_invalid_evidence_does_not_reap(
    monkeypatch, observed
):
    waitpid = Mock()
    monkeypatch.setattr(os, "waitpid", waitpid)

    with pytest.raises(
        evidence.ProcessExitEvidenceError
    ):
        evidence.reap_observed_child(observed)

    waitpid.assert_not_called()


def test_second_reap_is_not_success(monkeypatch):
    waitpid = Mock(
        side_effect=[
            (PID, 0),
            ChildProcessError(
                errno.ECHILD, "Already reaped"
            ),
        ]
    )

    monkeypatch.setattr(os, "waitpid", waitpid)

    observed = evidence.ProcessExitEvidence(PID, 0)

    assert evidence.reap_observed_child(
        observed
    ) == observed

    with pytest.raises(
        evidence.ProcessExitEvidenceError
    ):
        evidence.reap_observed_child(observed)

    assert waitpid.call_count == 2

"""Offline tests for managed session process admission."""

from unittest.mock import Mock

import pytest

from app.core import process_session_guard as guard
from app.core.instance_lock import runtime_instance_lock
from app.core.process_recovery import (
    ProcessRecoveryReport,
    ProcessRecoveryEntry,
)
from app.core.process_reservation import reserve_process_start


def test_empty_session_allowed(tmp_path):
    with runtime_instance_lock(tmp_path) as root:
        result = guard.require_session_process_clear(root)

    assert result.status == "no_evidence"


@pytest.mark.parametrize("status", [
    "unresolved",
    "invalid_evidence",
    "inspection_incomplete",
    "inspection_unavailable",
    "children_reaped",
    "unknown",
])
def test_nonempty_session_refused(tmp_path, monkeypatch, status):
    monkeypatch.setattr(
        guard,
        "inspect_process_recovery",
        Mock(return_value=ProcessRecoveryReport(status)),
    )

    with pytest.raises(guard.ProcessSessionError):
        guard.require_session_process_clear(tmp_path)


@pytest.mark.parametrize("report", [
    ProcessRecoveryReport(
        "no_evidence",
        entries=(
            ProcessRecoveryEntry("a" * 32, "reserved_pending"),
        ),
    ),
    ProcessRecoveryReport(
        "no_evidence",
        invalid_names=("invalid",),
    ),
    ProcessRecoveryReport(
        "no_evidence",
        recovery_allowed=True,
    ),
])
def test_contradictory_report_refused(
    tmp_path, monkeypatch, report
):
    monkeypatch.setattr(
        guard,
        "inspect_process_recovery",
        Mock(return_value=report),
    )

    with pytest.raises(guard.ProcessSessionError):
        guard.require_session_process_clear(tmp_path)


def test_pending_reservation_preserved(tmp_path):
    with runtime_instance_lock(tmp_path) as root:
        reserve_process_start(root, "a" * 32)

        before = {
            p.name: p.read_bytes()
            for p in root.iterdir()
        }

        with pytest.raises(guard.ProcessSessionError):
            guard.require_session_process_clear(root)

        after = {
            p.name: p.read_bytes()
            for p in root.iterdir()
        }

        assert after == before

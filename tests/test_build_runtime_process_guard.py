"""Offline integration tests for persistent runtime recovery."""

from unittest.mock import Mock

import pytest

from app.core import runtime_recovery as recovery
from app.core.instance_lock import (
    runtime_instance_lock,
    InstanceBusyError,
)
from app.core.runtime_state import (
    begin_runtime,
    complete_runtime,
    RuntimeRecoveryRequired,
    STATE_FILE,
    ACTIVE,
    CLEAN,
)
from app.core.process_recovery import (
    ProcessRecoveryReport,
    ProcessRecoveryEntry,
)
from app.core.process_reservation import (
    reserve_process_start,
)

BUILD_ID = "a" * 32


def test_empty_journal_allowed(tmp_path):
    with runtime_instance_lock(tmp_path):
        report = recovery.require_process_evidence_clear(
            tmp_path
        )

    assert report.status == "no_evidence"


@pytest.mark.parametrize("status", [
    "unresolved",
    "invalid_evidence",
    "inspection_incomplete",
    "inspection_unavailable",
    "children_reaped",
    "unknown_status",
])
def test_nonempty_or_uncertain_journal_refused(
    tmp_path, monkeypatch, status
):
    monkeypatch.setattr(
        recovery,
        "inspect_process_recovery",
        Mock(return_value=ProcessRecoveryReport(status)),
    )

    with runtime_instance_lock(tmp_path):
        with pytest.raises(RuntimeRecoveryRequired):
            recovery.require_process_evidence_clear(tmp_path)


def test_contradictory_empty_report_refused(
    tmp_path, monkeypatch
):
    report = ProcessRecoveryReport(
        "no_evidence",
        entries=(
            ProcessRecoveryEntry(
                BUILD_ID, "reserved_pending"
            ),
        ),
    )

    monkeypatch.setattr(
        recovery,
        "inspect_process_recovery",
        Mock(return_value=report),
    )

    with runtime_instance_lock(tmp_path):
        with pytest.raises(RuntimeRecoveryRequired):
            recovery.require_process_evidence_clear(tmp_path)


def test_invalid_names_refused(tmp_path, monkeypatch):
    report = ProcessRecoveryReport(
        "no_evidence",
        invalid_names=("invalid",),
    )

    monkeypatch.setattr(
        recovery,
        "inspect_process_recovery",
        Mock(return_value=report),
    )

    with runtime_instance_lock(tmp_path):
        with pytest.raises(RuntimeRecoveryRequired):
            recovery.require_process_evidence_clear(tmp_path)


def test_first_start_with_pending_reservation(tmp_path):
    with runtime_instance_lock(tmp_path):
        reserve_process_start(tmp_path, BUILD_ID)

    result = recovery.inspect_runtime_recovery(tmp_path)

    assert result.startup_allowed is False
    assert result.recovery_required is True
    assert result.reason == "persistent_process_evidence"
    assert not (tmp_path / STATE_FILE).exists()


def test_clean_state_with_pending_reservation(tmp_path):
    with runtime_instance_lock(tmp_path):
        begin_runtime(tmp_path)
        complete_runtime(tmp_path)
        reserve_process_start(tmp_path, BUILD_ID)

    result = recovery.inspect_runtime_recovery(tmp_path)

    assert result.startup_allowed is False
    assert result.recovery_required is True
    assert (tmp_path / STATE_FILE).read_bytes() == CLEAN


def test_active_state_never_cleared(tmp_path):
    with runtime_instance_lock(tmp_path):
        begin_runtime(tmp_path)

    result = recovery.inspect_runtime_recovery(tmp_path)

    assert result.startup_allowed is False
    assert result.reason == "unclean_runtime_shutdown"
    assert (tmp_path / STATE_FILE).read_bytes() == ACTIVE


def test_process_inspection_holds_instance_lock(
    tmp_path, monkeypatch
):
    original = recovery.inspect_process_recovery

    def inspect(root):
        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(root):
                pass

        return original(root)

    monkeypatch.setattr(
        recovery, "inspect_process_recovery", inspect
    )

    result = recovery.inspect_runtime_recovery(tmp_path)
    assert result.startup_allowed is True


def test_inspection_preserves_process_evidence(tmp_path):
    with runtime_instance_lock(tmp_path):
        reserve_process_start(tmp_path, BUILD_ID)

    def snapshot():
        return {
            path.name: (
                path.read_bytes(),
                path.stat().st_mtime_ns,
            )
            for path in tmp_path.iterdir()
        }

    before = snapshot()
    result = recovery.inspect_runtime_recovery(tmp_path)

    assert result.startup_allowed is False
    assert snapshot() == before

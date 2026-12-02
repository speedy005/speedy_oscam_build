"""Controlled runtime process release tests."""

from unittest.mock import Mock, call

import pytest

from app.core import build_runtime as runtime
from app.core.process_recovery import (
    ProcessRecoveryEntry,
    ProcessRecoveryReport,
)


BUILD_A = "a" * 32
BUILD_B = "b" * 32


def entry(build_id=BUILD_A, **kwargs):
    values = {
        "build_id": build_id,
        "status": "child_reaped",
        "pid": 12345,
        "returncode": 0,
        "descendants_verified": False,
    }

    values.update(kwargs)

    return ProcessRecoveryEntry(**values)


def report(status, entries=(), invalid_names=()):
    return ProcessRecoveryReport(
        status=status,
        entries=entries,
        invalid_names=invalid_names,
    )


@pytest.fixture
def environment(monkeypatch):
    inspect = Mock()
    release = Mock()

    monkeypatch.setattr(
        runtime,
        "inspect_process_recovery",
        inspect,
    )

    monkeypatch.setattr(
        runtime,
        "release_completed_process",
        release,
    )

    return inspect, release


def test_empty_runtime(tmp_path, environment):
    inspect, release = environment

    inspect.return_value = report("no_evidence")

    assert runtime.release_runtime_processes(
        tmp_path
    ) == ()

    release.assert_not_called()


def test_confirmed_process_released(
    tmp_path, environment
):
    inspect, release = environment

    inspect.side_effect = [
        report("children_reaped", (entry(),)),
        report("no_evidence"),
    ]

    release.return_value = "archive-a.json"

    assert runtime.release_runtime_processes(
        tmp_path
    ) == ("archive-a.json",)

    release.assert_called_once_with(
        tmp_path, BUILD_A
    )

    assert inspect.call_count == 2


def test_multiple_processes_released(
    tmp_path, environment
):
    inspect, release = environment

    inspect.side_effect = [
        report(
            "children_reaped",
            (entry(BUILD_A), entry(BUILD_B)),
        ),
        report("no_evidence"),
    ]

    release.side_effect = [
        "archive-a.json",
        "archive-b.json",
    ]

    assert runtime.release_runtime_processes(
        tmp_path
    ) == (
        "archive-a.json",
        "archive-b.json",
    )

    assert release.call_args_list == [
        call(tmp_path, BUILD_A),
        call(tmp_path, BUILD_B),
    ]


@pytest.mark.parametrize(
    "status",
    [
        "unresolved",
        "invalid_evidence",
        "inspection_incomplete",
        "inspection_unavailable",
        "unknown_status",
    ],
)
def test_unresolved_runtime_not_released(
    tmp_path, environment, status
):
    inspect, release = environment

    inspect.return_value = report(
        status, (entry(),)
    )

    with pytest.raises(RuntimeError):
        runtime.release_runtime_processes(
            tmp_path
        )

    release.assert_not_called()


@pytest.mark.parametrize(
    "status",
    [
        "reserved_pending",
        "registered_pending",
        "unresolved",
        "invalid_evidence",
    ],
)
def test_mixed_evidence_blocks_all_release(
    tmp_path, environment, status
):
    inspect, release = environment

    inspect.return_value = report(
        "children_reaped",
        (
            entry(BUILD_A),
            entry(BUILD_B, status=status),
        ),
    )

    with pytest.raises(RuntimeError):
        runtime.release_runtime_processes(
            tmp_path
        )

    release.assert_not_called()


def test_duplicate_build_id_rejected(
    tmp_path, environment
):
    inspect, release = environment

    inspect.return_value = report(
        "children_reaped",
        (entry(), entry()),
    )

    with pytest.raises(RuntimeError):
        runtime.release_runtime_processes(
            tmp_path
        )

    release.assert_not_called()


def test_unverified_descendant_claim_rejected(
    tmp_path, environment
):
    inspect, release = environment

    inspect.return_value = report(
        "children_reaped",
        (entry(descendants_verified=True),),
    )

    with pytest.raises(RuntimeError):
        runtime.release_runtime_processes(
            tmp_path
        )

    release.assert_not_called()


@pytest.mark.parametrize(
    "status",
    ["no_evidence", "children_reaped"],
)
def test_invalid_names_block_release(
    tmp_path, environment, status
):
    inspect, release = environment

    inspect.return_value = report(
        status,
        (entry(),),
        ("invalid-journal",),
    )

    with pytest.raises(RuntimeError):
        runtime.release_runtime_processes(
            tmp_path
        )

    release.assert_not_called()


def test_empty_completed_report_rejected(
    tmp_path, environment
):
    inspect, release = environment

    inspect.return_value = report(
        "children_reaped"
    )

    with pytest.raises(RuntimeError):
        runtime.release_runtime_processes(
            tmp_path
        )

    release.assert_not_called()


def test_contradictory_empty_report_rejected(
    tmp_path, environment
):
    inspect, release = environment

    inspect.return_value = report(
        "no_evidence", (entry(),)
    )

    with pytest.raises(RuntimeError):
        runtime.release_runtime_processes(
            tmp_path
        )

    release.assert_not_called()


def test_release_failure_propagates(
    tmp_path, environment
):
    inspect, release = environment

    inspect.return_value = report(
        "children_reaped",
        (entry(BUILD_A), entry(BUILD_B)),
    )

    release.side_effect = OSError(
        "Simulated archive failure"
    )

    with pytest.raises(OSError):
        runtime.release_runtime_processes(
            tmp_path
        )

    release.assert_called_once_with(
        tmp_path, BUILD_A
    )


@pytest.mark.parametrize(
    "status",
    [
        "children_reaped",
        "unresolved",
        "invalid_evidence",
        "inspection_unavailable",
    ],
)
def test_remaining_evidence_blocks_completion(
    tmp_path, environment, status
):
    inspect, release = environment

    inspect.side_effect = [
        report("children_reaped", (entry(),)),
        report(status, (entry(),)),
    ]

    release.return_value = "archive-a.json"

    with pytest.raises(RuntimeError):
        runtime.release_runtime_processes(
            tmp_path
        )

    release.assert_called_once()


def test_final_scan_invalid_names(
    tmp_path, environment
):
    inspect, release = environment

    inspect.side_effect = [
        report("children_reaped", (entry(),)),
        report(
            "no_evidence",
            invalid_names=("invalid",),
        ),
    ]

    with pytest.raises(RuntimeError):
        runtime.release_runtime_processes(
            tmp_path
        )


def test_final_scan_contradictory_entries(
    tmp_path, environment
):
    inspect, release = environment

    inspect.side_effect = [
        report("children_reaped", (entry(),)),
        report("no_evidence", (entry(),)),
    ]

    with pytest.raises(RuntimeError):
        runtime.release_runtime_processes(
            tmp_path
        )

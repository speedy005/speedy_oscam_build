
"""Read-only recovery status tests."""

import json
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import recovery_status
from app.core.build_task_registry import BuildTaskRegistry
from app.core.process_recovery import (
    ProcessRecoveryEntry,
    ProcessRecoveryReport,
)


BUILD_ID = "a" * 32
OTHER_ID = "b" * 32


@pytest.fixture
def environment(monkeypatch, tmp_path):
    runner = SimpleNamespace(
        _lock=RLock(),
        _process_root=tmp_path,
        _starting=set(),
        _processes={},
        _supervisors={},
        _handles={},
        _signal_failures={},
        _unresolved_children={},
        _session_release_ready=set(),
        _shutting_down=False,
    )

    runtime = SimpleNamespace(
        runner=runner,
        tasks=BuildTaskRegistry(),
    )

    inspect = Mock(
        return_value=ProcessRecoveryReport(
            "no_evidence"
        )
    )

    monkeypatch.setattr(
        recovery_status,
        "inspect_process_recovery",
        inspect,
    )

    return SimpleNamespace(
        runtime=runtime,
        runner=runner,
        inspect=inspect,
    )


def status(environment):
    return recovery_status.inspect_runtime_status(
        environment.runtime
    )


def test_ready_runtime(environment):
    result = status(environment)

    assert result["status"] == "ready"
    assert result["build_available"] is True
    assert result["recovery_required"] is False
    assert result["read_only"] is True
    assert result["recovery_allowed"] is False


@pytest.mark.parametrize("active", [False, True])
def test_http_requests_not_counted_as_builds(
    environment, active
):
    task_id = "request:" + BUILD_ID
    tasks = environment.runtime.tasks
    token = tasks.reserve(task_id)

    if active:
        tasks.activate(task_id, token)

    result = status(environment)

    assert result["status"] == "ready"
    assert result["tasks"]["active"] == 0
    assert result["tasks"]["reserved"] == 0


@pytest.mark.parametrize("active", [False, True])
def test_build_tasks_counted(environment, active):
    tasks = environment.runtime.tasks
    token = tasks.reserve(BUILD_ID)

    if active:
        tasks.activate(BUILD_ID, token)

    result = status(environment)

    assert result["status"] == "busy"
    assert result["build_available"] is False
    assert result["recovery_required"] is False
    assert result["tasks"]["active"] == int(active)
    assert result["tasks"]["reserved"] == int(not active)


@pytest.mark.parametrize(
    "attribute",
    [
        "_starting",
        "_processes",
        "_supervisors",
        "_handles",
    ],
)
def test_active_process_detected(environment, attribute):
    collection = getattr(environment.runner, attribute)

    if isinstance(collection, set):
        collection.add(BUILD_ID)
    else:
        collection[BUILD_ID] = object()

    result = status(environment)

    assert result["status"] == "busy"
    assert result["tasks"]["processes"] == 1


@pytest.mark.parametrize(
    "journal_status",
    ["reserved_pending", "registered_pending"],
)
def test_expected_pending_journal(
    environment, journal_status
):
    environment.runner._starting.add(BUILD_ID)

    environment.inspect.return_value = (
        ProcessRecoveryReport(
            "unresolved",
            entries=(
                ProcessRecoveryEntry(
                    BUILD_ID, journal_status
                ),
            ),
        )
    )

    result = status(environment)

    assert result["status"] == "busy"
    assert result["recovery_required"] is False


def test_pending_archive(environment):
    environment.runner._session_release_ready.add(
        BUILD_ID
    )

    environment.inspect.return_value = (
        ProcessRecoveryReport(
            "children_reaped",
            entries=(
                ProcessRecoveryEntry(
                    BUILD_ID, "child_reaped"
                ),
            ),
        )
    )

    result = status(environment)

    assert result["status"] == "busy"
    assert result["tasks"]["pending_archive"] == 1


@pytest.mark.parametrize(
    "journal_status",
    [
        "invalid_evidence",
        "inspection_incomplete",
        "inspection_unavailable",
        "unknown",
    ],
)
def test_invalid_report_requires_recovery(
    environment, journal_status
):
    environment.inspect.return_value = (
        ProcessRecoveryReport(journal_status)
    )

    result = status(environment)

    assert result["status"] == "recovery_required"
    assert result["build_available"] is False


@pytest.mark.parametrize(
    "entry_status",
    [
        "reserved_pending",
        "registered_pending",
        "child_reaped",
        "unresolved",
    ],
)
def test_unowned_journal_requires_recovery(
    environment, entry_status
):
    environment.inspect.return_value = (
        ProcessRecoveryReport(
            "children_reaped"
            if entry_status == "child_reaped"
            else "unresolved",
            entries=(
                ProcessRecoveryEntry(
                    OTHER_ID, entry_status
                ),
            ),
        )
    )

    assert status(environment)["recovery_required"]


@pytest.mark.parametrize(
    "attribute",
    ["_signal_failures", "_unresolved_children"],
)
def test_supervision_failure(environment, attribute):
    getattr(environment.runner, attribute)[BUILD_ID] = (
        "Private internal error"
    )

    result = status(environment)

    assert result["status"] == "recovery_required"
    assert result["supervision"]["unresolved_failures"] == 1


def test_missing_archive_evidence(environment):
    environment.runner._session_release_ready.add(
        BUILD_ID
    )

    assert status(environment)["recovery_required"]


def test_invalid_journal_name(environment):
    environment.inspect.return_value = (
        ProcessRecoveryReport(
            "invalid_evidence",
            invalid_names=("private-filename",),
        )
    )

    result = status(environment)

    assert result["recovery_required"]
    assert result["journal"]["invalid_entries"] == 1


def test_recovery_permission_never_accepted(environment):
    environment.inspect.return_value = (
        ProcessRecoveryReport(
            "no_evidence",
            recovery_allowed=True,
        )
    )

    result = status(environment)

    assert result["recovery_required"]
    assert result["recovery_allowed"] is False


@pytest.mark.parametrize(
    "method",
    ["runner", "registry"],
)
def test_shutdown_detected(environment, method):
    if method == "runner":
        environment.runner._shutting_down = True
    else:
        environment.runtime.tasks.close_admission()

    result = status(environment)

    assert result["status"] == "shutting_down"
    assert result["accepting_tasks"] is False
    assert result["build_available"] is False


def test_recovery_takes_priority_over_shutdown(
    environment
):
    environment.runner._shutting_down = True
    environment.runner._signal_failures[BUILD_ID] = (
        "failure"
    )

    assert status(environment)["status"] == (
        "recovery_required"
    )


def test_duplicate_failures_counted_once(environment):
    environment.runner._signal_failures[BUILD_ID] = (
        "failure"
    )
    environment.runner._unresolved_children[BUILD_ID] = (
        object()
    )

    assert status(environment)["supervision"][
        "unresolved_failures"
    ] == 1


def test_sensitive_information_not_exposed(environment):
    environment.runner._signal_failures[BUILD_ID] = (
        "/private/path/secret-token"
    )

    environment.inspect.return_value = (
        ProcessRecoveryReport(
            "invalid_evidence",
            invalid_names=("private-journal-name",),
        )
    )

    result = json.dumps(status(environment))

    assert BUILD_ID not in result
    assert "/private/path" not in result
    assert "secret-token" not in result
    assert "private-journal-name" not in result


def test_status_does_not_modify_runtime(environment):
    before = environment.runtime.tasks.snapshot()

    assert status(environment) == status(environment)

    assert environment.runtime.tasks.snapshot() == before
    assert not environment.runner._signal_failures
    assert not environment.runner._starting
    assert not environment.runner._session_release_ready


def test_recovery_endpoint_without_runtime(monkeypatch):
    from fastapi import HTTPException
    from app import main

    monkeypatch.setattr(
        main.build_routes,
        "get_bound_runtime",
        lambda: None,
    )

    with pytest.raises(HTTPException) as error:
        main.recovery_status()

    assert error.value.status_code == 503


def test_recovery_endpoint_with_runtime(
    environment, monkeypatch
):
    from app import main

    monkeypatch.setattr(
        main.build_routes,
        "get_bound_runtime",
        lambda: environment.runtime,
    )

    assert main.recovery_status()["status"] == "ready"

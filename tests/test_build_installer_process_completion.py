"""Offline installer process completion regression tests."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.core import process_reservation
from app.core import process_completion_record
from app.core import runtime_recovery

from app.core.process_completion_record import (
    ProcessCompletionRecord,
)
from app.core.process_recovery import (
    ProcessRecoveryEntry,
    ProcessRecoveryReport,
)
from app.core.process_supervisor_persistence import (
    PersistedSupervisor,
)

from installer.process_completion_guard import (
    InstallerProcessCompletionError,
    verify_installer_process_completion,
)


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)

    reservation = SimpleNamespace(
        build_id="a" * 32,
        token="b" * 64,
    )

    completion = ProcessCompletionRecord(
        schema=1,
        build_id=reservation.build_id,
        token=reservation.token,
        pid=12345,
        start_ticks=100,
        status="child_reaped",
        returncode=0,
        descendants_verified=False,
    )

    report = SimpleNamespace(
        supervisor_pid=12345,
        returncode=0,
        reaped_children=(),
        no_children_remaining=True,
        stop_reason=None,
    )

    confirmed = SimpleNamespace(
        pid=12345,
        returncode=0,
    )

    finalized = SimpleNamespace(
        report=report,
        confirmed_exit=confirmed,
        publication_allowed=True,
    )

    persisted = PersistedSupervisor(
        finalized=finalized,
        completion=completion,
    )

    entry = ProcessRecoveryEntry(
        build_id=reservation.build_id,
        status="child_reaped",
        pid=12345,
        returncode=0,
        descendants_verified=False,
    )

    recovery = ProcessRecoveryReport(
        status="children_reaped",
        entries=(entry,),
        invalid_names=(),
        recovery_allowed=False,
    )

    state = SimpleNamespace(
        root=root,
        reservation=reservation,
        persisted=persisted,
        recovery=recovery,
        disk_reservation=reservation,
        disk_completion=completion,
        calls=[],
    )

    def read_reservation(path, build_id):
        assert path == root
        assert build_id == reservation.build_id
        state.calls.append("reservation")
        return state.disk_reservation

    def read_completion(path, build_id):
        assert path == root
        assert build_id == reservation.build_id
        state.calls.append("completion")
        return state.disk_completion

    def read_recovery(path):
        assert path == root
        state.calls.append("recovery")
        return state.recovery

    monkeypatch.setattr(
        process_reservation,
        "load_reservation",
        read_reservation,
    )
    monkeypatch.setattr(
        process_completion_record,
        "load_completion",
        read_completion,
    )
    monkeypatch.setattr(
        runtime_recovery,
        "inspect_process_recovery",
        read_recovery,
    )

    return state


def verify(evidence):
    return verify_installer_process_completion(
        evidence.root,
        evidence.reservation,
        evidence.persisted,
    )


def test_successful_completion(evidence):
    assert verify(evidence) is evidence.persisted.completion
    assert evidence.calls == [
        "reservation", "completion", "recovery",
        "reservation", "completion", "recovery",
    ]
    assert list(evidence.root.iterdir()) == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("stop_reason", "timeout"),
        ("stop_reason", "cancelled"),
        ("stop_reason", "shutdown"),
        ("no_children_remaining", False),
        ("no_children_remaining", 1),
        ("reaped_children", ((12346, 0),)),
        ("returncode", 1),
        ("returncode", -9),
        ("returncode", False),
        ("returncode", "0"),
        ("supervisor_pid", 99999),
    ],
)
def test_invalid_supervisor_report(evidence, field, value):
    setattr(evidence.persisted.finalized.report, field, value)

    with pytest.raises(InstallerProcessCompletionError):
        verify(evidence)

    assert evidence.calls == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("returncode", 1),
        ("returncode", -9),
        ("returncode", False),
        ("pid", 99999),
    ],
)
def test_invalid_confirmed_exit(evidence, field, value):
    setattr(
        evidence.persisted.finalized.confirmed_exit,
        field,
        value,
    )

    with pytest.raises(InstallerProcessCompletionError):
        verify(evidence)

    assert evidence.calls == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "unresolved"),
        ("returncode", 1),
        ("returncode", -9),
        ("returncode", False),
        ("descendants_verified", True),
        ("descendants_verified", 0),
        ("build_id", "c" * 32),
        ("token", "d" * 64),
        ("pid", 99999),
    ],
)
def test_invalid_completion(evidence, field, value):
    evidence.persisted = replace(
        evidence.persisted,
        completion=replace(
            evidence.persisted.completion,
            **{field: value},
        ),
    )

    with pytest.raises(InstallerProcessCompletionError):
        verify(evidence)

    assert evidence.calls == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("build_id", "c" * 32),
        ("status", "unresolved"),
        ("pid", None),
        ("pid", 99999),
        ("pid", True),
        ("pid", "12345"),
        ("returncode", None),
        ("returncode", 1),
        ("returncode", -9),
        ("returncode", False),
        ("returncode", "0"),
        ("descendants_verified", True),
    ],
)
def test_invalid_recovery_entry(evidence, field, value):
    entry = replace(
        evidence.recovery.entries[0],
        **{field: value},
    )

    evidence.recovery = replace(
        evidence.recovery,
        entries=(entry,),
    )

    with pytest.raises(
        InstallerProcessCompletionError,
        match="Recovery evidence mismatch",
    ):
        verify(evidence)


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "no_evidence"),
        ("status", "unresolved"),
        ("status", "invalid_evidence"),
        ("status", "inspection_incomplete"),
        ("invalid_names", ("invalid.json",)),
        ("recovery_allowed", True),
        ("entries", ()),
    ],
)
def test_invalid_recovery_report(evidence, field, value):
    evidence.recovery = replace(
        evidence.recovery,
        **{field: value},
    )

    with pytest.raises(InstallerProcessCompletionError):
        verify(evidence)


def test_multiple_process_records(evidence):
    entry = evidence.recovery.entries[0]

    evidence.recovery = replace(
        evidence.recovery,
        entries=(
            entry,
            replace(entry, build_id="c" * 32),
        ),
    )

    with pytest.raises(InstallerProcessCompletionError):
        verify(evidence)


def test_missing_reservation(evidence):
    evidence.disk_reservation = None

    with pytest.raises(
        InstallerProcessCompletionError,
        match="Persistent reservation mismatch",
    ):
        verify(evidence)


def test_missing_completion(evidence):
    evidence.disk_completion = None

    with pytest.raises(
        InstallerProcessCompletionError,
        match="Persistent completion mismatch",
    ):
        verify(evidence)


def test_publication_refused(evidence):
    evidence.persisted.finalized.publication_allowed = False

    with pytest.raises(InstallerProcessCompletionError):
        verify(evidence)


def test_foreign_result_type(evidence):
    evidence.persisted = SimpleNamespace(
        finalized=evidence.persisted.finalized,
        completion=evidence.persisted.completion,
    )

    with pytest.raises(InstallerProcessCompletionError):
        verify(evidence)


@pytest.mark.parametrize(
    "kind",
    ["reservation", "completion", "recovery"],
)
def test_evidence_changes_during_verification(
    evidence, monkeypatch, kind
):
    module, name = {
        "reservation": (
            process_reservation, "load_reservation"
        ),
        "completion": (
            process_completion_record, "load_completion"
        ),
        "recovery": (
            runtime_recovery, "inspect_process_recovery"
        ),
    }[kind]

    original = getattr(module, name)
    calls = []

    def changed(*args):
        calls.append(args)

        if len(calls) == 1:
            return original(*args)

        return None

    monkeypatch.setattr(module, name, changed)

    with pytest.raises(
        InstallerProcessCompletionError,
        match="changed during verification",
    ):
        verify(evidence)

    assert len(calls) == 2


@pytest.mark.parametrize(
    "kind",
    ["reservation", "completion", "recovery"],
)
def test_read_failure(evidence, monkeypatch, kind):
    module, name = {
        "reservation": (
            process_reservation, "load_reservation"
        ),
        "completion": (
            process_completion_record, "load_completion"
        ),
        "recovery": (
            runtime_recovery, "inspect_process_recovery"
        ),
    }[kind]

    def fail(*args):
        raise OSError("simulated read failure")

    monkeypatch.setattr(module, name, fail)

    with pytest.raises(
        InstallerProcessCompletionError
    ) as error:
        verify(evidence)

    assert isinstance(error.value.__cause__, OSError)


@pytest.mark.parametrize(
    "kind",
    ["relative", "root", "string", "missing", "file", "symlink"],
)
def test_invalid_runtime_root(evidence, kind):
    from pathlib import Path

    original = evidence.root

    if kind == "relative":
        evidence.root = Path("runtime")
    elif kind == "root":
        evidence.root = Path("/")
    elif kind == "string":
        evidence.root = str(original)
    elif kind == "missing":
        evidence.root = original / "missing"
    elif kind == "file":
        evidence.root = original / "file"
        evidence.root.write_text("test")
    elif kind == "symlink":
        evidence.root = original.parent / "alias"
        evidence.root.symlink_to(
            original, target_is_directory=True
        )

    with pytest.raises(
        InstallerProcessCompletionError,
        match="Canonical runtime root required",
    ):
        verify(evidence)

    assert evidence.calls == []

"""Offline regression tests for installer supervisor logging."""

from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
import json

import pytest

from installer import process_supervisor_execution as execution
from installer import process_transaction_binding as binding
from installer import process_log
from installer import process_release_guard
from app.core import process_supervisor_output
from app.core import process_supervisor_emergency
from app.core import process_supervisor_persistence
from app.core import process_release


@pytest.fixture
def simulated_lifecycle(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)

    preparation = object()
    capability = object()
    registration = SimpleNamespace(pid=12345)
    completion = SimpleNamespace(
        pid=12345,
        returncode=0,
    )

    state = SimpleNamespace(
        root=root,
        events=[],
        failures=set(),
        output_count=10,
        reservation=None,
        archived=False,
        log=None,
    )

    def record(event):
        state.events.append(event)

        if event in state.failures:
            raise RuntimeError(event)

    owner = SimpleNamespace(
        verify=lambda path: record("owner_verified")
    )

    @contextmanager
    def transaction(value):
        assert value is preparation
        yield capability

    @contextmanager
    def prepare(value, **kwargs):
        assert value is preparation

        yield (
            ("/usr/bin/bwrap", "--", "/mock/python"),
            (101, 102, 103),
            kwargs["timeout"],
        )

    def reserve(value, token, build_id):
        assert value is preparation
        assert token is capability

        record("journal_reserved")

        state.reservation = SimpleNamespace(
            build_id=build_id
        )

        return state.reservation

    def verify(value, token, reservation):
        assert value is preparation
        assert token is capability
        assert reservation is state.reservation
        assert not state.archived

        return root, owner

    class Supervisor:
        def __init__(self):
            self._lock = RLock()
            self.process = None
            self.registered = SimpleNamespace(
                registration=registration
            )

        def prepare(self, *args, **kwargs):
            record("supervisor_prepare")

            self.process = SimpleNamespace(
                returncode=None
            )

            return self

        def release(self):
            record("supervisor_release")

        def close(self):
            record("supervisor_close")

    def collect(supervisor, callback):
        record("collect_output")

        for _ in range(state.output_count):
            callback("PRIVATE_TEST_SECRET")

        supervisor.process.returncode = 0

    def emergency(supervisor):
        record("emergency_collection")
        supervisor.process.returncode = -15

    def finalize(*args):
        record("finalize")
        return completion

    def verify_completion(*args):
        record("verify_completion")
        return completion

    def archive(path, build_id, *, expected_records):
        assert path == root
        assert build_id == state.reservation.build_id
        assert expected_records == (
            state.reservation,
            registration,
            completion,
        )

        assert state.log._fd is None
        assert state.log._directory_fd is None

        record("archive")
        state.archived = True

    original_open = (
        process_log.open_bound_installer_process_log
    )

    def open_log(*args):
        record("open_log")

        log = original_open(*args)
        state.log = log

        original_append = log.append

        def append(event):
            record("log:" + event)
            return original_append(event)

        monkeypatch.setattr(log, "append", append)

        return log

    monkeypatch.setattr(
        execution,
        "require_supervised_installer_execution",
        lambda: record("authorization"),
    )

    monkeypatch.setattr(
        execution,
        "bind_installer_process_transaction",
        transaction,
    )

    monkeypatch.setattr(
        binding,
        "verify_installer_process_binding",
        lambda *args: (root, owner),
    )

    monkeypatch.setattr(
        execution,
        "prepare_isolated_installer_process",
        prepare,
    )

    monkeypatch.setattr(
        execution,
        "_validate_handoff",
        lambda *args: None,
    )

    monkeypatch.setattr(
        execution,
        "ProtectedSupervisorStart",
        Supervisor,
    )

    monkeypatch.setattr(
        execution,
        "reserve_installer_process_journal",
        reserve,
    )

    monkeypatch.setattr(
        execution,
        "verify_installer_process_journal",
        verify,
    )

    monkeypatch.setattr(
        execution,
        "verify_exclusive_installer_process_journal",
        verify,
    )

    monkeypatch.setattr(
        binding,
        "verify_installer_process_journal",
        verify,
    )

    monkeypatch.setattr(
        execution.process_isolation,
        "verify_isolation_backend_identity",
        lambda *args: record("backend_verified"),
    )

    monkeypatch.setattr(
        execution,
        "_verify_start_evidence",
        lambda *args: registration,
    )

    monkeypatch.setattr(
        process_log,
        "open_bound_installer_process_log",
        open_log,
    )

    monkeypatch.setattr(
        process_supervisor_output,
        "collect_supervisor_output",
        collect,
    )

    monkeypatch.setattr(
        process_supervisor_emergency,
        "collect_emergency_supervisor",
        emergency,
    )

    monkeypatch.setattr(
        process_supervisor_persistence,
        "finalize_and_persist_supervisor",
        finalize,
    )

    monkeypatch.setattr(
        process_release_guard,
        "verify_exclusive_installer_completion",
        verify_completion,
    )

    monkeypatch.setattr(
        process_release,
        "release_completed_process",
        archive,
    )


    # Simulated release-phase boundary for lifecycle unit tests.
    # This is not a release authentication integration test.
    from installer import release_phase_binding
    from installer import process_execution as phase_execution

    release_token = object()

    def verify_phase(
        candidate, token, *,
        phase, expected_backend_sha256, timeout,
    ):
        assert candidate is preparation
        assert token is release_token
        assert phase in (
            "offline_bootstrap",
            "offline_dependencies",
            "dependency_check",
        )
        assert expected_backend_sha256 == "a" * 64
        assert timeout == 30

    monkeypatch.setattr(
        release_phase_binding,
        "verify_release_phase_binding",
        verify_phase,
    )

    original_nested = (
        phase_execution._prepare_nested_supervisor_handoff
    )

    @contextmanager
    def nested(command, descriptors, timeout):
        # Preserve the real diagnostic path from P6.
        if getattr(state, "diagnostic_handoff", False):
            with original_nested(
                command, descriptors, timeout
            ) as result:
                yield result
            return

        assert command == ("/usr/bin/bwrap", "--", "/mock/python")
        assert descriptors == (101, 102, 103)
        assert timeout == 30

        yield command, descriptors, timeout, "a" * 64

    monkeypatch.setattr(
        phase_execution,
        "_prepare_nested_supervisor_handoff",
        nested,
    )

    original_diagnostic_validator = (
        execution._validate_diagnostic_supervisor_handoff
    )

    def validate_diagnostic(command, descriptors, timeout):
        if getattr(state, "diagnostic_handoff", False):
            return original_diagnostic_validator(
                command, descriptors, timeout
            )

        assert command == ("/usr/bin/bwrap", "--", "/mock/python")
        assert descriptors == (101, 102, 103)
        assert timeout == 30

    monkeypatch.setattr(
        execution,
        "_validate_diagnostic_supervisor_handoff",
        validate_diagnostic,
    )

    original_phase_validator = (
        execution._validate_phase_supervisor_handoff
    )

    phase_checks = []

    def validate_phase(
        phase, command, descriptors, timeout,
    ):
        original_phase_validator(
            phase, command, descriptors, timeout
        )

        if getattr(state, "diagnostic_handoff", False):
            return

        phase_checks.append(phase)

        if len(phase_checks) == 2:
            execution._validate_handoff(
                command, descriptors, timeout
            )

    monkeypatch.setattr(
        execution,
        "_validate_phase_supervisor_handoff",
        validate_phase,
    )

    def run(phase="offline_bootstrap"):
        return execution.run_supervised_installer_process(
            preparation,
            phase=phase,
            expected_backend_sha256="a" * 64,
            release_phase_token=release_token,
            timeout=30,
        )

    def read_log():
        files = list(
            (root / "installer-process-logs").glob(
                "*.jsonl"
            )
        )

        assert len(files) == 1

        raw = files[0].read_text(encoding="ascii")

        assert "PRIVATE_TEST_SECRET" not in raw

        records = [
            json.loads(line)
            for line in raw.splitlines()
        ]

        assert [
            item["sequence"]
            for item in records
        ] == list(range(len(records)))

        assert all(
            item["evidence_only"] is True
            for item in records
        )

        assert all(
            item["build_id"]
            == state.reservation.build_id
            for item in records
        )

        return records

    state.run = run
    state.read_log = read_log

    return state


@pytest.mark.parametrize(
    "phase",
    tuple(
        phase for phase in process_log.PHASES
        if phase != "runtime_scheme_probe"
    ),
)
@pytest.mark.parametrize(
    "output_count",
    [0, 1, 10000],
)
def test_supervisor_log_success(
    simulated_lifecycle,
    phase,
    output_count,
):
    state = simulated_lifecycle
    state.output_count = output_count

    assert state.run(phase).returncode == 0
    assert state.archived

    records = state.read_log()

    expected = [
        "prepared",
        "registered",
        "released",
    ]

    if output_count:
        expected.append("output_received")

    expected.extend([
        "completion_verified",
        "resources_closed",
        "archive_pending",
    ])

    assert [
        item["event"]
        for item in records
    ] == expected

    assert all(
        item["phase"] == phase
        for item in records
    )

    assert state.log._fd is None
    assert state.log._directory_fd is None

    assert (
        state.events.index("log:registered")
        < state.events.index("supervisor_release")
        < state.events.index("log:released")
        < state.events.index("archive")
    )


@pytest.mark.parametrize(
    "failure",
    [
        "backend_verified",
        "supervisor_prepare",
        "log:registered",
        "supervisor_release",
        "log:released",
        "collect_output",
        "log:output_received",
        "finalize",
        "verify_completion",
        "log:completion_verified",
        "supervisor_close",
        "log:resources_closed",
        "log:archive_pending",
    ],
)
def test_supervisor_log_failure(
    simulated_lifecycle,
    failure,
):
    state = simulated_lifecycle
    state.failures.add(failure)

    with pytest.raises(
        RuntimeError,
        match=failure,
    ):
        state.run()

    assert not state.archived
    assert "archive" not in state.events

    assert state.log._fd is None
    assert state.log._directory_fd is None

    records = state.read_log()

    assert records[-1]["event"] == "failed"

    if failure == "log:registered":
        assert "supervisor_release" not in state.events

    if failure in (
        "log:registered",
        "supervisor_release",
        "log:released",
        "collect_output",
        "log:output_received",
    ):
        assert "emergency_collection" in state.events


def test_supervisor_log_open_failure(
    simulated_lifecycle,
):
    state = simulated_lifecycle
    state.failures.add("open_log")

    with pytest.raises(
        RuntimeError,
        match="open_log",
    ):
        state.run()

    assert not state.archived
    assert state.log is None
    assert "supervisor_prepare" not in state.events


def test_supervisor_log_archive_failure(
    simulated_lifecycle,
):
    state = simulated_lifecycle
    state.failures.add("archive")

    with pytest.raises(
        RuntimeError,
        match="archive",
    ):
        state.run()

    assert not state.archived

    assert state.read_log()[-1]["event"] == (
        "archive_pending"
    )

    assert state.log._fd is None
    assert state.log._directory_fd is None


def test_supervisor_log_authorization_failure(
    simulated_lifecycle,
):
    state = simulated_lifecycle
    state.failures.add("authorization")

    with pytest.raises(
        RuntimeError,
        match="authorization",
    ):
        state.run()

    assert state.events == ["authorization"]
    assert state.reservation is None
    assert state.log is None
    assert not state.archived


def test_supervisor_log_original_error_preserved(
    simulated_lifecycle,
):
    state = simulated_lifecycle

    state.failures.update([
        "collect_output",
        "log:failed",
        "emergency_collection",
        "supervisor_close",
    ])

    with pytest.raises(
        RuntimeError,
        match="collect_output",
    ) as captured:
        state.run()

    notes = captured.value.__notes__

    assert any(
        "Installer failure logging failed" in note
        for note in notes
    )

    assert any(
        "Emergency supervisor collection failed" in note
        for note in notes
    )

    assert any(
        "Supervisor resource cleanup failed" in note
        for note in notes
    )

    assert not state.archived
    assert state.log._fd is None
    assert state.log._directory_fd is None

@pytest.mark.parametrize(
    "event",
    [
        "registered",
        "released",
        "output_received",
        "completion_verified",
        "resources_closed",
        "archive_pending",
    ],
)
@pytest.mark.parametrize(
    "failure_kind",
    ["write", "fsync", "size_limit"],
)
def test_integrated_log_storage_failure(
    simulated_lifecycle,
    monkeypatch,
    event,
    failure_kind,
):
    import os
    import errno

    state = simulated_lifecycle

    original_append = (
        process_log.InstallerProcessLog.append
    )

    triggered = []

    def append_with_storage_failure(log, name):
        if name != event:
            return original_append(log, name)

        triggered.append(name)

        with monkeypatch.context() as scoped:

            if failure_kind == "write":
                real_write = os.write

                def failing_write(fd, data):
                    if fd == log._fd:
                        raise OSError(
                            errno.ENOSPC,
                            "Simulated disk full",
                        )

                    return real_write(fd, data)

                scoped.setattr(
                    os, "write", failing_write
                )

            elif failure_kind == "fsync":
                real_fsync = os.fsync

                def failing_fsync(fd):
                    if fd == log._fd:
                        raise OSError(
                            errno.EIO,
                            "Simulated sync failure",
                        )

                    return real_fsync(fd)

                scoped.setattr(
                    os, "fsync", failing_fsync
                )

            else:
                scoped.setattr(
                    process_log,
                    "MAX_LOG_BYTES",
                    log._size,
                )

            return original_append(log, name)

    monkeypatch.setattr(
        process_log.InstallerProcessLog,
        "append",
        append_with_storage_failure,
    )

    expected_error = (
        process_log.InstallerProcessLogError
        if failure_kind == "size_limit"
        else OSError
    )

    with pytest.raises(expected_error):
        state.run()

    assert triggered == [event]
    assert not state.archived
    assert "archive" not in state.events
    assert state.log._failed is True
    assert state.log._fd is None
    assert state.log._directory_fd is None

    if event == "registered":
        assert (
            "supervisor_release"
            not in state.events
        )

    if event in (
        "registered",
        "released",
        "output_received",
    ):
        assert (
            "emergency_collection"
            in state.events
        )

    records = state.read_log()

    names = [
        item["event"]
        for item in records
    ]

    if failure_kind == "fsync":
        # Bytes may remain without a confirmed sync.
        assert names[-1] == event
        assert (
            state.log._sequence
            == len(records) - 1
        )
    else:
        assert event not in names
        assert (
            state.log._sequence
            == len(records)
        )


@pytest.mark.parametrize(
    "damage",
    [
        "permissions",
        "hardlink",
        "replacement",
        "external_append",
    ],
)
def test_integrated_log_damage(
    simulated_lifecycle,
    monkeypatch,
    damage,
):
    import os

    state = simulated_lifecycle

    original_append = (
        process_log.InstallerProcessLog.append
    )

    triggered = []

    def append_with_damage(log, event):

        if event == "archive_pending":

            path = (
                state.root
                / "installer-process-logs"
                / (
                    state.reservation.build_id
                    + ".jsonl"
                )
            )

            triggered.append(damage)

            if damage == "permissions":
                path.chmod(0o644)

            elif damage == "hardlink":
                os.link(
                    path,
                    path.with_suffix(".link"),
                )

            elif damage == "replacement":
                path.rename(
                    path.with_suffix(".original")
                )

                path.touch(mode=0o600)

            elif damage == "external_append":
                with path.open("ab") as handle:
                    handle.write(b"unexpected")

        return original_append(log, event)

    monkeypatch.setattr(
        process_log.InstallerProcessLog,
        "append",
        append_with_damage,
    )

    with pytest.raises(
        process_log.InstallerProcessLogError
    ):
        state.run()

    assert triggered == [damage]
    assert not state.archived
    assert "archive" not in state.events
    assert state.log._failed is True
    assert state.log._fd is None
    assert state.log._directory_fd is None

    assert (
        "log:completion_verified"
        in state.events
    )

    assert (
        "log:resources_closed"
        in state.events
    )


def test_runtime_probe_log_metadata():
    payload = process_log.encode_process_log_event(
        "a" * 32,
        "runtime_scheme_probe",
        0,
        "prepared",
    )

    record = json.loads(payload)

    assert record["phase"] == "runtime_scheme_probe"
    assert record["evidence_only"] is True
    assert record["event"] == "prepared"
    assert record["sequence"] == 0

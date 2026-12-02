"""Offline supervisor lifecycle regression."""

from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from installer import process_supervisor_execution as lifecycle
from installer import process_execution
from installer import process_transaction_binding
from installer import process_release_guard

from app.core import process_supervisor_output
from app.core import process_supervisor_emergency
from app.core import process_supervisor_persistence
from app.core import process_release


class SimulatedFailure(RuntimeError):
    pass


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    events = []
    preparation = object()
    capability = object()
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)
    registration = SimpleNamespace(pid=12345)
    reservation = SimpleNamespace(build_id="simulated")
    completion = SimpleNamespace(
        pid=12345,
        returncode=0,
    )
    persisted = object()

    state = SimpleNamespace(
        failure=None,
        events=events,
        preparation=preparation,
        capability=capability,
        root=root,
        registration=registration,
        reservation=reservation,
        completion=completion,
        persisted=persisted,
        archived=False,
        released=False,
        emergency=False,
    )

    def event(name):
        events.append(name)

        if state.failure == name:
            raise SimulatedFailure(name)

    owner = SimpleNamespace(
        verify=lambda root: event("owner_verify")
    )

    state.owner = owner

    @contextmanager
    def bind(value):
        assert value is preparation
        event("bind")
        try:
            yield capability
        finally:
            events.append("unbind")

    def verify_binding(value, token):
        assert value is preparation
        assert token is capability
        event("binding")
        return root, owner

    @contextmanager
    def prepare_isolation(value, **kwargs):
        assert value is preparation
        assert kwargs["phase"] == "offline_bootstrap"
        assert kwargs["timeout"] == 300
        event("isolation")
        try:
            yield (
                ("/usr/bin/bwrap", "--simulated"),
                (41, 42, 43),
                300,
            )
        finally:
            events.append("isolation_closed")

    def reserve(value, token, build_id):
        assert value is preparation
        assert token is capability
        assert build_id
        event("reserve")
        reservation.build_id = build_id
        return reservation

    def verify_journal(value, token, record):
        assert value is preparation
        assert token is capability
        assert record is reservation
        event("journal")
        return root, owner

    def verify_log_journal(value, token, record):
        assert value is preparation
        assert token is capability
        assert record is reservation
        assert not state.archived
        return root, owner

    class Supervisor:
        def __init__(self):
            self._lock = RLock()
            self.process = None
            self.registered = None
            self.state = "new"
            state.supervisor = self

        def prepare(self, actual_root, record, command, **kwargs):
            assert actual_root == root
            assert record is reservation
            assert kwargs["workdir"] == Path("/")

            if getattr(state, "diagnostic_handoff", False):
                import os
                import stat
                import fcntl

                descriptors = kwargs["child_fds"]

                assert type(command) is tuple
                assert command[0] == "/usr/bin/bwrap"
                assert command.count("--") == 1

                options = command[:command.index("--")]

                assert "--unshare-user" in options
                assert "--unshare-net" in options
                assert "--as-pid-1" in options
                assert "--ro-bind-data" in options

                assert type(descriptors) is tuple
                assert len(descriptors) == 4
                assert len(set(descriptors)) == 4

                for fd in descriptors:
                    assert type(fd) is int
                    assert fd > 2
                    assert not os.get_inheritable(fd)

                for fd in descriptors[:3]:
                    assert stat.S_ISDIR(os.fstat(fd).st_mode)

                archive = descriptors[3]
                assert stat.S_ISREG(os.fstat(archive).st_mode)
                assert os.fstat(archive).st_size > 0

                seals = (
                    fcntl.F_SEAL_WRITE
                    | fcntl.F_SEAL_GROW
                    | fcntl.F_SEAL_SHRINK
                    | fcntl.F_SEAL_SEAL
                )

                assert fcntl.fcntl(
                    archive, fcntl.F_GET_SEALS
                ) == seals

            else:
                assert command == (
                    "/usr/bin/bwrap", "--simulated"
                )
                assert kwargs["child_fds"] == (41, 42, 43)
            assert kwargs["timeout_seconds"] == 300
            assert kwargs["process_environment"] == {
                "PATH": "/usr/bin:/bin",
                "LANG": "C",
                "LC_ALL": "C",
            }

            self.process = SimpleNamespace(
                pid=12345,
                returncode=None,
            )

            event("prepare")

            self.registered = SimpleNamespace(
                registration=registration
            )
            self.state = "registered"
            return self

        def release(self):
            assert self.state == "registered"
            event("gate")
            state.released = True
            self.state = "released"

        def close(self):
            event("close")
            self.state = "closed"

    def verify_handle(value, token, record, supervisor):
        assert value is preparation
        assert token is capability
        assert record is reservation
        assert supervisor is state.supervisor
        assert supervisor.state == "registered"
        event("handle")
        return registration

    def collect(supervisor, callback):
        assert supervisor is state.supervisor
        assert state.released
        event("output")
        callback("Simulated installer output")

    def finalize(actual_root, record, supervisor):
        assert actual_root == root
        assert record is reservation
        assert supervisor is state.supervisor
        event("finalize")
        supervisor.process.returncode = 0
        supervisor.state = "completed"
        return persisted

    def verify_release(value, token, record, result):
        assert value is preparation
        assert token is capability
        assert record is reservation
        assert result is persisted
        event("release_evidence")
        return completion

    def archive(actual_root, build_id, **kwargs):
        assert actual_root == root
        assert build_id == reservation.build_id
        assert state.supervisor.state == "closed"

        assert set(kwargs) == {"expected_records"}

        records = kwargs["expected_records"]

        assert type(records) is tuple
        assert len(records) == 3
        assert records[0] is reservation
        assert records[1] is registration
        assert records[2] is completion

        event("archive")
        state.archived = True

    def emergency(supervisor):
        assert supervisor is state.supervisor
        event("emergency")
        state.emergency = True
        supervisor.process.returncode = -15

    monkeypatch.setattr(
        lifecycle,
        "require_supervised_installer_execution",
        lambda: event("authorization"),
    )

    monkeypatch.setattr(
        lifecycle,
        "bind_installer_process_transaction",
        bind,
    )

    monkeypatch.setattr(
        process_transaction_binding,
        "verify_installer_process_binding",
        verify_binding,
    )

    monkeypatch.setattr(
        lifecycle,
        "prepare_isolated_installer_process",
        prepare_isolation,
    )

    monkeypatch.setattr(
        lifecycle,
        "_validate_handoff",
        lambda *args: event("handoff"),
    )

    monkeypatch.setattr(
        lifecycle,
        "reserve_installer_process_journal",
        reserve,
    )

    monkeypatch.setattr(
        lifecycle,
        "verify_installer_process_journal",
        verify_journal,
    )

    monkeypatch.setattr(
        lifecycle,
        "verify_exclusive_installer_process_journal",
        verify_log_journal,
    )

    monkeypatch.setattr(
        process_transaction_binding,
        "verify_installer_process_journal",
        verify_log_journal,
    )

    monkeypatch.setattr(
        lifecycle.process_isolation,
        "verify_isolation_backend_identity",
        lambda digest: event("backend"),
    )

    monkeypatch.setattr(
        lifecycle,
        "ProtectedSupervisorStart",
        Supervisor,
    )

    monkeypatch.setattr(
        lifecycle,
        "verify_installer_supervisor_handle",
        verify_handle,
    )

    monkeypatch.setattr(
        process_supervisor_output,
        "collect_supervisor_output",
        collect,
    )

    monkeypatch.setattr(
        process_supervisor_persistence,
        "finalize_and_persist_supervisor",
        finalize,
    )

    monkeypatch.setattr(
        process_release_guard,
        "verify_exclusive_installer_completion",
        verify_release,
    )

    monkeypatch.setattr(
        process_release,
        "release_completed_process",
        archive,
    )

    monkeypatch.setattr(
        process_supervisor_emergency,
        "collect_emergency_supervisor",
        emergency,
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
        assert timeout == 300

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

        assert command == ("/usr/bin/bwrap", "--simulated")
        assert descriptors == (41, 42, 43)
        assert timeout == 300

        yield command, descriptors, timeout, "a" * 64

    monkeypatch.setattr(
        phase_execution,
        "_prepare_nested_supervisor_handoff",
        nested,
    )

    original_diagnostic_validator = (
        lifecycle._validate_diagnostic_supervisor_handoff
    )

    def validate_diagnostic(command, descriptors, timeout):
        if getattr(state, "diagnostic_handoff", False):
            return original_diagnostic_validator(
                command, descriptors, timeout
            )

        assert command == ("/usr/bin/bwrap", "--simulated")
        assert descriptors == (41, 42, 43)
        assert timeout == 300

    monkeypatch.setattr(
        lifecycle,
        "_validate_diagnostic_supervisor_handoff",
        validate_diagnostic,
    )

    original_phase_validator = (
        lifecycle._validate_phase_supervisor_handoff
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
            lifecycle._validate_handoff(
                command, descriptors, timeout
            )

    monkeypatch.setattr(
        lifecycle,
        "_validate_phase_supervisor_handoff",
        validate_phase,
    )

    state.release_token = release_token

    return state


def run(evidence):
    return lifecycle.run_supervised_installer_process(
        evidence.preparation,
        phase="offline_bootstrap",
        expected_backend_sha256="a" * 64,
        release_phase_token=evidence.release_token,
        timeout=300,
    )


def test_production_gate_remains_closed(monkeypatch):
    blocked = Mock(
        side_effect=AssertionError(
            "Transaction must not start"
        )
    )

    monkeypatch.setattr(
        lifecycle,
        "bind_installer_process_transaction",
        blocked,
    )

    with pytest.raises(RuntimeError):
        lifecycle.run_supervised_installer_process(
            object(),
            phase="install",
            release_phase_token=object(),
            expected_backend_sha256="a" * 64,
        )

    blocked.assert_not_called()


def test_complete_supervised_lifecycle(evidence):
    result = run(evidence)

    assert result.returncode == 0
    assert evidence.archived
    assert evidence.released
    assert not evidence.emergency

    import json

    logs = list(
        (evidence.root / "installer-process-logs")
        .glob("*.jsonl")
    )

    assert len(logs) == 1

    raw = logs[0].read_text(encoding="ascii")

    assert "Simulated installer output" not in raw

    records = [
        json.loads(line)
        for line in raw.splitlines()
    ]

    assert [
        record["event"]
        for record in records
    ] == [
        "prepared",
        "registered",
        "released",
        "output_received",
        "completion_verified",
        "resources_closed",
        "archive_pending",
    ]

    assert [
        record["sequence"]
        for record in records
    ] == list(range(len(records)))

    assert all(
        record["phase"] == "offline_bootstrap"
        and record["evidence_only"] is True
        and record["build_id"]
            == evidence.reservation.build_id
        for record in records
    )

    assert evidence.events == [
        "authorization",
        "bind",
        "binding",
        "isolation",
        "handoff",
        "reserve",
        "journal",
        "backend",
        "handoff",
        "prepare",
        "journal",
        "handle",
        "journal",
        "journal",
        "handle",
        "journal",
        "gate",
        "output",
        "journal",
        "finalize",
        "release_evidence",
        "close",
        "release_evidence",
        "archive",
        "owner_verify",
        "isolation_closed",
        "unbind",
    ]


@pytest.mark.parametrize(
    "stage",
    [
        "authorization",
        "bind",
        "binding",
        "isolation",
        "handoff",
        "reserve",
        "journal",
        "backend",
        "prepare",
        "handle",
        "gate",
        "output",
        "finalize",
        "release_evidence",
        "close",
        "archive",
    ],
)
def test_failure_never_reports_success(evidence, stage):
    evidence.failure = stage

    with pytest.raises(SimulatedFailure, match=stage):
        run(evidence)

    assert not evidence.archived

    if stage != "archive":
        assert "archive" not in evidence.events

    if stage in {
        "authorization",
        "bind",
        "binding",
        "isolation",
        "handoff",
        "reserve",
        "journal",
        "backend",
        "prepare",
        "handle",
        "gate",
    }:
        assert not evidence.released

    if stage in {
        "prepare",
        "handle",
        "gate",
        "output",
        "finalize",
    }:
        assert evidence.emergency


@pytest.mark.parametrize(
    "pid, returncode",
    [
        (12346, 0),
        (12345, 1),
        (12345, -15),
        (12345, False),
        (12345, None),
    ],
)
def test_invalid_completion_preserves_journal(
    evidence, pid, returncode
):
    evidence.completion.pid = pid
    evidence.completion.returncode = returncode

    with pytest.raises(
        lifecycle.InstallerSupervisorExecutionError,
        match="completion identity mismatch",
    ):
        run(evidence)

    assert not evidence.archived
    assert "archive" not in evidence.events
    assert not evidence.emergency


def test_failure_after_archive_not_success(evidence):
    evidence.failure = "owner_verify"

    with pytest.raises(
        SimulatedFailure,
        match="owner_verify",
    ):
        run(evidence)

    assert evidence.archived
    assert not evidence.emergency


def test_second_release_verification_failure(
    evidence, monkeypatch
):
    original = (
        process_release_guard
        .verify_exclusive_installer_completion
    )

    calls = []

    def verify(*args):
        calls.append(args)

        if len(calls) == 2:
            raise SimulatedFailure(
                "second release verification"
            )

        return original(*args)

    monkeypatch.setattr(
        process_release_guard,
        "verify_exclusive_installer_completion",
        verify,
    )

    with pytest.raises(
        SimulatedFailure,
        match="second release verification",
    ):
        run(evidence)

    assert len(calls) == 2
    assert not evidence.archived


def test_emergency_failure_preserves_original_error(
    evidence, monkeypatch
):
    evidence.failure = "output"

    def emergency(_supervisor):
        raise RuntimeError("Simulated emergency failure")

    monkeypatch.setattr(
        process_supervisor_emergency,
        "collect_emergency_supervisor",
        emergency,
    )

    with pytest.raises(
        SimulatedFailure,
        match="output",
    ) as caught:
        run(evidence)

    assert any(
        "Emergency supervisor collection failed" in note
        for note in caught.value.__notes__
    )

    assert not evidence.archived
    assert evidence.supervisor.state == "closed"


@pytest.mark.parametrize(
    "mode, expected_error",
    [
        ("valid", None),
        ("close_failure", "close"),
        ("archive_failure", "archive"),
        ("owner_failure", "owner_verify"),
        ("foreign_target", "Runtime probe targets changed"),
        ("foreign_preparation", "Original runtime preparation required"),
        ("timeout", "Runtime probe output timed out"),
        ("invalid_chunk", "Invalid runtime output chunk"),
        ("extra_output", "Unexpected additional runtime output"),
    ],
)
def test_diagnostic_supervised_lifecycle(
    evidence, monkeypatch, tmp_path,
    mode, expected_error, diagnostic_live_preparation,
):
    with monkeypatch.context() as monkeypatch:
        import hashlib
        import json
        import time

        from installer import bootstrap_target
        from installer import transaction_integration
        from installer import runtime_scheme_result
        from installer.runtime_scheme_capture import (
            RuntimeSchemeCaptureError,
        )

        preparation = diagnostic_live_preparation
        evidence.diagnostic_handoff = True
        root = preparation.bootstrap_session.environment.environment_root
        targets = preparation.preflight.bootstrap.targets

        original = evidence.preparation
        evidence.preparation = preparation

        original_bind = lifecycle.bind_installer_process_transaction
        original_reserve = lifecycle.reserve_installer_process_journal
        original_journal = lifecycle.verify_installer_process_journal
        original_exclusive = lifecycle.verify_exclusive_installer_process_journal
        original_binding = (
            process_transaction_binding.verify_installer_process_binding
        )
        original_log_journal = (
            process_transaction_binding.verify_installer_process_journal
        )
        original_handle = lifecycle.verify_installer_supervisor_handle
        original_completion = (
            process_release_guard.verify_exclusive_installer_completion
        )

        def adapt(function):
            def wrapped(value, *args, **kwargs):
                assert value is preparation
                return function(original, *args, **kwargs)
            return wrapped

        for name, function in (
            ("bind_installer_process_transaction", original_bind),
            ("reserve_installer_process_journal", original_reserve),
            ("verify_installer_process_journal", original_journal),
            ("verify_exclusive_installer_process_journal", original_exclusive),
            ("verify_installer_supervisor_handle", original_handle),
        ):
            monkeypatch.setattr(
                lifecycle, name, adapt(function)
            )

        monkeypatch.setattr(
            process_transaction_binding,
            "verify_installer_process_binding",
            adapt(original_binding),
        )

        monkeypatch.setattr(
            process_transaction_binding,
            "verify_installer_process_journal",
            adapt(original_log_journal),
        )

        monkeypatch.setattr(
            process_release_guard,
            "verify_exclusive_installer_completion",
            adapt(original_completion),
        )

        original_isolation = __import__('installer.process_execution', fromlist=['prepare_isolated_installer_process']).prepare_isolated_installer_process

        @contextmanager
        def isolation(value, **kwargs):
            assert value is preparation
            assert kwargs["phase"] == "runtime_scheme_probe"
            assert kwargs["timeout"] == 300

            kwargs["expected_backend_sha256"] = (
                "523da3e7399044be5163aee6f57a77a6"
                "bef7454376e28f0a0627920bae1b76b6"
            )

            with original_isolation(value, **kwargs) as prepared:
                yield prepared

        monkeypatch.setattr(
            lifecycle,
            "prepare_isolated_installer_process",
            isolation,
        )

        preparation_checks = []

        def verify_completed(value, capability, reservation, persisted):
            assert value is preparation
            assert capability is evidence.capability
            assert reservation is evidence.reservation
            assert persisted is evidence.persisted

            preparation_checks.append(value)

            if mode == "foreign_preparation":
                return object()

            return value

        monkeypatch.setattr(
            transaction_integration,
            "verify_live_completed_preparation",
            verify_completed,
        )


        report = {
            "version": 1,
            "interpreter": str(root / "bin/python"),
            "python_version": [3, 14, 4],
            "scheme": "venv",
            "paths": {
                name: str(getattr(targets, name))
                for name in ("purelib", "platlib", "scripts", "data")
            },
        }

        payload = (
            json.dumps(report, separators=(",", ":")) + "\n"
        ).encode()

        clock = [1000.0]

        monkeypatch.setattr(
            time, "monotonic", lambda: clock[0]
        )

        def collect(
            supervisor, callback, *,
            raw_output, abort_requested,
        ):
            assert supervisor is evidence.supervisor
            assert evidence.released
            assert raw_output is True
            assert not abort_requested()

            if mode == "foreign_target":
                monkeypatch.setattr(
                    bootstrap_target,
                    "validate_bootstrap_targets",
                    lambda *args: object(),
                )


            if mode == "timeout":
                clock[0] += 301
                assert abort_requested()
                return

            if mode == "invalid_chunk":
                callback("not bytes")
                return

            for offset in range(0, len(payload), 17):
                callback(payload[offset:offset + 17])

            if mode == "extra_output":
                callback(b"unexpected")

        monkeypatch.setattr(
            process_supervisor_output,
            "collect_supervisor_output",
            collect,
        )

        results = []
        factory = runtime_scheme_result.prepare_runtime_scheme_result

        def prepare_result(*args):
            result = factory(*args)
            results.append(result)
            return result

        monkeypatch.setattr(
            runtime_scheme_result,
            "prepare_runtime_scheme_result",
            prepare_result,
        )

        failures = {
            "close_failure": "close",
            "archive_failure": "archive",
            "owner_failure": "owner_verify",
        }

        evidence.failure = failures.get(mode)

        def execute():
            return lifecycle.run_supervised_installer_process(
                preparation,
                phase="runtime_scheme_probe",
                expected_backend_sha256="a" * 64,
                timeout=300,
            )

        returned = None

        if mode == "valid":
            returned = execute()
        else:
            with pytest.raises(
                (
                    lifecycle.InstallerSupervisorExecutionError,
                    RuntimeSchemeCaptureError,
                    SimulatedFailure,
                ),
                match=expected_error,
            ):
                returned = execute()

        assert evidence.released
        assert evidence.archived is (
            mode in ("valid", "owner_failure")
        )

        if mode != "close_failure":
            assert evidence.supervisor.state == "closed"

        logs = list(
            (evidence.root / "installer-process-logs")
            .glob("*.jsonl")
        )

        assert len(logs) == 1

        raw = logs[0].read_bytes()
        assert payload not in raw
        assert str(root).encode() not in raw

        records = [
            json.loads(line)
            for line in raw.splitlines()
        ]

        if mode in ("valid", "archive_failure", "owner_failure"):
            assert records[-1]["event"] == "archive_pending"
        else:
            assert records[-1]["event"] == "failed"

        assert all(
            item["phase"] == "runtime_scheme_probe"
            and item["evidence_only"] is True
            for item in records
        )

        if mode in (
            "valid", "close_failure",
            "archive_failure", "owner_failure",
        ):
            assert len(results) == 1
            assert len(preparation_checks) == 2

            result = results[0]
            assert result.returncode == 0
            assert result.runtime_scheme_sha256 == (
                hashlib.sha256(payload).hexdigest()
            )

            diagnostic = result.runtime_scheme_evidence

            assert diagnostic.destination_paths_match is True
            assert diagnostic.evidence_only is True
            assert diagnostic.runtime_scheme_verified is False
            assert diagnostic.installation_authorized is False
            assert diagnostic.execution_authorized is False
            assert diagnostic.network_authorized is False

            assert not evidence.emergency

            if mode == "valid":
                assert returned is result

                assert [
                    item["event"] for item in records
                ] == [
                    "prepared",
                    "registered",
                    "released",
                    "output_received",
                    "completion_verified",
                    "resources_closed",
                    "archive_pending",
                ]

                assert evidence.events.index("close") < (
                    evidence.events.index("archive")
                )

                assert evidence.events.index("archive") < (
                    evidence.events.index("owner_verify")
                )
            else:
                assert returned is None
        else:
            assert not results
            assert returned is None


@pytest.mark.parametrize("foreign", ["object", "namespace", "none"])
def test_diagnostic_rejects_foreign_preparation_before_binding(
    monkeypatch, foreign,
):
    import subprocess

    preparation = {
        "object": object(),
        "namespace": SimpleNamespace(),
        "none": None,
    }[foreign]

    events = []

    def forbidden(*args, **kwargs):
        events.append("unexpected")
        pytest.fail("Unexpected execution or transaction binding.")

    monkeypatch.setattr(
        lifecycle,
        "bind_installer_process_transaction",
        forbidden,
    )
    monkeypatch.setattr(
        lifecycle,
        "ProtectedSupervisorStart",
        forbidden,
    )
    monkeypatch.setattr(
        lifecycle.process_isolation,
        "verify_isolation_backend_identity",
        forbidden,
    )
    monkeypatch.setattr(subprocess, "Popen", forbidden)

    with pytest.raises(
        lifecycle.InstallerSupervisorExecutionError,
        match="Original live diagnostic preparation required",
    ):
        lifecycle.run_supervised_installer_process(
            preparation,
            phase="runtime_scheme_probe",
            expected_backend_sha256="a" * 64,
            timeout=300,
        )

    assert events == []

from tests.test_build_transaction_integration import (
    bundled_local_transaction_arguments,
    installation,
    protected_controller_runtime,
    transaction_arguments,
)


@pytest.fixture
def diagnostic_live_preparation(request):
    from installer.transaction_integration import (
        prepare_verified_transaction,
        verify_live_preparation,
        VerifiedPreparation,
    )

    arguments = request.getfixturevalue(
        "bundled_local_transaction_arguments"
    )

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:
        assert type(preparation) is VerifiedPreparation
        assert verify_live_preparation(preparation) is preparation
        yield preparation

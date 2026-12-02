"""Integrated journal, marker, reservation and exchange tests."""

from dataclasses import replace
from pathlib import Path
import hashlib
import shutil

import pytest

from app.core.instance_lock import (
    InstanceBusyError,
    runtime_instance_lock,
)

from app.core.update_guard import UPDATE_PENDING

from installer.maintenance_integration import (
    MaintenanceIntegrationError,
    verify_maintenance_runtime,
)

from updater.isolated_update_environment import (
    isolated_update_environment,
)

from updater.update_preparation_storage import encode_record

from updater.update_recovery_journal import (
    UpdateRecoveryJournal,
)

from updater.update_recovery_storage import (
    read_recovery_journal,
    publish_recovery_journal,
)

from updater.isolated_transaction_exchange import (
    _plan_digest,
)

from updater.isolated_transaction_flow import (
    TransactionFlowError,
    run_isolated_transaction,
    require_transaction_flow_authorization,
)

from tests.test_build_update_target_release import (
    target_fixture,
)


@pytest.fixture
def flow(target_fixture):
    plan, record, old, new, release = target_fixture

    with isolated_update_environment(
        simulate=True
    ) as environment:

        previous = Path(record.program_root).parent / "old"

        shutil.copytree(
            previous,
            environment.program_root,
            dirs_exist_ok=True,
        )

        for root in (
            environment.program_root / ".venv",
            environment.program_root / "backups",
        ):
            root.mkdir()
            (root / "fixture").write_bytes(b"protected")

        for root in (
            environment.runtime_root,
            environment.neighbor_root,
        ):
            (root / "fixture").write_bytes(b"protected")

        initial = UpdateRecoveryJournal(
            transaction_id=record.transaction_id,
            journal_sha256="b" * 64,
            preparation_sha256=hashlib.sha256(
                encode_record(record)
            ).hexdigest(),
            exchange_plan_sha256=_plan_digest(plan),
        )

        yield {
            "environment": environment,
            "initial": initial,
            "plan": plan,
            "record": record,
            "installed_document": old,
            "available_document": new,
            "release": release,
            "simulate": True,
        }


def test_integrated_flow(flow):
    result = run_isolated_transaction(**flow)

    environment = flow["environment"]

    assert result.exchange_verified is True
    assert result.runtime_reserved_during_exchange is True
    assert result.exchange.runtime_reserved is True
    assert result.startup_marker_retained is True
    assert result.transaction_completed is False
    assert result.backup_reverified is False
    assert result.production_authorized is False
    assert result.startup_authorized is False

    assert result.journal.history == (
        "prepared",
        "startup_blocked",
        "exchange_started",
        "exchange_verified",
    )

    assert read_recovery_journal(
        environment.control_root
    ) == result.journal

    program = environment.program_root

    assert (program / "app/changed.py").read_bytes() == b"new"
    assert (program / "app/added.py").read_bytes() == b"add"
    assert not (program / "app/removed.py").exists()

    for root in (
        program / ".venv",
        program / "backups",
        environment.runtime_root,
        environment.neighbor_root,
    ):
        assert (root / "fixture").read_bytes() == b"protected"

    assert (
        environment.runtime_root / UPDATE_PENDING
    ).is_file()

    with pytest.raises(MaintenanceIntegrationError):
        verify_maintenance_runtime(
            environment.runtime_root
        )


def test_lock_held_during_exchange(flow, monkeypatch):
    import updater.isolated_transaction_flow as module

    original = module.exchange_transaction_release
    calls = []

    def checked(*args, **kwargs):
        environment = args[0]

        assert kwargs["reservation"] is not None

        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(
                environment.runtime_root,
                create=False,
            ):
                pytest.fail("Runtime lock not held")

        calls.append(True)

        return original(*args, **kwargs)

    monkeypatch.setattr(
        module,
        "exchange_transaction_release",
        checked,
    )

    run_isolated_transaction(**flow)

    assert calls == [True]


def test_reservation_checked_during_copy(flow, monkeypatch):
    import updater.isolated_transaction_exchange as module

    original = module._copy_verified
    calls = []

    def checked(*args, **kwargs):
        environment = flow["environment"]

        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(
                environment.runtime_root,
                create=False,
            ):
                pytest.fail("Runtime lock not held")

        calls.append(True)

        return original(*args, **kwargs)

    monkeypatch.setattr(
        module,
        "_copy_verified",
        checked,
    )

    run_isolated_transaction(**flow)

    assert calls


@pytest.mark.parametrize(
    "value", [False, None, 1, "true", {}]
)
def test_explicit_simulation(flow, value):
    flow["simulate"] = value

    with pytest.raises(TransactionFlowError):
        run_isolated_transaction(**flow)

    assert read_recovery_journal(
        flow["environment"].control_root
    ) is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("transaction_id", "f" * 32),
        ("preparation_sha256", "f" * 64),
        ("exchange_plan_sha256", "f" * 64),
    ],
)
def test_invalid_initial_binding(flow, field, value):
    flow["initial"] = replace(
        flow["initial"],
        **{field: value},
    )

    with pytest.raises(TransactionFlowError):
        run_isolated_transaction(**flow)

    assert read_recovery_journal(
        flow["environment"].control_root
    ) is None


def test_existing_journal_rejected(flow):
    environment = flow["environment"]

    publish_recovery_journal(
        environment.control_root,
        flow["initial"],
        simulate=True,
    )

    with pytest.raises(TransactionFlowError):
        run_isolated_transaction(**flow)

    assert read_recovery_journal(
        environment.control_root
    ) == flow["initial"]


def test_foreign_runtime_lock(flow):
    environment = flow["environment"]

    with runtime_instance_lock(
        environment.runtime_root,
        create=True,
    ):
        with pytest.raises(TransactionFlowError):
            run_isolated_transaction(**flow)

    assert read_recovery_journal(
        environment.control_root
    ) is None


def test_exchange_failure_records_recovery(flow, monkeypatch):
    import updater.isolated_transaction_flow as module

    def fail(*args, **kwargs):
        raise OSError("Injected exchange failure")

    monkeypatch.setattr(
        module,
        "exchange_transaction_release",
        fail,
    )

    with pytest.raises(TransactionFlowError):
        run_isolated_transaction(**flow)

    environment = flow["environment"]

    current = read_recovery_journal(
        environment.control_root
    )

    assert current.state == "recovery_required"

    assert (
        environment.runtime_root / UPDATE_PENDING
    ).is_file()

    with pytest.raises(MaintenanceIntegrationError):
        verify_maintenance_runtime(
            environment.runtime_root
        )


def test_repeated_flow_rejected(flow):
    result = run_isolated_transaction(**flow)

    with pytest.raises(TransactionFlowError):
        run_isolated_transaction(**flow)

    assert read_recovery_journal(
        flow["environment"].control_root
    ) == result.journal


def test_production_always_blocked(flow):
    result = run_isolated_transaction(**flow)

    for value in (result, None, True, {}):
        with pytest.raises(TransactionFlowError):
            require_transaction_flow_authorization(value)


def test_integrated_backup_baseline(flow, monkeypatch):
    from types import SimpleNamespace
    import updater.isolated_transaction_flow as module

    calls = []
    initial = flow["initial"]

    class SourceReservation:
        def verify(self, runtime_root):
            calls.append("reservation")

    def baseline(*args, **kwargs):
        calls.append("baseline")
        return SimpleNamespace(
            transaction_id=initial.transaction_id,
            preparation_sha256=initial.preparation_sha256,
            baseline_verified=True,
            backup_reverified=True,
            production_authorized=False,
        )

    original = module.exchange_transaction_release

    def exchange(*args, **kwargs):
        assert "baseline" in calls
        calls.append("exchange")
        return original(*args, **kwargs)

    monkeypatch.setattr(
        module, "verify_backup_baseline", baseline
    )
    monkeypatch.setattr(
        module, "exchange_transaction_release", exchange
    )

    flow["backup_context"] = (
        None,
        None,
        SimpleNamespace(
            runtime_root=flow["environment"].runtime_root
        ),
        SourceReservation(),
        None,
    )

    result = run_isolated_transaction(**flow)

    assert result.backup_reverified is True
    assert result.exchange_verified is True
    assert result.production_authorized is False
    assert calls.count("baseline") == 1
    assert calls.index("baseline") < calls.index("exchange")


def test_failed_baseline_prevents_exchange(flow, monkeypatch):
    import updater.isolated_transaction_flow as module

    environment = flow["environment"]
    program = environment.program_root

    def rejected(*args, **kwargs):
        raise ValueError("Backup baseline rejected")

    def forbidden(*args, **kwargs):
        pytest.fail("Exchange after failed backup verification")

    monkeypatch.setattr(
        module, "verify_backup_baseline", rejected
    )
    monkeypatch.setattr(
        module, "exchange_transaction_release", forbidden
    )

    flow["backup_context"] = (
        None, None, None, None, None
    )

    with pytest.raises(TransactionFlowError):
        run_isolated_transaction(**flow)

    assert (program / "app/changed.py").read_bytes() == b"old"
    assert not (program / "app/added.py").exists()
    assert read_recovery_journal(
        environment.control_root
    ) is None
    assert not (
        environment.runtime_root / UPDATE_PENDING
    ).exists()


def test_actual_exchange_rollback(flow, monkeypatch):
    import updater.isolated_transaction_exchange as module

    environment = flow["environment"]
    program = environment.program_root

    def snapshot():
        return {
            str(file.relative_to(program)): (
                file.read_bytes(),
                file.stat().st_mode,
            )
            for file in program.rglob("*")
            if file.is_file()
        }

    before = snapshot()
    calls = []

    original = module._prune_retired_directories

    def injected_failure(*args, **kwargs):
        calls.append("prune")

        if len(calls) == 1:
            assert snapshot() != before
            raise OSError("Injected failure after exchange")

        return original(*args, **kwargs)

    monkeypatch.setattr(
        module,
        "_prune_retired_directories",
        injected_failure,
    )

    with pytest.raises(TransactionFlowError):
        run_isolated_transaction(**flow)

    assert len(calls) == 2
    assert snapshot() == before

    assert (
        program / "app/changed.py"
    ).read_bytes() == b"old"

    assert not (
        program / "app/added.py"
    ).exists()

    journal = read_recovery_journal(
        environment.control_root
    )

    assert journal.state == "rolled_back"
    assert journal.history[-4:] == (
        "recovery_required",
        "rollback_started",
        "rollback_verified",
        "rolled_back",
    )

    assert (
        environment.runtime_root / UPDATE_PENDING
    ).exists()


@pytest.mark.parametrize(
    "release_marker", [False, True]
)
def test_transaction_completion(
    flow, monkeypatch, release_marker
):
    from types import SimpleNamespace
    import updater.isolated_transaction_flow as module

    initial = flow["initial"]

    class SourceReservation:
        def verify(self, runtime_root):
            pass

    def baseline(*args, **kwargs):
        return SimpleNamespace(
            transaction_id=initial.transaction_id,
            preparation_sha256=initial.preparation_sha256,
            baseline_verified=True,
            backup_reverified=True,
            production_authorized=False,
        )

    monkeypatch.setattr(
        module, "verify_backup_baseline", baseline
    )

    environment = flow["environment"]

    flow["backup_context"] = (
        None,
        None,
        SimpleNamespace(
            runtime_root=environment.runtime_root
        ),
        SourceReservation(),
        None,
    )

    flow["complete"] = True
    flow["release_startup_marker"] = release_marker

    result = run_isolated_transaction(**flow)

    assert result.transaction_completed is True
    assert result.backup_reverified is True
    assert result.exchange_verified is True
    assert result.journal.state == "completed"

    assert result.journal.history[-2:] == (
        "exchange_verified",
        "completed",
    )

    assert read_recovery_journal(
        environment.control_root
    ) == result.journal

    assert result.startup_authorized is False
    assert result.production_authorized is False

    assert result.startup_marker_retained is not release_marker

    assert (
        environment.runtime_root / UPDATE_PENDING
    ).exists() is not release_marker


def test_completion_requires_backup(flow):
    flow["complete"] = True

    with pytest.raises(TransactionFlowError):
        run_isolated_transaction(**flow)

    environment = flow["environment"]

    assert read_recovery_journal(
        environment.control_root
    ) is None

    assert not (
        environment.runtime_root / UPDATE_PENDING
    ).exists()

    assert (
        environment.program_root / "app/changed.py"
    ).read_bytes() == b"old"

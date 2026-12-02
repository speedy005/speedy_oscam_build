"""Mandatory update backup transaction integration tests."""

from dataclasses import replace
import subprocess
import sys

import pytest

from app.core.instance_lock import (
    InstanceBusyError,
    runtime_instance_lock,
)

from installer.shared_runtime_reservation import (
    SharedRuntimeReservationError,
)

from updater.update_backup_transaction import (
    UpdateBackupTransactionError,
    prepare_update_with_backup,
    require_update_execution,
)

from updater.update_transaction import (
    inspect_update_transaction,
)

from tests.test_build_update_rollback_integration import (
    real_backup_fixture,
    assert_original_data,
)


@pytest.fixture
def mandatory_fixture(real_backup_fixture):
    preflight, service = real_backup_fixture[:2]

    control = service.control_root.parent / "mandatory-control"
    control.mkdir(mode=0o700)

    with runtime_instance_lock(
        service.runtime_root, create=True
    ):
        pass

    return real_backup_fixture, control


def prepare(fixture, **kwargs):
    original, control = fixture
    preflight, service = original[:2]

    return prepare_update_with_backup(
        preflight,
        service,
        control,
        **kwargs,
    )


def assert_locked(runtime):
    with pytest.raises(InstanceBusyError):
        with runtime_instance_lock(runtime, create=False):
            pytest.fail("Runtime lock released")


def test_mandatory_backup_success(mandatory_fixture):
    original, control = mandatory_fixture
    service = original[1]

    with prepare(
        mandatory_fixture, confirmed=True
    ) as evidence:

        assert evidence.backup_verified is True
        assert evidence.preparation_only is True
        assert evidence.rollback_verified is False
        assert evidence.update_authorized is False
        assert evidence.update_performed is False
        assert evidence.production_authorized is False

        assert evidence.backup.backup.reason == "before_update"

        assert service.verify(
            evidence.backup.backup.backup_id
        ) == evidence.backup.backup

        assert_locked(service.runtime_root)

        reservation = evidence.transaction.reservation

        reservation.verify(service.runtime_root)

    state = inspect_update_transaction(control)

    assert state.state == "preparation_complete"
    assert state.revision == 2

    with pytest.raises(SharedRuntimeReservationError):
        reservation.verify(service.runtime_root)

    assert_original_data(original)


@pytest.mark.parametrize(
    "confirmed", [False, None, 1, "yes"]
)
def test_confirmation_required(
    mandatory_fixture, confirmed
):
    original, control = mandatory_fixture
    service = original[1]

    with pytest.raises(UpdateBackupTransactionError):
        with prepare(
            mandatory_fixture, confirmed=confirmed
        ):
            pytest.fail("Unconfirmed backup accepted")

    assert inspect_update_transaction(control) is None
    assert not service.catalog()


def test_backup_failure_aborts_transaction(
    mandatory_fixture,
):
    original, control = mandatory_fixture
    service = original[1]

    def progress(phase, completed, total):
        assert_locked(service.runtime_root)

        if phase == "backup_archiving":
            raise RuntimeError("Injected archive failure")

    with pytest.raises(UpdateBackupTransactionError):
        with prepare(
            mandatory_fixture,
            confirmed=True,
            progress=progress,
        ):
            pytest.fail("Preparation continued without backup")

    assert inspect_update_transaction(
        control
    ).state == "aborted"

    assert not service.catalog()

    with runtime_instance_lock(
        service.runtime_root, create=False
    ):
        pass

    assert_original_data(original)


def test_corrupted_backup_aborts_transaction(
    mandatory_fixture,
):
    original, control = mandatory_fixture

    with pytest.raises(UpdateBackupTransactionError):
        with prepare(
            mandatory_fixture, confirmed=True
        ) as evidence:

            archive = (
                evidence.backup.backup.directory
                / "speedy-oscam-backup.tar.gz"
            )

            with archive.open("ab") as stream:
                stream.write(b"corrupted")

    assert inspect_update_transaction(
        control
    ).state == "aborted"

    assert_original_data(original)


def test_missing_backup_aborts_transaction(
    mandatory_fixture,
):
    original, control = mandatory_fixture

    with pytest.raises(UpdateBackupTransactionError):
        with prepare(
            mandatory_fixture, confirmed=True
        ) as evidence:

            archive = (
                evidence.backup.backup.directory
                / "speedy-oscam-backup.tar.gz"
            )

            archive.unlink()

    assert inspect_update_transaction(
        control
    ).state == "aborted"

    assert_original_data(original)


def test_body_failure_preserves_verified_backup(
    mandatory_fixture,
):
    original, control = mandatory_fixture
    service = original[1]

    with pytest.raises(UpdateBackupTransactionError):
        with prepare(
            mandatory_fixture, confirmed=True
        ) as evidence:

            backup = evidence.backup.backup

            raise RuntimeError("Injected preparation failure")

    assert inspect_update_transaction(
        control
    ).state == "aborted"

    assert service.verify(backup.backup_id) == backup

    assert_original_data(original)


def test_busy_runtime_prevents_backup(
    mandatory_fixture,
):
    original, control = mandatory_fixture
    service = original[1]

    with runtime_instance_lock(
        service.runtime_root, create=False
    ):
        with pytest.raises(UpdateBackupTransactionError):
            with prepare(
                mandatory_fixture, confirmed=True
            ):
                pytest.fail("Busy runtime accepted")

    assert not service.catalog()

    assert inspect_update_transaction(
        control
    ).state == "aborted"


def test_overlapping_control_rejected(
    mandatory_fixture,
):
    original, control = mandatory_fixture
    preflight, service = original[:2]

    with pytest.raises(UpdateBackupTransactionError):
        with prepare_update_with_backup(
            preflight,
            service,
            service.control_root,
            confirmed=True,
        ):
            pytest.fail("Overlapping control accepted")

    assert not service.catalog()
    assert inspect_update_transaction(control) is None


def test_invalid_preflight_prevents_backup(
    mandatory_fixture,
):
    original, control = mandatory_fixture
    preflight, service = original[:2]

    invalid = replace(
        preflight,
        static_preflight_verified=False,
    )

    with pytest.raises(UpdateBackupTransactionError):
        with prepare_update_with_backup(
            invalid,
            service,
            control,
            confirmed=True,
        ):
            pytest.fail("Invalid preflight accepted")

    assert not service.catalog()

    assert inspect_update_transaction(
        control
    ).state == "aborted"


def test_production_execution_blocked(
    mandatory_fixture,
):
    with prepare(
        mandatory_fixture, confirmed=True
    ) as evidence:

        with pytest.raises(UpdateBackupTransactionError):
            require_update_execution(evidence)

        forged = replace(
            evidence,
            production_authorized=True,
            update_authorized=True,
        )

        with pytest.raises(UpdateBackupTransactionError):
            require_update_execution(forged)


def test_manual_backup_preserved(mandatory_fixture):
    original, control = mandatory_fixture
    service = original[1]

    manual = service.create(reason="manual")

    with prepare(
        mandatory_fixture, confirmed=True
    ) as evidence:

        automatic = evidence.backup.backup

        assert automatic.backup_id != manual.backup_id
        assert service.verify(manual.backup_id) == manual

    assert service.verify(manual.backup_id) == manual
    assert service.verify(automatic.backup_id) == automatic

    assert_original_data(original)


def test_cross_process_lock_through_publication(
    mandatory_fixture,
):
    original, control = mandatory_fixture
    service = original[1]

    code = """
import sys
from pathlib import Path
from app.core.instance_lock import (
    InstanceBusyError,
    runtime_instance_lock,
)

try:
    with runtime_instance_lock(
        Path(sys.argv[1]), create=False
    ):
        sys.exit(0)
except InstanceBusyError:
    sys.exit(23)
"""

    def check():
        return subprocess.run(
            [
                sys.executable,
                "-c",
                code,
                str(service.runtime_root),
            ],
            capture_output=True,
            timeout=15,
            check=False,
        )

    phases = set()

    def progress(phase, completed, total):
        if phase in (
            "backup_archiving",
            "backup_publication",
        ) and phase not in phases:

            assert check().returncode == 23

            phases.add(phase)

    with prepare(
        mandatory_fixture,
        confirmed=True,
        progress=progress,
    ) as evidence:

        assert check().returncode == 23

        assert phases == {
            "backup_archiving",
            "backup_publication",
        }

        assert evidence.backup_verified is True

    assert check().returncode == 0

    assert inspect_update_transaction(
        control
    ).state == "preparation_complete"

    assert_original_data(original)

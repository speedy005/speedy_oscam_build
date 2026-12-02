"""Real release revalidation under the update runtime lock."""

from dataclasses import replace

import pytest

from app.core.instance_lock import (
    InstanceBusyError,
    runtime_instance_lock,
)

from installer.release_manifest import manifest_bytes

from updater.locked_update_preflight import (
    LockedUpdatePreflightError,
    prepare_locked_update,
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
def locked_fixture(real_backup_fixture):
    preflight, service = real_backup_fixture[:2]

    control = service.control_root.parent / "locked-control"
    control.mkdir(mode=0o700)

    with runtime_instance_lock(
        service.runtime_root, create=True
    ):
        pass

    installed = preflight.comparison.installed
    available = preflight.comparison.available

    arguments = {
        "previous": preflight,
        "service": service,
        "control_root": control,
        "installed_identity": installed.identity,
        "installed_document": manifest_bytes(
            installed.manifest
        ),
        "available_identity": available.identity,
        "available_document": manifest_bytes(
            available.manifest
        ),
        "confirmed": True,
    }

    return real_backup_fixture, arguments


def prepare(fixture, **overrides):
    arguments = dict(fixture[1])
    arguments.update(overrides)

    return prepare_locked_update(**arguments)


def state(fixture):
    return inspect_update_transaction(
        fixture[1]["control_root"]
    )


def service_for(fixture):
    return fixture[1]["service"]


def assert_locked(runtime):
    with pytest.raises(InstanceBusyError):
        with runtime_instance_lock(runtime, create=False):
            pytest.fail("Runtime lock released")


def test_real_locked_preflight(locked_fixture):
    service = service_for(locked_fixture)

    with prepare(locked_fixture) as evidence:
        assert evidence.release_rechecked is True
        assert evidence.backup_verified is True
        assert evidence.preparation_only is True
        assert evidence.release_authentication_verified is False
        assert evidence.environment_verified is False
        assert evidence.production_authorized is False
        assert evidence.update_authorized is False
        assert evidence.update_performed is False

        assert evidence.preflight == (
            locked_fixture[1]["previous"]
        )

        assert_locked(service.runtime_root)

        assert service.verify(
            evidence.backup.backup.backup_id
        ) == evidence.backup.backup

    assert state(locked_fixture).state == (
        "preparation_complete"
    )

    assert_original_data(locked_fixture[0])


@pytest.mark.parametrize(
    "confirmed", [False, None, 1, "yes"]
)
def test_confirmation_required(
    locked_fixture, confirmed
):
    with pytest.raises(LockedUpdatePreflightError):
        with prepare(
            locked_fixture, confirmed=confirmed
        ):
            pytest.fail("Unconfirmed preparation accepted")

    assert state(locked_fixture) is None
    assert not service_for(locked_fixture).catalog()


@pytest.mark.parametrize(
    "filename",
    ["VERSION", "app/rollback_fixture.py"],
)
def test_changed_file_before_backup(
    locked_fixture, filename
):
    service = service_for(locked_fixture)
    path = service.program_root / filename

    with path.open("ab") as stream:
        stream.write(b"changed")

    with pytest.raises(LockedUpdatePreflightError):
        with prepare(locked_fixture):
            pytest.fail("Changed release accepted")

    assert state(locked_fixture).state == "aborted"
    assert not service.catalog()


def test_missing_file_before_backup(locked_fixture):
    service = service_for(locked_fixture)

    (
        service.program_root
        / "app/rollback_fixture.py"
    ).unlink()

    with pytest.raises(LockedUpdatePreflightError):
        with prepare(locked_fixture):
            pytest.fail("Incomplete release accepted")

    assert state(locked_fixture).state == "aborted"
    assert not service.catalog()


def test_unexpected_file_before_backup(locked_fixture):
    service = service_for(locked_fixture)

    (
        service.program_root / "unexpected.py"
    ).write_text("unexpected = True\n")

    with pytest.raises(LockedUpdatePreflightError):
        with prepare(locked_fixture):
            pytest.fail("Unexpected file accepted")

    assert state(locked_fixture).state == "aborted"
    assert not service.catalog()


@pytest.mark.parametrize(
    "document",
    ["installed_document", "available_document"],
)
def test_changed_release_document(
    locked_fixture, document
):
    original = locked_fixture[1][document]

    with pytest.raises(LockedUpdatePreflightError):
        with prepare(
            locked_fixture,
            **{document: original + b" "},
        ):
            pytest.fail("Changed manifest accepted")

    assert state(locked_fixture).state == "aborted"
    assert not service_for(locked_fixture).catalog()


@pytest.mark.parametrize(
    "document",
    ["installed_document", "available_document"],
)
def test_mutable_release_document_rejected(
    locked_fixture, document
):
    original = locked_fixture[1][document]

    with pytest.raises(LockedUpdatePreflightError):
        with prepare(
            locked_fixture,
            **{document: bytearray(original)},
        ):
            pytest.fail("Mutable manifest accepted")

    assert state(locked_fixture) is None
    assert not service_for(locked_fixture).catalog()


def test_changed_preflight_rejected(locked_fixture):
    previous = locked_fixture[1]["previous"]

    invalid = replace(
        previous,
        static_preflight_verified=False,
    )

    with pytest.raises(LockedUpdatePreflightError):
        with prepare(
            locked_fixture, previous=invalid
        ):
            pytest.fail("Invalid preflight accepted")

    assert not service_for(locked_fixture).catalog()


def test_changed_channel_rejected(locked_fixture):
    with pytest.raises(LockedUpdatePreflightError):
        with prepare(
            locked_fixture, channel="preview"
        ):
            pytest.fail("Different channel accepted")

    assert state(locked_fixture).state == "aborted"
    assert not service_for(locked_fixture).catalog()


def test_change_during_publication(locked_fixture):
    service = service_for(locked_fixture)

    def progress(phase, completed, total):
        assert_locked(service.runtime_root)

        if phase == "backup_publication":
            path = (
                service.program_root
                / "app/rollback_fixture.py"
            )

            with path.open("ab") as stream:
                stream.write(b"changed during publication")

    with pytest.raises(LockedUpdatePreflightError):
        with prepare(
            locked_fixture, progress=progress
        ):
            pytest.fail("Changed release accepted")

    assert state(locked_fixture).state == "aborted"

    # A successfully published safety backup remains
    # available even when subsequent checks fail.
    entries = service.catalog()

    assert len(entries) == 1
    assert entries[0].status == "verified"


def test_change_after_yield_aborts(locked_fixture):
    service = service_for(locked_fixture)

    with pytest.raises(LockedUpdatePreflightError):
        with prepare(locked_fixture) as evidence:
            backup = evidence.backup.backup

            path = (
                service.program_root
                / "app/rollback_fixture.py"
            )

            with path.open("ab") as stream:
                stream.write(b"changed after backup")

    assert state(locked_fixture).state == "aborted"
    assert service.verify(backup.backup_id) == backup


def test_corrupted_backup_aborts(locked_fixture):
    with pytest.raises(LockedUpdatePreflightError):
        with prepare(locked_fixture) as evidence:
            archive = (
                evidence.backup.backup.directory
                / "speedy-oscam-backup.tar.gz"
            )

            with archive.open("ab") as stream:
                stream.write(b"corrupted")

    assert state(locked_fixture).state == "aborted"


def test_busy_runtime_rejected(locked_fixture):
    service = service_for(locked_fixture)

    with runtime_instance_lock(
        service.runtime_root, create=False
    ):
        with pytest.raises(LockedUpdatePreflightError):
            with prepare(locked_fixture):
                pytest.fail("Busy runtime accepted")

    assert state(locked_fixture).state == "aborted"
    assert not service.catalog()


def test_production_execution_blocked(locked_fixture):
    with prepare(locked_fixture) as evidence:
        with pytest.raises(LockedUpdatePreflightError):
            require_update_execution(evidence)

        forged = replace(
            evidence,
            production_authorized=True,
            update_authorized=True,
        )

        with pytest.raises(LockedUpdatePreflightError):
            require_update_execution(forged)


# Persistent preparation integration.

from updater.update_preparation_storage import (
    encode_record,
    read_update_preparation,
    publish_update_preparation,
)


def persistent_path(fixture, record):
    return fixture[1]["control_root"] / (
        "update-preparation-"
        + record.transaction_id
        + ".json"
    )


def test_persistent_record_binding(locked_fixture):
    service = service_for(locked_fixture)
    control = locked_fixture[1]["control_root"]

    with prepare(locked_fixture) as evidence:
        record = evidence.record
        entry = evidence.backup.backup

        assert record.transaction_id == (
            evidence.transaction.transaction_id
        )

        assert record.transaction_id == (
            state(locked_fixture).transaction_id
        )

        assert record.program_root == str(
            service.program_root
        )

        assert record.runtime_root == str(
            service.runtime_root
        )

        assert record.archive_root == str(
            service.archive_root
        )

        assert record.installed == (
            evidence.preflight.comparison.installed.identity
        )

        assert record.available == (
            evidence.preflight.comparison.available.identity
        )

        assert record.channel == "stable"
        assert record.backup_id == entry.backup_id
        assert record.archive_sha256 == entry.sha256

        assert record.backup_manifest_sha256 == (
            entry.manifest_sha256
        )

        assert record.archive_size == entry.size

        assert record.evidence_only is True
        assert record.production_authorized is False
        assert record.update_authorized is False
        assert record.update_performed is False

        assert read_update_preparation(
            control, record.transaction_id
        ) == record

        assert state(locked_fixture).state == (
            "preflight_verified"
        )

        assert_locked(service.runtime_root)

    assert state(locked_fixture).state == (
        "preparation_complete"
    )

    assert read_update_preparation(
        control, record.transaction_id
    ) == record

    assert service.verify(record.backup_id) == entry

    assert_original_data(locked_fixture[0])


def test_missing_persistent_record_aborts(locked_fixture):
    service = service_for(locked_fixture)

    with pytest.raises(LockedUpdatePreflightError):
        with prepare(locked_fixture) as evidence:
            record = evidence.record
            entry = evidence.backup.backup

            persistent_path(
                locked_fixture, record
            ).unlink()

    assert state(locked_fixture).state == "aborted"
    assert service.verify(record.backup_id) == entry


def test_corrupted_persistent_record_aborts(
    locked_fixture
):
    with pytest.raises(LockedUpdatePreflightError):
        with prepare(locked_fixture) as evidence:
            path = persistent_path(
                locked_fixture, evidence.record
            )

            with path.open("ab") as stream:
                stream.write(b"corrupted")

    assert state(locked_fixture).state == "aborted"


@pytest.mark.parametrize(
    "field,value",
    [
        ("archive_sha256", "1" * 64),
        ("backup_manifest_sha256", "2" * 64),
        ("archive_size", 123),
        (
            "backup_id",
            "backup-20261128T120000Z-" + "3" * 32,
        ),
        ("channel", "preview"),
    ],
)
def test_recomputed_record_mismatch_aborts(
    locked_fixture, field, value
):
    with pytest.raises(LockedUpdatePreflightError):
        with prepare(locked_fixture) as evidence:
            changed = replace(
                evidence.record,
                **{field: value},
            )

            path = persistent_path(
                locked_fixture, evidence.record
            )

            path.write_bytes(encode_record(changed))

    assert state(locked_fixture).state == "aborted"


def test_record_publication_failure_aborts(
    locked_fixture, monkeypatch
):
    import updater.locked_update_preflight as integration

    def fail(control, record):
        assert_locked(
            service_for(locked_fixture).runtime_root
        )

        raise OSError("Simulated publication failure")

    monkeypatch.setattr(
        integration,
        "publish_update_preparation",
        fail,
    )

    with pytest.raises(LockedUpdatePreflightError):
        with prepare(locked_fixture):
            pytest.fail("Publication failure accepted")

    assert state(locked_fixture).state == "aborted"

    entries = service_for(locked_fixture).catalog()

    assert len(entries) == 1
    assert entries[0].status == "verified"


def test_record_preserved_after_caller_failure(
    locked_fixture
):
    control = locked_fixture[1]["control_root"]

    with pytest.raises(LockedUpdatePreflightError):
        with prepare(locked_fixture) as evidence:
            record = evidence.record

            raise RuntimeError("Simulated caller failure")

    assert state(locked_fixture).state == "aborted"

    assert read_update_preparation(
        control, record.transaction_id
    ) == record

    assert service_for(locked_fixture).verify(
        record.backup_id
    ).status == "verified"


def test_previous_transaction_record_preserved(
    locked_fixture
):
    control = locked_fixture[1]["control_root"]

    with prepare(locked_fixture) as first:
        original = first.record

    original_path = persistent_path(
        locked_fixture, original
    )

    original_bytes = original_path.read_bytes()

    with prepare(locked_fixture) as second:
        current = second.record

        assert current.transaction_id != (
            original.transaction_id
        )

        assert current.backup_id != original.backup_id

        assert original_path.read_bytes() == original_bytes

    assert state(locked_fixture).transaction_id == (
        current.transaction_id
    )

    assert state(locked_fixture).state == (
        "preparation_complete"
    )

    for record in (original, current):
        assert read_update_preparation(
            control, record.transaction_id
        ) == record


def test_no_record_for_invalid_release(locked_fixture):
    service = service_for(locked_fixture)
    control = locked_fixture[1]["control_root"]

    path = service.program_root / "VERSION"
    path.write_text("9.9.9\n")

    with pytest.raises(LockedUpdatePreflightError):
        with prepare(locked_fixture):
            pytest.fail("Invalid release accepted")

    assert state(locked_fixture).state == "aborted"

    assert not list(
        control.glob("update-preparation-*.json")
    )

    assert not service.catalog()


def test_record_not_overwritten(locked_fixture):
    control = locked_fixture[1]["control_root"]

    with prepare(locked_fixture) as evidence:
        record = evidence.record
        path = persistent_path(locked_fixture, record)
        before = path.read_bytes()

        from updater.update_preparation_storage import (
            UpdatePreparationStorageError,
        )

        with pytest.raises(UpdatePreparationStorageError):
            publish_update_preparation(control, record)

        assert path.read_bytes() == before

    assert state(locked_fixture).state == (
        "preparation_complete"
    )


def test_record_symlink_aborts(locked_fixture):
    with pytest.raises(LockedUpdatePreflightError):
        with prepare(locked_fixture) as evidence:
            path = persistent_path(
                locked_fixture, evidence.record
            )

            target = path.with_suffix(".original")

            path.rename(target)
            path.symlink_to(target)

    assert state(locked_fixture).state == "aborted"

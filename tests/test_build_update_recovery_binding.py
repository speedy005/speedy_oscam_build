"""Persistent update recovery binding tests."""

from dataclasses import replace
import hashlib

import pytest

from installer.installation_transaction import (
    JOURNAL_NAME,
    preparation_transaction,
    inspect_transaction,
    encode_transaction,
)

from updater.update_preparation_storage import (
    publish_update_preparation,
    encode_record,
)

from updater.update_recovery_binding import (
    UpdateRecoveryBindingError,
    inspect_completed_update_preparation,
    reverify_update_recovery_binding,
    require_recovery_authorization,
)

from tests.test_build_update_preparation_storage import (
    record_fixture,
    record_path,
)


def prepare(
    fixture,
    *,
    operation="update",
    publish=True,
    complete=True,
):
    control, template = fixture

    with preparation_transaction(
        control, operation
    ) as transaction:

        transaction.transition("preflight_verified")

        record = replace(
            template,
            transaction_id=(
                transaction.state.transaction_id
            ),
        )

        if publish:
            publish_update_preparation(
                control, record
            )

        if complete:
            transaction.transition(
                "preparation_complete"
            )

    return control, record


@pytest.fixture
def completed_fixture(record_fixture):
    return prepare(record_fixture)


def test_completed_binding(completed_fixture):
    control, record = completed_fixture

    result = inspect_completed_update_preparation(
        control
    )

    journal = inspect_transaction(control)

    assert result.transaction_id == record.transaction_id
    assert result.record == record

    assert result.journal_sha256 == hashlib.sha256(
        encode_transaction(journal)
    ).hexdigest()

    assert result.preparation_sha256 == hashlib.sha256(
        encode_record(record)
    ).hexdigest()

    assert result.preparation_complete is True
    assert result.evidence_only is True

    for field in (
        "recovery_journal_created",
        "backup_reverified",
        "runtime_reserved",
        "release_authentication_verified",
        "recovery_authorized",
        "startup_authorized",
        "update_authorized",
        "update_performed",
        "production_authorized",
    ):
        assert getattr(result, field) is False


def test_binding_read_only(completed_fixture):
    control, _ = completed_fixture

    def snapshot():
        return {
            path.name: (
                path.read_bytes(),
                path.stat().st_ino,
                path.stat().st_mode,
                path.stat().st_mtime_ns,
                path.stat().st_ctime_ns,
            )
            for path in control.iterdir()
        }

    before = snapshot()

    inspect_completed_update_preparation(control)

    assert snapshot() == before


def test_reverify_binding(completed_fixture):
    control, _ = completed_fixture

    evidence = inspect_completed_update_preparation(
        control
    )

    assert reverify_update_recovery_binding(
        control, evidence
    ) == evidence


def test_missing_journal(record_fixture):
    control, _ = record_fixture

    with pytest.raises(UpdateRecoveryBindingError):
        inspect_completed_update_preparation(control)

    assert not list(control.iterdir())


def test_missing_record(record_fixture):
    control, _ = prepare(
        record_fixture, publish=False
    )

    with pytest.raises(UpdateRecoveryBindingError):
        inspect_completed_update_preparation(control)


def test_aborted_preparation(record_fixture):
    control, _ = prepare(
        record_fixture, complete=False
    )

    assert inspect_transaction(control).state == "aborted"

    with pytest.raises(UpdateRecoveryBindingError):
        inspect_completed_update_preparation(control)


@pytest.mark.parametrize(
    "operation", ["install", "backup", "restore"]
)
def test_wrong_operation(record_fixture, operation):
    control, _ = prepare(
        record_fixture, operation=operation
    )

    with pytest.raises(UpdateRecoveryBindingError):
        inspect_completed_update_preparation(control)


@pytest.mark.parametrize(
    "phase", ["preparing", "preflight_verified"]
)
def test_incomplete_preparation(record_fixture, phase):
    control, _ = record_fixture

    with preparation_transaction(
        control, "update"
    ) as transaction:

        if phase == "preflight_verified":
            transaction.transition(phase)

        with pytest.raises(UpdateRecoveryBindingError):
            inspect_completed_update_preparation(control)


@pytest.mark.parametrize(
    "kind", ["journal", "record"]
)
@pytest.mark.parametrize(
    "damage",
    ["corrupt", "missing", "symlink", "hardlink", "mode"],
)
def test_unsafe_persistent_evidence(
    completed_fixture, kind, damage
):
    control, record = completed_fixture

    path = (
        control / JOURNAL_NAME
        if kind == "journal"
        else record_path(control, record)
    )

    if damage == "corrupt":
        path.write_bytes(b"invalid")

    elif damage == "missing":
        path.unlink()

    elif damage == "symlink":
        original = control / "original"
        path.rename(original)
        path.symlink_to(original)

    elif damage == "hardlink":
        (control / "alias").hardlink_to(path)

    else:
        path.chmod(0o644)

    with pytest.raises(UpdateRecoveryBindingError):
        inspect_completed_update_preparation(control)


def test_historical_record_not_current(completed_fixture):
    control, old_record = completed_fixture

    evidence = inspect_completed_update_preparation(
        control
    )

    _, new_record = prepare((control, old_record))

    assert new_record.transaction_id != (
        old_record.transaction_id
    )

    assert record_path(control, old_record).is_file()

    current = inspect_completed_update_preparation(
        control
    )

    assert current.record == new_record

    with pytest.raises(UpdateRecoveryBindingError):
        reverify_update_recovery_binding(
            control, evidence
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("journal_sha256", "0" * 64),
        ("preparation_sha256", "0" * 64),
        ("transaction_id", "0" * 32),
        ("preparation_complete", 1),
        ("evidence_only", False),
        ("backup_reverified", True),
        ("runtime_reserved", True),
        ("recovery_journal_created", True),
        ("recovery_authorized", True),
        ("startup_authorized", True),
        ("update_authorized", True),
        ("update_performed", True),
        ("production_authorized", True),
    ],
)
def test_modified_binding(
    completed_fixture, field, value
):
    control, _ = completed_fixture

    evidence = inspect_completed_update_preparation(
        control
    )

    changed = replace(evidence, **{field: value})

    with pytest.raises(UpdateRecoveryBindingError):
        reverify_update_recovery_binding(
            control, changed
        )


def test_modified_nested_record(completed_fixture):
    control, _ = completed_fixture

    evidence = inspect_completed_update_preparation(
        control
    )

    changed = replace(
        evidence,
        record=replace(
            evidence.record,
            archive_size=8192,
        ),
    )

    with pytest.raises(UpdateRecoveryBindingError):
        reverify_update_recovery_binding(
            control, changed
        )


def test_changed_journal_during_inspection(
    completed_fixture, monkeypatch
):
    import updater.update_recovery_binding as binding

    control, _ = completed_fixture

    original = binding._read_journal
    calls = []

    def changed(directory):
        journal = original(directory)
        calls.append(journal)

        if len(calls) > 1:
            return replace(
                journal,
                transaction_id="0" * 32,
            )

        return journal

    monkeypatch.setattr(
        binding, "_read_journal", changed
    )

    with pytest.raises(UpdateRecoveryBindingError):
        inspect_completed_update_preparation(control)

    assert len(calls) == 2


def test_changed_record_during_inspection(
    completed_fixture, monkeypatch
):
    import updater.update_recovery_binding as binding

    control, _ = completed_fixture

    original = binding._read
    calls = []

    def changed(directory, transaction_id):
        record = original(directory, transaction_id)
        calls.append(record)

        if len(calls) > 1:
            return replace(
                record,
                archive_size=8192,
            )

        return record

    monkeypatch.setattr(binding, "_read", changed)

    with pytest.raises(UpdateRecoveryBindingError):
        inspect_completed_update_preparation(control)

    assert len(calls) == 2


@pytest.mark.parametrize("authorized", [False, True])
def test_recovery_authorization_blocked(
    completed_fixture, authorized
):
    control, _ = completed_fixture

    evidence = inspect_completed_update_preparation(
        control
    )

    changed = replace(
        evidence,
        recovery_authorized=authorized,
        production_authorized=authorized,
    )

    with pytest.raises(UpdateRecoveryBindingError):
        require_recovery_authorization(changed)

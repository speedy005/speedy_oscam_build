import pytest

from installer.installation_session import SESSION_LOCK

from installer.installation_transaction import (
    JOURNAL_NAME,
    TransactionState,
    encode_transaction,
    preparation_transaction,
)

from installer.transaction_recovery import (
    diagnose_transaction,
)


@pytest.fixture
def control(tmp_path):
    root = tmp_path / "transaction-control"
    root.mkdir(mode=0o700)
    return root


def create_lock(control):
    path = control / SESSION_LOCK
    path.touch()
    path.chmod(0o600)
    return path


def create_journal(control, phase, revision):
    state = TransactionState(
        transaction_id="a" * 32,
        operation="install",
        state=phase,
        revision=revision,
    )

    path = control / JOURNAL_NAME
    path.write_bytes(encode_transaction(state))
    path.chmod(0o600)

    return state


def test_idle_without_creating_files(control):
    result = diagnose_transaction(control)

    assert result.status == "idle"
    assert result.new_transaction_possible is True
    assert list(control.iterdir()) == []


def test_idle_with_existing_lock(control):
    create_lock(control)

    assert diagnose_transaction(control).status == "idle"


def test_active_transaction(control):
    with preparation_transaction(control, "install"):
        result = diagnose_transaction(control)

        assert result.status == "busy"
        assert result.lock_busy is True
        assert result.new_transaction_possible is False


@pytest.mark.parametrize(
    "phase,revision",
    [('preparing', 0), ('preflight_verified', 1), ('execution_started', 2), ('execution_verified', 3), ('recovery_required', 3), ('recovery_required', 4)],
)
def test_interrupted_transaction(
    control, phase, revision
):
    create_lock(control)

    state = create_journal(
        control, phase, revision
    )

    result = diagnose_transaction(control)

    assert result.status == "interrupted"
    assert result.transaction == state
    assert result.recovery_required is True
    assert result.new_transaction_possible is False


@pytest.mark.parametrize(
    "phase,revision",
    [
        ("aborted", 1),
        ("aborted", 2),
        ("preparation_complete", 2),
    ],
)
def test_terminal_transaction(
    control, phase, revision
):
    create_lock(control)

    state = create_journal(
        control, phase, revision
    )

    result = diagnose_transaction(control)

    assert result.status == phase
    assert result.transaction == state
    assert result.recovery_required is False
    assert result.new_transaction_possible is True


def test_corrupted_journal(control):
    create_lock(control)

    journal = control / JOURNAL_NAME
    journal.write_bytes(b"corrupted")
    journal.chmod(0o600)

    result = diagnose_transaction(control)

    assert result.status == "invalid_journal"
    assert result.recovery_required is True
    assert journal.read_bytes() == b"corrupted"


def test_missing_lock(control):
    create_journal(control, "preparing", 0)

    result = diagnose_transaction(control)

    assert result.status == "missing_lock"
    assert result.recovery_required is True
    assert not (control / SESSION_LOCK).exists()


def test_unsafe_lock_permissions(control):
    path = create_lock(control)
    path.chmod(0o644)

    assert (
        diagnose_transaction(control).status
        == "unsafe_lock"
    )


def test_nonempty_lock(control):
    path = create_lock(control)
    path.write_bytes(b"unexpected")

    assert (
        diagnose_transaction(control).status
        == "unsafe_lock"
    )


def test_lock_hardlink(control):
    path = create_lock(control)
    (control / "alias").hardlink_to(path)

    assert (
        diagnose_transaction(control).status
        == "unsafe_lock"
    )


def test_lock_symlink(control, tmp_path):
    external = tmp_path / "external"
    external.write_bytes(b"preserve")

    (control / SESSION_LOCK).symlink_to(external)

    result = diagnose_transaction(control)

    assert result.recovery_required is True
    assert result.new_transaction_possible is False
    assert external.read_bytes() == b"preserve"


def test_unsafe_control_directory(control):
    control.chmod(0o755)

    assert (
        diagnose_transaction(control).status
        == "unavailable"
    )


def test_missing_control_directory(tmp_path):
    path = tmp_path / "missing"

    result = diagnose_transaction(path)

    assert result.status == "unavailable"
    assert not path.exists()


def test_diagnosis_authorization_disabled(control):
    result = diagnose_transaction(control)

    assert result.read_only is True
    assert result.recovery_authorized is False
    assert result.installation_authorized is False
    assert result.execution_performed is False


def test_diagnosis_preserves_journal(control):
    create_lock(control)
    create_journal(control, "preparing", 0)

    journal = control / JOURNAL_NAME

    before = journal.read_bytes()
    timestamp = journal.stat().st_mtime_ns

    diagnose_transaction(control)

    assert journal.read_bytes() == before
    assert journal.stat().st_mtime_ns == timestamp


def test_diagnosis_releases_lock(control):
    create_lock(control)

    diagnose_transaction(control)

    with preparation_transaction(control, "install"):
        pass


def test_completed_transaction_diagnosis(control):
    with preparation_transaction(
        control, "install"
    ) as transaction:
        transaction.transition("preflight_verified")
        transaction.transition("preparation_complete")

    result = diagnose_transaction(control)

    assert result.status == "preparation_complete"
    assert result.new_transaction_possible is True

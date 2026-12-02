"""Integrated restore transaction fixture tests."""

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from installer.restore_transaction_flow import (
    _run_isolated_transaction,
    RestoreTransactionFlowError,
)

from installer.restore_journal import (
    inspect_restore_journal,
)

from installer.restore_completion import (
    verify_restore_completion,
)

from app.core.instance_lock import (
    runtime_instance_lock,
)


@pytest.fixture
def sandbox():
    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:
        root = Path(directory).resolve()

        for name in (
            "program",
            "runtime",
            "restored-program",
            "restored-runtime",
            "control",
        ):
            (root / name).mkdir(mode=0o700)

        (root / "program/VERSION").write_text(
            "1.0.0\n"
        )

        (root / "runtime/settings.json").write_text(
            "original\n"
        )

        (root / "restored-program/VERSION").write_text(
            "2.0.0\n"
        )

        (root / "restored-runtime/settings.json").write_text(
            "restored\n"
        )

        yield root


def verify(sandbox):
    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    control = (
        sandbox / "control"
        / journal.transaction_id
    )

    exchanges = tuple(
        (
            control / scope,
            sandbox / scope,
            sandbox / ("restored-" + scope),
            sandbox / (scope + "-rollback"),
        )
        for scope in ("program", "runtime")
    )

    return verify_restore_completion(
        sandbox / "program",
        sandbox / "runtime",
        control,
        exchanges,
        transaction_id=journal.transaction_id,
    )


def test_complete_transaction(sandbox):
    result = _run_isolated_transaction(sandbox)

    assert result.state == "committed"
    assert result.operations == 2

    assert (
        sandbox / "program/VERSION"
    ).read_text() == "2.0.0\n"

    assert (
        sandbox / "runtime/settings.json"
    ).read_text() == "restored\n"

    assert verify(sandbox).manifest_verified


@pytest.mark.parametrize("failure_at", [1, 2])
def test_cross_scope_rollback(sandbox, failure_at):
    def progress(phase, completed, total):
        if completed == failure_at:
            raise RuntimeError("Injected interruption")

    with pytest.raises(
        RuntimeError,
        match="Injected interruption",
    ):
        _run_isolated_transaction(
            sandbox, progress=progress
        )

    assert (
        sandbox / "program/VERSION"
    ).read_text() == "1.0.0\n"

    assert (
        sandbox / "runtime/settings.json"
    ).read_text() == "original\n"

    assert verify(sandbox).state == "rolled_back"


def test_create_file(sandbox):
    (
        sandbox / "restored-program/new.txt"
    ).write_text("new")

    result = _run_isolated_transaction(sandbox)

    assert result.operations == 3
    assert (
        sandbox / "program/new.txt"
    ).read_text() == "new"

    assert verify(sandbox).manifest_verified


def test_remove_file(sandbox):
    (
        sandbox / "program/obsolete.txt"
    ).write_text("obsolete")

    _run_isolated_transaction(sandbox)

    assert not (
        sandbox / "program/obsolete.txt"
    ).exists()

    assert verify(sandbox).manifest_verified


def test_preserve_virtual_environment(sandbox):
    venv = sandbox / "program/.venv"
    venv.mkdir()

    marker = venv / "marker"
    marker.write_text("preserve")

    _run_isolated_transaction(sandbox)

    assert marker.read_text() == "preserve"
    assert verify(sandbox).manifest_verified


def test_progress(sandbox):
    events = []

    _run_isolated_transaction(
        sandbox,
        progress=lambda *args: events.append(args),
    )

    assert events == [
        ("restore_applying", 1, 2),
        ("restore_applying", 2, 2),
    ]


def test_lock_busy(sandbox):
    with runtime_instance_lock(
        sandbox / "runtime"
    ):
        with pytest.raises(Exception):
            _run_isolated_transaction(sandbox)

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_protected_nested_exchange_rejected(sandbox):
    from installer.restore_grouped_exchange import (
        RestoreGroupedExchangeError,
    )

    original = sandbox / "program/nested"
    restored = sandbox / "restored-program/nested"

    original.mkdir()
    restored.mkdir()

    (original / "file").write_text("old")
    (restored / "file").write_text("new")

    (original / "__pycache__").mkdir()

    with pytest.raises(
        RestoreGroupedExchangeError,
        match="protected",
    ):
        _run_isolated_transaction(sandbox)

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_external_root_rejected(tmp_path):
    with pytest.raises(
        RestoreTransactionFlowError,
        match="isolated fixture",
    ):
        _run_isolated_transaction(tmp_path)


def test_startup_not_unlocked(sandbox):
    result = _run_isolated_transaction(sandbox)

    assert result.production_authorized is False
    assert result.startup_unlocked is False

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "committed"


def test_repeat_transaction_blocked(sandbox):
    _run_isolated_transaction(sandbox)

    with pytest.raises(Exception):
        _run_isolated_transaction(sandbox)


def test_rollback_preserves_original_inode(sandbox):
    path = sandbox / "program/VERSION"
    original = path.stat().st_ino

    def fail(*args):
        raise RuntimeError("Injected interruption")

    with pytest.raises(RuntimeError):
        _run_isolated_transaction(
            sandbox, progress=fail
        )

    assert path.stat().st_ino == original
    assert verify(sandbox).state == "rolled_back"


def test_transaction_binding_created(sandbox):
    from installer.restore_transaction_binding import (
        BINDING_NAME,
    )

    result = _run_isolated_transaction(sandbox)

    path = (
        sandbox / "control"
        / result.transaction_id
        / BINDING_NAME
    )

    assert path.is_file()
    assert path.stat().st_mode & 0o777 == 0o600
    assert verify(sandbox).manifest_verified


def test_transaction_binding_before_first_move(
    sandbox, monkeypatch
):
    import installer.restore_transaction_flow as flow

    original = flow.create_restore_binding
    calls = []

    def checked(control, identifier, exchanges):
        assert (
            sandbox / "program/VERSION"
        ).read_text() != (
            sandbox / "restored-program/VERSION"
        ).read_text()

        calls.append(identifier)

        return original(
            control, identifier, exchanges
        )

    monkeypatch.setattr(
        flow, "create_restore_binding", checked
    )

    result = _run_isolated_transaction(sandbox)

    assert calls == [result.transaction_id]


def test_transaction_binding_creation_failure(
    sandbox, monkeypatch
):
    import installer.restore_transaction_flow as flow

    from installer.restore_transaction_binding import (
        RestoreTransactionBindingError,
    )

    original = (
        sandbox / "program/VERSION"
    ).read_bytes()

    def fail(*args, **kwargs):
        raise RestoreTransactionBindingError(
            "Injected binding failure."
        )

    monkeypatch.setattr(
        flow, "create_restore_binding", fail
    )

    with pytest.raises(
        RestoreTransactionBindingError
    ):
        _run_isolated_transaction(sandbox)

    assert (
        sandbox / "program/VERSION"
    ).read_bytes() == original

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "prepared"


def test_transaction_binding_tamper_blocks_commit(
    sandbox,
):
    from installer.restore_transaction_binding import (
        BINDING_NAME,
        RestoreTransactionBindingError,
    )

    def tamper(phase, completed, total):
        if completed == total:
            journal = inspect_restore_journal(
                sandbox / "runtime"
            )

            path = (
                sandbox / "control"
                / journal.transaction_id
                / BINDING_NAME
            )

            path.write_bytes(b"invalid\n")

    with pytest.raises(
        RestoreTransactionBindingError
    ):
        _run_isolated_transaction(
            sandbox, progress=tamper
        )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert journal.state != "committed"
    assert journal.state != "rolled_back"


def test_transaction_binding_retained_after_rollback(
    sandbox,
):
    from installer.restore_transaction_binding import (
        BINDING_NAME,
    )

    def fail(phase, completed, total):
        raise RuntimeError("Injected interruption")

    with pytest.raises(
        RuntimeError,
        match="Injected interruption",
    ):
        _run_isolated_transaction(
            sandbox, progress=fail
        )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert journal.state == "rolled_back"

    assert (
        sandbox / "control"
        / journal.transaction_id
        / BINDING_NAME
    ).is_file()

    assert verify(sandbox).manifest_verified


def test_transaction_binding_verified_repeatedly(
    sandbox, monkeypatch
):
    import installer.restore_transaction_flow as flow

    original = flow.verify_restore_binding
    calls = []

    def checked(control, identifier, exchanges):
        calls.append(identifier)

        return original(
            control, identifier, exchanges
        )

    monkeypatch.setattr(
        flow, "verify_restore_binding", checked
    )

    result = _run_isolated_transaction(sandbox)

    assert len(calls) >= 4
    assert set(calls) == {result.transaction_id}


def bound_evidence(sandbox):
    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    control = (
        sandbox / "control"
        / journal.transaction_id
    )

    exchanges = tuple(
        (
            control / scope,
            sandbox / scope,
            sandbox / ("restored-" + scope),
            sandbox / (scope + "-rollback"),
        )
        for scope in ("program", "runtime")
    )

    return (
        sandbox / "program",
        sandbox / "runtime",
        control,
        exchanges,
    ), journal.transaction_id


def test_bound_completion_committed(sandbox):
    from installer.restore_bound_recovery import (
        verify_bound_restore_completion,
    )

    _run_isolated_transaction(sandbox)

    evidence, identifier = bound_evidence(
        sandbox
    )

    result = verify_bound_restore_completion(
        *evidence,
        transaction_id=identifier,
    )

    assert result.state == "committed"
    assert result.manifest_verified
    assert not result.startup_unlocked


@pytest.mark.parametrize("damage", [
    "missing",
    "corrupt",
    "permissions",
])
def test_bound_completion_invalid_binding(
    sandbox, damage
):
    from installer.restore_bound_recovery import (
        verify_bound_restore_completion,
        RestoreBoundRecoveryError,
    )

    from installer.restore_transaction_binding import (
        BINDING_NAME,
    )

    _run_isolated_transaction(sandbox)

    evidence, identifier = bound_evidence(
        sandbox
    )

    path = evidence[2] / BINDING_NAME

    if damage == "missing":
        path.unlink()

    elif damage == "corrupt":
        path.write_bytes(b"invalid\n")

    else:
        path.chmod(0o644)

    with pytest.raises(
        RestoreBoundRecoveryError
    ):
        verify_bound_restore_completion(
            *evidence,
            transaction_id=identifier,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "committed"


def test_bound_completion_replaced_directory(
    sandbox,
):
    from installer.restore_bound_recovery import (
        verify_bound_restore_completion,
        RestoreBoundRecoveryError,
    )

    _run_isolated_transaction(sandbox)

    evidence, identifier = bound_evidence(
        sandbox
    )

    path = evidence[3][0][2]

    path.rename(
        path.with_name(path.name + "-original")
    )

    path.mkdir(mode=0o700)

    with pytest.raises(
        RestoreBoundRecoveryError
    ):
        verify_bound_restore_completion(
            *evidence,
            transaction_id=identifier,
        )


def test_bound_completion_rolled_back(sandbox):
    from installer.restore_bound_recovery import (
        verify_bound_restore_completion,
    )

    def fail(*args):
        raise RuntimeError("Injected interruption")

    with pytest.raises(
        RuntimeError,
        match="Injected interruption",
    ):
        _run_isolated_transaction(
            sandbox, progress=fail
        )

    evidence, identifier = bound_evidence(
        sandbox
    )

    result = verify_bound_restore_completion(
        *evidence,
        transaction_id=identifier,
    )

    assert result.state == "rolled_back"
    assert result.manifest_verified
    assert not result.startup_unlocked


def test_bound_rollback_rejects_committed(sandbox):
    from installer.restore_bound_recovery import (
        resume_bound_restore_rollback,
        RestoreBoundRecoveryError,
    )

    _run_isolated_transaction(sandbox)

    evidence, identifier = bound_evidence(
        sandbox
    )

    before = (
        sandbox / "program/VERSION"
    ).read_bytes()

    with pytest.raises(
        RestoreBoundRecoveryError,
        match="Rollback state required",
    ):
        resume_bound_restore_rollback(
            *evidence,
            transaction_id=identifier,
        )

    assert (
        sandbox / "program/VERSION"
    ).read_bytes() == before


def test_bound_rollback_resume(sandbox, monkeypatch):
    import installer.restore_transaction_flow as flow

    from installer.restore_bound_recovery import (
        resume_bound_restore_rollback,
    )

    original = (
        sandbox / "program/VERSION"
    ).read_bytes()

    def interrupt(*args, **kwargs):
        raise RuntimeError("Rollback interrupted")

    def fail(*args):
        raise RuntimeError("Injected interruption")

    with monkeypatch.context() as patch:
        patch.setattr(
            flow,
            "resume_restore_rollback",
            interrupt,
        )

        with pytest.raises(RuntimeError):
            _run_isolated_transaction(
                sandbox, progress=fail
            )

    evidence, identifier = bound_evidence(
        sandbox
    )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"

    result = resume_bound_restore_rollback(
        *evidence,
        transaction_id=identifier,
    )

    assert result.ledger_clear
    assert result.manifest_verified
    assert not result.startup_unlocked

    assert (
        sandbox / "program/VERSION"
    ).read_bytes() == original

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"


def test_bound_rollback_invalid_binding(
    sandbox, monkeypatch
):
    import installer.restore_transaction_flow as flow

    from installer.restore_bound_recovery import (
        resume_bound_restore_rollback,
        RestoreBoundRecoveryError,
    )

    from installer.restore_transaction_binding import (
        BINDING_NAME,
    )

    def interrupt(*args, **kwargs):
        raise RuntimeError("Rollback interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(
            flow,
            "resume_restore_rollback",
            interrupt,
        )

        with pytest.raises(RuntimeError):
            _run_isolated_transaction(
                sandbox, progress=interrupt
            )

    evidence, identifier = bound_evidence(
        sandbox
    )

    (evidence[2] / BINDING_NAME).unlink()

    with pytest.raises(
        RestoreBoundRecoveryError
    ):
        resume_bound_restore_rollback(
            *evidence,
            transaction_id=identifier,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"


def test_bound_completion_wrong_identifier(
    sandbox,
):
    from installer.restore_bound_recovery import (
        verify_bound_restore_completion,
        RestoreBoundRecoveryError,
    )

    _run_isolated_transaction(sandbox)

    evidence, identifier = bound_evidence(
        sandbox
    )

    wrong = (
        "0" * 32
        if identifier != "0" * 32
        else "1" * 32
    )

    with pytest.raises(
        RestoreBoundRecoveryError
    ):
        verify_bound_restore_completion(
            *evidence,
            transaction_id=wrong,
        )


def interrupted_bound_rollback(
    sandbox, monkeypatch
):
    import installer.restore_transaction_flow as flow

    def interrupt(*args, **kwargs):
        raise RuntimeError("Injected interruption")

    with monkeypatch.context() as patch:
        patch.setattr(
            flow,
            "resume_restore_rollback",
            interrupt,
        )

        with pytest.raises(RuntimeError):
            _run_isolated_transaction(
                sandbox, progress=interrupt
            )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"

    return bound_evidence(sandbox)


def test_finalize_bound_rollback(
    sandbox, monkeypatch
):
    from installer.restore_bound_recovery import (
        finalize_bound_restore_rollback,
        verify_bound_restore_completion,
    )

    evidence, identifier = interrupted_bound_rollback(
        sandbox, monkeypatch
    )

    result = finalize_bound_restore_rollback(
        *evidence,
        transaction_id=identifier,
    )

    assert result.ledger_clear
    assert result.manifest_verified
    assert not result.startup_unlocked
    assert not result.production_authorized

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolled_back"

    completion = verify_bound_restore_completion(
        *evidence,
        transaction_id=identifier,
    )

    assert completion.state == "rolled_back"
    assert completion.manifest_verified


def test_finalize_after_previous_resume(
    sandbox, monkeypatch
):
    from installer.restore_bound_recovery import (
        resume_bound_restore_rollback,
        finalize_bound_restore_rollback,
    )

    evidence, identifier = interrupted_bound_rollback(
        sandbox, monkeypatch
    )

    resume_bound_restore_rollback(
        *evidence,
        transaction_id=identifier,
    )

    result = finalize_bound_restore_rollback(
        *evidence,
        transaction_id=identifier,
    )

    assert result.reversed_moves == 0
    assert result.ledger_clear

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolled_back"


def test_finalize_rejects_committed(sandbox):
    from installer.restore_bound_recovery import (
        finalize_bound_restore_rollback,
        RestoreBoundRecoveryError,
    )

    _run_isolated_transaction(sandbox)

    evidence, identifier = bound_evidence(sandbox)

    with pytest.raises(
        RestoreBoundRecoveryError
    ):
        finalize_bound_restore_rollback(
            *evidence,
            transaction_id=identifier,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "committed"


def test_finalize_rejects_repeated_completion(
    sandbox, monkeypatch
):
    from installer.restore_bound_recovery import (
        finalize_bound_restore_rollback,
        RestoreBoundRecoveryError,
    )

    evidence, identifier = interrupted_bound_rollback(
        sandbox, monkeypatch
    )

    finalize_bound_restore_rollback(
        *evidence,
        transaction_id=identifier,
    )

    with pytest.raises(
        RestoreBoundRecoveryError
    ):
        finalize_bound_restore_rollback(
            *evidence,
            transaction_id=identifier,
        )


def test_finalize_rejects_missing_binding(
    sandbox, monkeypatch
):
    from installer.restore_bound_recovery import (
        finalize_bound_restore_rollback,
        RestoreBoundRecoveryError,
    )

    from installer.restore_transaction_binding import (
        BINDING_NAME,
    )

    evidence, identifier = interrupted_bound_rollback(
        sandbox, monkeypatch
    )

    (evidence[2] / BINDING_NAME).unlink()

    with pytest.raises(
        RestoreBoundRecoveryError
    ):
        finalize_bound_restore_rollback(
            *evidence,
            transaction_id=identifier,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"


def test_finalize_rejects_unexpected_rollback_content(
    sandbox, monkeypatch
):
    from installer.restore_bound_recovery import (
        finalize_bound_restore_rollback,
        RestoreBoundRecoveryError,
    )

    evidence, identifier = interrupted_bound_rollback(
        sandbox, monkeypatch
    )

    unexpected = (
        evidence[3][0][3] / "unexpected"
    )

    unexpected.write_text("preserve this")

    with pytest.raises(
        RestoreBoundRecoveryError
    ):
        finalize_bound_restore_rollback(
            *evidence,
            transaction_id=identifier,
        )

    assert unexpected.read_text() == "preserve this"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"


def test_finalize_rejects_manifest_mismatch(
    sandbox, monkeypatch
):
    from installer.restore_bound_recovery import (
        finalize_bound_restore_rollback,
        RestoreBoundRecoveryError,
    )

    evidence, identifier = interrupted_bound_rollback(
        sandbox, monkeypatch
    )

    unexpected = (
        sandbox / "runtime/unexpected.txt"
    )

    unexpected.write_text("unexpected data")

    with pytest.raises(
        RestoreBoundRecoveryError
    ):
        finalize_bound_restore_rollback(
            *evidence,
            transaction_id=identifier,
        )

    assert unexpected.is_file()

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"


def test_finalize_journal_write_failure(
    sandbox, monkeypatch
):
    import installer.restore_bound_recovery as recovery

    evidence, identifier = interrupted_bound_rollback(
        sandbox, monkeypatch
    )

    def fail(*args, **kwargs):
        raise OSError("Injected journal write failure")

    monkeypatch.setattr(
        recovery,
        "advance_restore_journal",
        fail,
    )

    with pytest.raises(
        recovery.RestoreBoundRecoveryError
    ):
        recovery.finalize_bound_restore_rollback(
            *evidence,
            transaction_id=identifier,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"


def test_finalize_retains_transaction_evidence(
    sandbox, monkeypatch
):
    from installer.restore_bound_recovery import (
        finalize_bound_restore_rollback,
    )

    from installer.restore_transaction_binding import (
        BINDING_NAME,
    )

    evidence, identifier = interrupted_bound_rollback(
        sandbox, monkeypatch
    )

    binding = evidence[2] / BINDING_NAME
    original = binding.read_bytes()

    finalize_bound_restore_rollback(
        *evidence,
        transaction_id=identifier,
    )

    assert binding.read_bytes() == original

    for ledger_root, _, _, _ in evidence[3]:
        assert ledger_root.is_dir()

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolled_back"


def test_release_committed_restore(sandbox):
    from installer.restore_startup_release import (
        release_isolated_restore_startup,
    )

    transaction = _run_isolated_transaction(
        sandbox
    )

    result = release_isolated_restore_startup(
        sandbox,
        transaction_id=transaction.transaction_id,
    )

    assert result.state == "committed"
    assert result.manifest_verified
    assert result.journal_removed
    assert result.startup_unlocked
    assert not result.production_authorized

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_release_rolled_back_restore(sandbox):
    from installer.restore_startup_release import (
        release_isolated_restore_startup,
    )

    def fail(*args):
        raise RuntimeError("Injected interruption")

    with pytest.raises(RuntimeError):
        _run_isolated_transaction(
            sandbox, progress=fail
        )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    result = release_isolated_restore_startup(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.state == "rolled_back"
    assert result.startup_unlocked


def test_release_retains_transaction_evidence(
    sandbox,
):
    from installer.restore_startup_release import (
        release_isolated_restore_startup,
    )

    from installer.restore_transaction_binding import (
        BINDING_NAME,
    )

    transaction = _run_isolated_transaction(
        sandbox
    )

    evidence, identifier = bound_evidence(
        sandbox
    )

    binding = evidence[2] / BINDING_NAME
    original = binding.read_bytes()

    release_isolated_restore_startup(
        sandbox,
        transaction_id=identifier,
    )

    assert binding.read_bytes() == original

    for ledger_root, _, _, rollback in evidence[3]:
        assert ledger_root.is_dir()
        assert rollback.is_dir()


@pytest.mark.parametrize("damage", [
    "missing-binding",
    "corrupt-binding",
    "changed-manifest",
])
def test_release_rejects_invalid_evidence(
    sandbox, damage
):
    from installer.restore_startup_release import (
        release_isolated_restore_startup,
        RestoreStartupReleaseError,
    )

    from installer.restore_transaction_binding import (
        BINDING_NAME,
    )

    transaction = _run_isolated_transaction(
        sandbox
    )

    evidence, identifier = bound_evidence(
        sandbox
    )

    binding = evidence[2] / BINDING_NAME

    if damage == "missing-binding":
        binding.unlink()

    elif damage == "corrupt-binding":
        binding.write_bytes(b"invalid\n")

    else:
        (
            sandbox / "program/VERSION"
        ).write_text("unexpected")

    with pytest.raises(
        RestoreStartupReleaseError
    ):
        release_isolated_restore_startup(
            sandbox,
            transaction_id=identifier,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "committed"


def test_release_rejects_incomplete_rollback(
    sandbox, monkeypatch
):
    from installer.restore_startup_release import (
        release_isolated_restore_startup,
        RestoreStartupReleaseError,
    )

    evidence, identifier = interrupted_bound_rollback(
        sandbox, monkeypatch
    )

    with pytest.raises(
        RestoreStartupReleaseError,
        match="Terminal restore state required",
    ):
        release_isolated_restore_startup(
            sandbox,
            transaction_id=identifier,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"


def test_release_rejects_wrong_identifier(sandbox):
    from installer.restore_startup_release import (
        release_isolated_restore_startup,
        RestoreStartupReleaseError,
    )

    result = _run_isolated_transaction(sandbox)

    wrong = (
        "0" * 32
        if result.transaction_id != "0" * 32
        else "1" * 32
    )

    with pytest.raises(
        RestoreStartupReleaseError
    ):
        release_isolated_restore_startup(
            sandbox,
            transaction_id=wrong,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is not None


def test_release_rejects_repeated_call(sandbox):
    from installer.restore_startup_release import (
        release_isolated_restore_startup,
        RestoreStartupReleaseError,
    )

    result = _run_isolated_transaction(sandbox)

    release_isolated_restore_startup(
        sandbox,
        transaction_id=result.transaction_id,
    )

    with pytest.raises(
        RestoreStartupReleaseError
    ):
        release_isolated_restore_startup(
            sandbox,
            transaction_id=result.transaction_id,
        )


def test_release_rejects_external_directory(tmp_path):
    from installer.restore_startup_release import (
        release_isolated_restore_startup,
        RestoreStartupReleaseError,
    )

    with pytest.raises(
        RestoreStartupReleaseError,
        match="Isolated restore sandbox required",
    ):
        release_isolated_restore_startup(
            tmp_path,
            transaction_id="a" * 32,
        )


def test_release_rejects_busy_runtime(sandbox):
    from installer.restore_startup_release import (
        release_isolated_restore_startup,
        RestoreStartupReleaseError,
    )

    from installer.maintenance_lock import (
        runtime_instance_lock,
    )

    result = _run_isolated_transaction(sandbox)

    with runtime_instance_lock(
        sandbox / "runtime", create=True
    ):
        with pytest.raises(
            RestoreStartupReleaseError
        ):
            release_isolated_restore_startup(
                sandbox,
                transaction_id=result.transaction_id,
            )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is not None


def test_release_persistent_receipt(sandbox):
    import json

    from installer.restore_startup_release import (
        release_isolated_restore_startup,
    )

    from installer.restore_release_receipt import (
        RECEIPT_NAME,
    )

    result = _run_isolated_transaction(sandbox)

    evidence, identifier = bound_evidence(sandbox)

    release_isolated_restore_startup(
        sandbox,
        transaction_id=identifier,
    )

    path = evidence[2] / RECEIPT_NAME

    document = json.loads(
        path.read_bytes()
    )["document"]

    assert document["transaction_id"] == identifier
    assert document["state"] == "committed"
    assert document["release_prepared"]
    assert document["manifest_sha256"] == (
        result.manifest_sha256
    )

    assert path.stat().st_mode & 0o777 == 0o600
    assert path.stat().st_nlink == 1


@pytest.mark.parametrize("blocked_call", [1, 2, 3])
def test_release_process_evidence_blocks_release(
    sandbox, monkeypatch, blocked_call
):
    import installer.restore_startup_release as release

    result = _run_isolated_transaction(sandbox)

    calls = []
    original = release.require_process_evidence_clear

    def checked(root):
        calls.append(root)

        if len(calls) == blocked_call:
            raise RuntimeError(
                "Injected persistent process evidence."
            )

        return original(root)

    monkeypatch.setattr(
        release,
        "require_process_evidence_clear",
        checked,
    )

    with pytest.raises(
        release.RestoreStartupReleaseError
    ):
        release.release_isolated_restore_startup(
            sandbox,
            transaction_id=result.transaction_id,
        )

    assert len(calls) == blocked_call

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "committed"


def test_release_receipt_failure_retains_marker(
    sandbox, monkeypatch
):
    import installer.restore_startup_release as release

    result = _run_isolated_transaction(sandbox)

    def fail(*args, **kwargs):
        raise OSError("Injected receipt failure")

    monkeypatch.setattr(
        release,
        "persist_restore_release_receipt",
        fail,
    )

    with pytest.raises(
        release.RestoreStartupReleaseError
    ):
        release.release_isolated_restore_startup(
            sandbox,
            transaction_id=result.transaction_id,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "committed"


def test_release_existing_receipt_mismatch(
    sandbox,
):
    from installer.restore_startup_release import (
        release_isolated_restore_startup,
        RestoreStartupReleaseError,
    )

    from installer.restore_release_receipt import (
        RECEIPT_NAME,
    )

    _run_isolated_transaction(sandbox)

    evidence, identifier = bound_evidence(sandbox)

    path = evidence[2] / RECEIPT_NAME
    path.write_bytes(b"invalid\n")
    path.chmod(0o600)

    with pytest.raises(
        RestoreStartupReleaseError
    ):
        release_isolated_restore_startup(
            sandbox,
            transaction_id=identifier,
        )

    assert path.read_bytes() == b"invalid\n"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is not None


def test_release_existing_receipt_reused(
    sandbox, monkeypatch
):
    import installer.restore_startup_release as release

    from installer.restore_release_receipt import (
        RECEIPT_NAME,
    )

    _run_isolated_transaction(sandbox)

    evidence, identifier = bound_evidence(sandbox)

    original = release.require_process_evidence_clear
    calls = []

    def interrupt(root):
        calls.append(root)

        if len(calls) == 3:
            raise RuntimeError(
                "Injected interruption after receipt."
            )

        return original(root)

    with monkeypatch.context() as patch:
        patch.setattr(
            release,
            "require_process_evidence_clear",
            interrupt,
        )

        with pytest.raises(
            release.RestoreStartupReleaseError
        ):
            release.release_isolated_restore_startup(
                sandbox,
                transaction_id=identifier,
            )

    path = evidence[2] / RECEIPT_NAME

    before = path.stat()
    raw = path.read_bytes()

    result = release.release_isolated_restore_startup(
        sandbox,
        transaction_id=identifier,
    )

    assert result.startup_unlocked
    assert path.read_bytes() == raw
    assert path.stat().st_ino == before.st_ino


def test_release_fsync_failure_reinstates_marker(
    sandbox, monkeypatch
):
    import os
    import stat

    import installer.restore_startup_release as release

    from app.core.restore_guard import RESTORE_JOURNAL

    result = _run_isolated_transaction(sandbox)

    runtime = sandbox / "runtime"
    runtime_info = runtime.stat()

    original = os.fsync
    failures = []

    def checked(descriptor):
        info = os.fstat(descriptor)

        if (
            not failures
            and stat.S_ISDIR(info.st_mode)
            and (info.st_dev, info.st_ino)
            == (
                runtime_info.st_dev,
                runtime_info.st_ino,
            )
            and not (runtime / RESTORE_JOURNAL).exists()
        ):
            failures.append(True)
            raise OSError("Injected release fsync failure")

        return original(descriptor)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", checked)

        with pytest.raises(
            release.RestoreStartupReleaseError,
            match="journal reinstated",
        ):
            release.release_isolated_restore_startup(
                sandbox,
                transaction_id=result.transaction_id,
            )

    assert failures == [True]

    journal = inspect_restore_journal(runtime)

    assert journal.state == "committed"
    assert journal.transaction_id == result.transaction_id

    retry = release.release_isolated_restore_startup(
        sandbox,
        transaction_id=result.transaction_id,
    )

    assert retry.startup_unlocked


@pytest.mark.parametrize("kind", [
    "valid",
    "invalid",
    "directory",
    "symlink",
])
def test_persistent_release_guard_blocks_startup(
    sandbox, kind
):
    import os

    from app.core.restore_guard import (
        RESTORE_RELEASE_PENDING,
        require_restore_clear,
        RestoreRecoveryRequired,
    )

    runtime = sandbox / "runtime"
    marker = runtime / RESTORE_RELEASE_PENDING

    if kind == "directory":
        marker.mkdir()

    elif kind == "symlink":
        marker.symlink_to("missing-target")

    else:
        marker.write_bytes(
            b"release-pending-v1:"
            + b"a" * 32
            + b"\n"
            if kind == "valid"
            else b"invalid\n"
        )

    descriptor = os.open(
        runtime, os.O_RDONLY | os.O_DIRECTORY
    )

    try:
        with pytest.raises(RestoreRecoveryRequired):
            require_restore_clear(descriptor)

    finally:
        os.close(descriptor)


def test_successful_release_removes_pending_guard(
    sandbox,
):
    from app.core.restore_guard import (
        RESTORE_RELEASE_PENDING,
    )

    from installer.restore_startup_release import (
        release_isolated_restore_startup,
    )

    result = _run_isolated_transaction(sandbox)

    release_isolated_restore_startup(
        sandbox,
        transaction_id=result.transaction_id,
    )

    assert not (
        sandbox / "runtime" / RESTORE_RELEASE_PENDING
    ).exists()


def test_release_guard_persistence_failure(
    sandbox, monkeypatch
):
    import installer.restore_startup_release as release

    result = _run_isolated_transaction(sandbox)

    def fail(*args):
        raise OSError("Injected guard persistence failure")

    monkeypatch.setattr(
        release, "persist_release_guard", fail
    )

    with pytest.raises(
        release.RestoreStartupReleaseError
    ):
        release.release_isolated_restore_startup(
            sandbox,
            transaction_id=result.transaction_id,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "committed"


def test_interrupted_release_retains_guard(
    sandbox, monkeypatch
):
    import os

    import installer.restore_startup_release as release

    from app.core.restore_guard import (
        RESTORE_RELEASE_PENDING,
        require_restore_clear,
        RestoreRecoveryRequired,
    )

    result = _run_isolated_transaction(sandbox)

    def interrupt(*args):
        raise RuntimeError("Injected release interruption")

    monkeypatch.setattr(
        release, "clear_release_guard", interrupt
    )

    with pytest.raises(
        release.RestoreStartupReleaseError
    ):
        release.release_isolated_restore_startup(
            sandbox,
            transaction_id=result.transaction_id,
        )

    runtime = sandbox / "runtime"

    assert inspect_restore_journal(runtime) is None
    assert (
        runtime / RESTORE_RELEASE_PENDING
    ).is_file()

    descriptor = os.open(
        runtime, os.O_RDONLY | os.O_DIRECTORY
    )

    try:
        with pytest.raises(RestoreRecoveryRequired):
            require_restore_clear(descriptor)

    finally:
        os.close(descriptor)


def test_release_guard_rejects_wrong_transaction(
    sandbox,
):
    import os

    from installer.restore_release_guard import (
        persist_release_guard,
        RestoreReleaseGuardError,
    )

    descriptor = os.open(
        sandbox / "runtime",
        os.O_RDONLY | os.O_DIRECTORY,
    )

    try:
        persist_release_guard(
            descriptor, "a" * 32
        )

        with pytest.raises(RestoreReleaseGuardError):
            persist_release_guard(
                descriptor, "b" * 32
            )

    finally:
        os.close(descriptor)


def test_release_guard_preserves_manifest_digest(
    sandbox,
):
    import os

    from installer.backup_manifest import (
        prepare_backup_manifest,
    )

    from installer.restore_transaction_digest import (
        restore_manifest_digest,
    )

    from installer.restore_release_guard import (
        persist_release_guard,
    )

    program = sandbox / "program"
    runtime = sandbox / "runtime"

    before = restore_manifest_digest(
        prepare_backup_manifest(program, runtime)
    )

    descriptor = os.open(
        runtime, os.O_RDONLY | os.O_DIRECTORY
    )

    try:
        persist_release_guard(
            descriptor, "a" * 32
        )

    finally:
        os.close(descriptor)

    after = restore_manifest_digest(
        prepare_backup_manifest(program, runtime)
    )

    assert before == after


def interrupted_startup_release(
    sandbox, monkeypatch
):
    import installer.restore_startup_release as release

    from app.core.restore_guard import (
        RESTORE_RELEASE_PENDING,
    )

    transaction = _run_isolated_transaction(
        sandbox
    )

    evidence, identifier = bound_evidence(
        sandbox
    )

    def interrupt(*args):
        raise RuntimeError(
            "Injected release interruption"
        )

    with monkeypatch.context() as patch:
        patch.setattr(
            release,
            "clear_release_guard",
            interrupt,
        )

        with pytest.raises(
            release.RestoreStartupReleaseError
        ):
            release.release_isolated_restore_startup(
                sandbox,
                transaction_id=transaction.transaction_id,
            )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None

    assert (
        sandbox / "runtime"
        / RESTORE_RELEASE_PENDING
    ).is_file()

    return evidence, identifier


def test_resume_interrupted_startup_release(
    sandbox, monkeypatch
):
    from installer.restore_release_resume import (
        resume_isolated_restore_release,
    )

    from app.core.restore_guard import (
        RESTORE_RELEASE_PENDING,
    )

    evidence, identifier = interrupted_startup_release(
        sandbox, monkeypatch
    )

    result = resume_isolated_restore_release(
        sandbox,
        transaction_id=identifier,
    )

    assert result.state == "committed"
    assert result.startup_unlocked
    assert not result.production_authorized

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None

    assert not (
        sandbox / "runtime"
        / RESTORE_RELEASE_PENDING
    ).exists()


@pytest.mark.parametrize("damage", [
    "missing-receipt",
    "corrupt-receipt",
    "missing-binding",
    "changed-manifest",
])
def test_resume_release_rejects_invalid_evidence(
    sandbox, monkeypatch, damage
):
    from installer.restore_release_resume import (
        resume_isolated_restore_release,
        RestoreReleaseResumeError,
    )

    from installer.restore_release_receipt import (
        RECEIPT_NAME,
    )

    from installer.restore_transaction_binding import (
        BINDING_NAME,
    )

    from app.core.restore_guard import (
        RESTORE_RELEASE_PENDING,
    )

    evidence, identifier = interrupted_startup_release(
        sandbox, monkeypatch
    )

    control = evidence[2]

    if damage == "missing-receipt":
        (control / RECEIPT_NAME).unlink()

    elif damage == "corrupt-receipt":
        (
            control / RECEIPT_NAME
        ).write_bytes(b"invalid\n")

    elif damage == "missing-binding":
        (control / BINDING_NAME).unlink()

    else:
        (
            sandbox / "program/VERSION"
        ).write_text("unexpected modification")

    with pytest.raises(
        RestoreReleaseResumeError
    ):
        resume_isolated_restore_release(
            sandbox,
            transaction_id=identifier,
        )

    assert (
        sandbox / "runtime"
        / RESTORE_RELEASE_PENDING
    ).is_file()

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_resume_release_wrong_identifier(
    sandbox, monkeypatch
):
    from installer.restore_release_resume import (
        resume_isolated_restore_release,
        RestoreReleaseResumeError,
    )

    evidence, identifier = interrupted_startup_release(
        sandbox, monkeypatch
    )

    wrong = (
        "a" * 32
        if identifier != "a" * 32
        else "b" * 32
    )

    with pytest.raises(
        RestoreReleaseResumeError
    ):
        resume_isolated_restore_release(
            sandbox,
            transaction_id=wrong,
        )


def test_resume_release_process_evidence(
    sandbox, monkeypatch
):
    import installer.restore_release_resume as resume

    evidence, identifier = interrupted_startup_release(
        sandbox, monkeypatch
    )

    def fail(*args):
        raise RuntimeError(
            "Injected persistent process evidence"
        )

    monkeypatch.setattr(
        resume,
        "require_process_evidence_clear",
        fail,
    )

    with pytest.raises(
        resume.RestoreReleaseResumeError
    ):
        resume.resume_isolated_restore_release(
            sandbox,
            transaction_id=identifier,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_resume_release_reconstruction_failure(
    sandbox, monkeypatch
):
    import installer.restore_release_resume as resume

    from app.core.restore_guard import (
        RESTORE_RELEASE_PENDING,
    )

    evidence, identifier = interrupted_startup_release(
        sandbox, monkeypatch
    )

    def fail(*args):
        raise OSError(
            "Injected journal reconstruction failure"
        )

    monkeypatch.setattr(
        resume, "_persist", fail
    )

    with pytest.raises(
        resume.RestoreReleaseResumeError
    ):
        resume.resume_isolated_restore_release(
            sandbox,
            transaction_id=identifier,
        )

    assert (
        sandbox / "runtime"
        / RESTORE_RELEASE_PENDING
    ).is_file()


def test_resume_release_retry_after_reconstruction(
    sandbox, monkeypatch
):
    import installer.restore_release_resume as resume

    evidence, identifier = interrupted_startup_release(
        sandbox, monkeypatch
    )

    def interrupt(*args, **kwargs):
        raise RuntimeError(
            "Injected interruption after reconstruction"
        )

    with monkeypatch.context() as patch:
        patch.setattr(
            resume,
            "release_isolated_restore_startup",
            interrupt,
        )

        with pytest.raises(
            resume.RestoreReleaseResumeError
        ):
            resume.resume_isolated_restore_release(
                sandbox,
                transaction_id=identifier,
            )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert journal.transaction_id == identifier
    assert journal.state == "committed"

    result = resume.resume_isolated_restore_release(
        sandbox,
        transaction_id=identifier,
    )

    assert result.startup_unlocked


def test_resume_release_rejects_busy_runtime(
    sandbox, monkeypatch
):
    from installer.restore_release_resume import (
        resume_isolated_restore_release,
        RestoreReleaseResumeError,
    )

    from installer.maintenance_lock import (
        runtime_instance_lock,
    )

    evidence, identifier = interrupted_startup_release(
        sandbox, monkeypatch
    )

    with runtime_instance_lock(
        sandbox / "runtime", create=True
    ):
        with pytest.raises(
            RestoreReleaseResumeError
        ):
            resume_isolated_restore_release(
                sandbox,
                transaction_id=identifier,
            )


def test_resume_release_rejects_missing_guard(
    sandbox,
):
    from installer.restore_release_resume import (
        resume_isolated_restore_release,
        RestoreReleaseResumeError,
    )

    result = _run_isolated_transaction(sandbox)

    with pytest.raises(
        RestoreReleaseResumeError
    ):
        resume_isolated_restore_release(
            sandbox,
            transaction_id=result.transaction_id,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "committed"


@pytest.mark.parametrize("terminal_state", [
    "committed",
    "rolled_back",
])
@pytest.mark.parametrize("checkpoint", [
    "before_journal_unlink",
    "after_journal_unlink",
    "before_guard_clear",
])
def test_restore_release_abrupt_exit(
    sandbox, terminal_state, checkpoint
):
    import os
    import subprocess
    import sys

    from app.core.restore_guard import (
        RESTORE_RELEASE_PENDING,
        require_restore_clear,
        RestoreRecoveryRequired,
    )

    from installer.restore_release_resume import (
        resume_isolated_restore_release,
    )

    from installer.restore_release_receipt import (
        RECEIPT_NAME,
    )

    if terminal_state == "committed":
        _run_isolated_transaction(sandbox)

    else:
        def interrupt(*args):
            raise RuntimeError(
                "Injected transaction rollback"
            )

        with pytest.raises(RuntimeError):
            _run_isolated_transaction(
                sandbox, progress=interrupt
            )

    evidence, identifier = bound_evidence(sandbox)

    runtime = sandbox / "runtime"

    journal = inspect_restore_journal(runtime)

    assert journal.state == terminal_state

    worker = """
import os
import sys
from pathlib import Path

import installer.restore_startup_release as release

from app.core.restore_guard import RESTORE_JOURNAL

sandbox = Path(sys.argv[1])
identifier = sys.argv[2]
checkpoint = sys.argv[3]

original_unlink = os.unlink


def crash_unlink(path, *args, **kwargs):
    if path == RESTORE_JOURNAL:
        if checkpoint == "before_journal_unlink":
            os._exit(91)

        if checkpoint == "after_journal_unlink":
            original_unlink(path, *args, **kwargs)
            os._exit(91)

    return original_unlink(path, *args, **kwargs)


def crash_clear(*args, **kwargs):
    os._exit(91)


if checkpoint == "before_guard_clear":
    release.clear_release_guard = crash_clear
else:
    os.unlink = crash_unlink

release.release_isolated_restore_startup(
    sandbox,
    transaction_id=identifier,
)

raise SystemExit(92)
"""

    process = subprocess.run(
        [
            sys.executable,
            "-c",
            worker,
            str(sandbox),
            identifier,
            checkpoint,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert process.returncode == 91, (
        process.returncode,
        process.stdout,
        process.stderr,
    )

    marker = runtime / RESTORE_RELEASE_PENDING

    assert marker.is_file()

    receipt = evidence[2] / RECEIPT_NAME

    assert receipt.is_file()

    original_receipt = receipt.read_bytes()

    remaining = inspect_restore_journal(runtime)

    if checkpoint == "before_journal_unlink":
        assert remaining == journal

    else:
        assert remaining is None

    descriptor = os.open(
        runtime, os.O_RDONLY | os.O_DIRECTORY
    )

    try:
        with pytest.raises(RestoreRecoveryRequired):
            require_restore_clear(descriptor)

    finally:
        os.close(descriptor)

    result = resume_isolated_restore_release(
        sandbox,
        transaction_id=identifier,
    )

    assert result.state == terminal_state
    assert result.startup_unlocked
    assert result.manifest_verified
    assert not result.production_authorized

    assert inspect_restore_journal(runtime) is None
    assert not marker.exists()

    assert receipt.read_bytes() == original_receipt

    descriptor = os.open(
        runtime, os.O_RDONLY | os.O_DIRECTORY
    )

    try:
        require_restore_clear(descriptor)

    finally:
        os.close(descriptor)


@pytest.mark.parametrize("damage", [
    "receipt",
    "binding",
    "ledger",
    "manifest",
])
def test_restore_release_damaged_evidence_stays_blocked(
    sandbox, monkeypatch, damage
):
    import os

    from app.core.restore_guard import (
        RESTORE_RELEASE_PENDING,
        require_restore_clear,
        RestoreRecoveryRequired,
    )

    from installer.restore_release_resume import (
        resume_isolated_restore_release,
        RestoreReleaseResumeError,
    )

    from installer.restore_release_receipt import (
        RECEIPT_NAME,
    )

    from installer.restore_transaction_binding import (
        BINDING_NAME,
    )

    from installer.restore_move_ledger import (
        LEDGER_NAME,
    )

    evidence, identifier = interrupted_startup_release(
        sandbox, monkeypatch
    )

    runtime = sandbox / "runtime"

    if damage == "receipt":
        damaged = evidence[2] / RECEIPT_NAME

    elif damage == "binding":
        damaged = evidence[2] / BINDING_NAME

    elif damage == "ledger":
        damaged = evidence[3][0][0] / LEDGER_NAME

    else:
        damaged = sandbox / "program/VERSION"

    damaged.write_bytes(b"unexpected modification\n")

    original = damaged.read_bytes()

    for attempt in range(2):
        with pytest.raises(RestoreReleaseResumeError):
            resume_isolated_restore_release(
                sandbox,
                transaction_id=identifier,
            )

        assert damaged.read_bytes() == original

        assert (
            runtime / RESTORE_RELEASE_PENDING
        ).is_file()

        descriptor = os.open(
            runtime, os.O_RDONLY | os.O_DIRECTORY
        )

        try:
            with pytest.raises(RestoreRecoveryRequired):
                require_restore_clear(descriptor)

        finally:
            os.close(descriptor)


def test_persistent_binding_anchor_matches(sandbox):
    from installer.restore_transaction_binding import (
        verify_restore_binding,
    )

    _run_isolated_transaction(sandbox)

    evidence, identifier = bound_evidence(sandbox)

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert journal.binding_sha256 == (
        verify_restore_binding(
            evidence[2], identifier, evidence[3]
        )
    )


def test_binding_anchor_exists_before_exchange(
    sandbox,
):
    observed = []

    def progress(*args):
        journal = inspect_restore_journal(
            sandbox / "runtime"
        )

        assert journal.state == "applying"
        assert journal.binding_sha256 is not None

        observed.append(journal.binding_sha256)

    _run_isolated_transaction(
        sandbox, progress=progress
    )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert observed
    assert set(observed) == {
        journal.binding_sha256
    }


@pytest.mark.parametrize("replacement", [
    None,
    "f" * 64,
])
def test_release_rejects_changed_binding_anchor(
    sandbox, replacement
):
    from dataclasses import replace

    from installer.restore_journal import (
        encode_restore_journal,
    )

    from installer.restore_startup_release import (
        release_isolated_restore_startup,
        RestoreStartupReleaseError,
    )

    from app.core.restore_guard import RESTORE_JOURNAL

    result = _run_isolated_transaction(sandbox)

    runtime = sandbox / "runtime"

    journal = inspect_restore_journal(runtime)

    changed = replace(
        journal,
        binding_sha256=replacement,
    )

    marker = runtime / RESTORE_JOURNAL

    marker.write_bytes(
        encode_restore_journal(changed)
    )

    before = marker.read_bytes()

    with pytest.raises(RestoreStartupReleaseError):
        release_isolated_restore_startup(
            sandbox,
            transaction_id=result.transaction_id,
        )

    assert marker.read_bytes() == before


def test_rollback_preserves_binding_anchor(sandbox):
    observed = []

    def interrupt(*args):
        journal = inspect_restore_journal(
            sandbox / "runtime"
        )

        observed.append(journal.binding_sha256)

        raise RuntimeError("Injected rollback")

    with pytest.raises(RuntimeError):
        _run_isolated_transaction(
            sandbox, progress=interrupt
        )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert journal.state == "rolled_back"
    assert journal.binding_sha256 is not None
    assert observed == [journal.binding_sha256]


def test_replacement_binding_rejected(sandbox):
    from installer.restore_transaction_binding import (
        BINDING_NAME,
        create_restore_binding,
        verify_restore_binding,
    )

    from installer.restore_bound_recovery import (
        verify_bound_restore_completion,
        RestoreBoundRecoveryError,
    )

    _run_isolated_transaction(sandbox)

    evidence, identifier = bound_evidence(sandbox)

    control = evidence[2]
    exchanges = evidence[3]

    original = inspect_restore_journal(
        sandbox / "runtime"
    )

    # Change a directory identity attribute and generate
    # a new internally valid binding.
    incoming = exchanges[0][2]
    incoming.chmod(0o755)

    (control / BINDING_NAME).unlink()

    replacement = create_restore_binding(
        control, identifier, exchanges
    )

    assert replacement != original.binding_sha256

    assert verify_restore_binding(
        control, identifier, exchanges
    ) == replacement

    with pytest.raises(RestoreBoundRecoveryError):
        verify_bound_restore_completion(
            *evidence,
            transaction_id=identifier,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == original

"""Persistent dynamic restore recovery regression tests."""

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from installer.restore_coordinated_integration import (
    run_coordinated_isolated_restore,
)

from installer.restore_dynamic_recovery import (
    recover_isolated_dynamic_rollback,
    verify_isolated_dynamic_completion,
    release_isolated_dynamic_completion,
    RestoreDynamicRecoveryError,
)

from installer.restore_journal import (
    inspect_restore_journal,
)

from installer.restore_transaction_binding import (
    resolve_isolated_restore_exchanges,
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
            "control",
            "restored-program",
            "restored-runtime",
        ):
            (root / name).mkdir(mode=0o700)

        (root / "program" / "VERSION").write_text("old")
        (root / "runtime" / "settings").write_text("old")

        (root / "restored-program" / "VERSION").write_text("new")
        (root / "restored-runtime" / "settings").write_text("new")

        yield root


def interrupted(sandbox, monkeypatch):
    import installer.restore_transaction_flow as flow

    def fail_rollback(*args, **kwargs):
        raise RuntimeError("Injected rollback interruption")

    def progress(phase, current, total):
        if phase == "restore_applying":
            raise RuntimeError("Injected exchange interruption")

    with monkeypatch.context() as patch:
        patch.setattr(
            flow,
            "resume_restore_rollback",
            fail_rollback,
        )

        with pytest.raises(RuntimeError):
            run_coordinated_isolated_restore(
                sandbox,
                progress=progress,
            )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert journal.state == "rolling_back"

    return journal.transaction_id


def test_dynamic_rollback_recovery(sandbox, monkeypatch):
    transaction_id = interrupted(sandbox, monkeypatch)

    result = recover_isolated_dynamic_rollback(
        sandbox,
        transaction_id=transaction_id,
    )

    assert result.ledger_clear
    assert result.manifest_verified
    assert not result.production_authorized

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "old"


def test_recovered_terminal_state(sandbox, monkeypatch):
    transaction_id = interrupted(sandbox, monkeypatch)

    recover_isolated_dynamic_rollback(
        sandbox,
        transaction_id=transaction_id,
    )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert journal.state == "rolled_back"
    assert journal.binding_sha256 is not None


def test_recovered_completion_verified(sandbox, monkeypatch):
    transaction_id = interrupted(sandbox, monkeypatch)

    recover_isolated_dynamic_rollback(
        sandbox,
        transaction_id=transaction_id,
    )

    result = verify_isolated_dynamic_completion(
        sandbox,
        transaction_id=transaction_id,
    )

    assert result.manifest_verified
    assert result.ledger_verified
    assert not result.startup_unlocked


def test_recovered_startup_release(sandbox, monkeypatch):
    transaction_id = interrupted(sandbox, monkeypatch)

    recover_isolated_dynamic_rollback(
        sandbox,
        transaction_id=transaction_id,
    )

    result = release_isolated_dynamic_completion(
        sandbox,
        transaction_id=transaction_id,
    )

    assert result.startup_unlocked
    assert result.state == "rolled_back"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_committed_completion(sandbox):
    result = run_coordinated_isolated_restore(
        sandbox
    )

    verified = verify_isolated_dynamic_completion(
        sandbox,
        transaction_id=result.transaction.transaction_id,
    )

    assert verified.state == "committed"
    assert verified.manifest_verified


def test_committed_rollback_rejected(sandbox):
    result = run_coordinated_isolated_restore(
        sandbox
    )

    with pytest.raises(RestoreDynamicRecoveryError):
        recover_isolated_dynamic_rollback(
            sandbox,
            transaction_id=result.transaction.transaction_id,
        )


def test_incomplete_release_rejected(sandbox, monkeypatch):
    transaction_id = interrupted(sandbox, monkeypatch)

    with pytest.raises(RestoreDynamicRecoveryError):
        release_isolated_dynamic_completion(
            sandbox,
            transaction_id=transaction_id,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"


def test_wrong_transaction_rejected(sandbox, monkeypatch):
    interrupted(sandbox, monkeypatch)

    with pytest.raises(RestoreDynamicRecoveryError):
        recover_isolated_dynamic_rollback(
            sandbox,
            transaction_id="0" * 32,
        )


def test_repeated_recovery_rejected(sandbox, monkeypatch):
    transaction_id = interrupted(sandbox, monkeypatch)

    recover_isolated_dynamic_rollback(
        sandbox,
        transaction_id=transaction_id,
    )

    with pytest.raises(RestoreDynamicRecoveryError):
        recover_isolated_dynamic_rollback(
            sandbox,
            transaction_id=transaction_id,
        )


@pytest.mark.parametrize(
    "scope_index,role_index",
    [(0, 2), (0, 3), (1, 2), (1, 3)],
)
def test_changed_staging_identity_rejected(
    sandbox, monkeypatch, scope_index, role_index
):
    transaction_id = interrupted(sandbox, monkeypatch)

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    exchanges = resolve_isolated_restore_exchanges(
        sandbox,
        transaction_id,
        journal.binding_sha256,
    )

    directory = exchanges[scope_index][role_index]

    directory.chmod(0o755)

    with pytest.raises((ValueError, RuntimeError)):
        recover_isolated_dynamic_rollback(
            sandbox,
            transaction_id=transaction_id,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal


def test_corrupt_binding_retained(sandbox, monkeypatch):
    transaction_id = interrupted(sandbox, monkeypatch)

    binding = (
        sandbox / "control"
        / transaction_id
        / "restore-binding.json"
    )

    binding.write_bytes(b"damaged evidence")

    with pytest.raises((ValueError, RuntimeError)):
        recover_isolated_dynamic_rollback(
            sandbox,
            transaction_id=transaction_id,
        )

    assert binding.read_bytes() == b"damaged evidence"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolling_back"


def test_external_fixture_rejected(tmp_path):
    with pytest.raises(RestoreDynamicRecoveryError):
        recover_isolated_dynamic_rollback(
            tmp_path,
            transaction_id="0" * 32,
        )

"""Coordinated isolated restore regression tests."""

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from installer.restore_coordinated_integration import (
    run_coordinated_isolated_restore,
    release_coordinated_isolated_restore,
    RestoreCoordinatedIntegrationError,
)
from installer.restore_transaction_binding import (
    resolve_isolated_restore_exchanges,
)
from installer.restore_journal import (
    inspect_restore_journal,
)
from installer.restore_local_staging import (
    create_isolated_restore_staging,
)
from installer.restore_staging_transfer import (
    transfer_isolated_restore_staging,
)
from installer.restore_transaction_flow import (
    _run_isolated_transaction,
    RestoreTransactionFlowError,
)
from installer.restore_release_resume import (
    resume_isolated_restore_release,
)


@pytest.fixture
def sandbox():
    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:
        root = Path(directory).resolve()

        for name in (
            "program", "runtime", "control",
            "restored-program", "restored-runtime",
        ):
            (root / name).mkdir(mode=0o700)

        (root / "program" / "VERSION").write_text("old")
        (root / "runtime" / "settings").write_text("old")

        (root / "restored-program" / "VERSION").write_text("new")
        (root / "restored-runtime" / "settings").write_text("new")

        yield root


def test_coordinated_commit(sandbox):
    result = run_coordinated_isolated_restore(
        sandbox
    )

    assert result.transaction.state == "committed"
    assert result.transfer.content_verified
    assert not result.production_authorized
    assert not result.transaction.startup_unlocked

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "new"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "new"


def test_original_sources_retained(sandbox):
    run_coordinated_isolated_restore(sandbox)

    assert (
        sandbox / "restored-program" / "VERSION"
    ).read_text() == "new"

    assert (
        sandbox / "restored-runtime" / "settings"
    ).read_text() == "new"


def test_rollback_content_retained(sandbox):
    result = run_coordinated_isolated_restore(
        sandbox
    )

    assert (
        result.staging.program.rollback / "VERSION"
    ).read_text() == "old"

    assert (
        result.staging.runtime.rollback / "settings"
    ).read_text() == "old"


def test_persistent_dynamic_paths(sandbox):
    result = run_coordinated_isolated_restore(
        sandbox
    )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    exchanges = resolve_isolated_restore_exchanges(
        sandbox,
        journal.transaction_id,
        journal.binding_sha256,
    )

    assert exchanges[0][2] == (
        result.staging.program.incoming
    )

    assert exchanges[1][3] == (
        result.staging.runtime.rollback
    )


def test_coordinated_release(sandbox):
    result = run_coordinated_isolated_restore(
        sandbox
    )

    released = release_coordinated_isolated_restore(
        sandbox,
        transaction_id=result.transaction.transaction_id,
    )

    assert released.startup_unlocked
    assert released.manifest_verified
    assert not released.production_authorized

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_coordinated_rollback(sandbox):
    def interrupt(phase, current, total):
        if phase == "restore_applying":
            raise RuntimeError("Injected interruption")

    with pytest.raises(RuntimeError):
        run_coordinated_isolated_restore(
            sandbox, progress=interrupt
        )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert journal.state == "rolled_back"

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "old"

    released = release_coordinated_isolated_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert released.state == "rolled_back"
    assert released.startup_unlocked


def test_transfer_failure_leaves_targets_unchanged(sandbox):
    def interrupt(phase, current, total):
        if phase == "restore_staging_transfer":
            raise RuntimeError("Transfer interrupted")

    with pytest.raises(RuntimeError):
        run_coordinated_isolated_restore(
            sandbox, progress=interrupt
        )

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "old"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_changed_staging_rejected(sandbox):
    staging = create_isolated_restore_staging(
        sandbox
    )

    transfer = transfer_isolated_restore_staging(
        sandbox,
        staging,
        sandbox / "restored-program",
        sandbox / "restored-runtime",
    )

    (
        staging.program.incoming / "VERSION"
    ).write_text("changed")

    with pytest.raises(RestoreTransactionFlowError):
        _run_isolated_transaction(
            sandbox,
            staging=staging,
            expected_staging_sha256=transfer.manifest_sha256,
        )

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_repeated_transaction_rejected(sandbox):
    run_coordinated_isolated_restore(sandbox)

    with pytest.raises(
        RestoreCoordinatedIntegrationError
    ):
        run_coordinated_isolated_restore(sandbox)


def test_progress_phases(sandbox):
    events = []

    run_coordinated_isolated_restore(
        sandbox,
        progress=lambda *args: events.append(args),
    )

    phases = [event[0] for event in events]

    assert phases == [
        "restore_staging_transfer",
        "restore_staging_transfer",
        "restore_applying",
        "restore_applying",
    ]


def test_interrupted_release_resume(sandbox, monkeypatch):
    import installer.restore_startup_release as release

    result = run_coordinated_isolated_restore(
        sandbox
    )

    transaction_id = result.transaction.transaction_id

    def interrupt(*args, **kwargs):
        raise OSError("Injected release interruption")

    with monkeypatch.context() as patch:
        patch.setattr(
            release, "clear_release_guard", interrupt
        )

        with pytest.raises(RuntimeError):
            release_coordinated_isolated_restore(
                sandbox,
                transaction_id=transaction_id,
            )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None

    resumed = resume_isolated_restore_release(
        sandbox,
        transaction_id=transaction_id,
    )

    assert resumed.startup_unlocked
    assert resumed.state == "committed"


def test_external_fixture_rejected(tmp_path):
    with pytest.raises(
        RestoreCoordinatedIntegrationError
    ):
        run_coordinated_isolated_restore(tmp_path)

"""Archive restore integration regression tests."""

from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import shutil

import pytest

from installer.backup_archive import prepare_backup_archive
from installer.restore_archive_integration import (
    run_isolated_archive_restore,
)
from installer.restore_journal import (
    inspect_restore_journal,
)
from installer.restore_startup_release import (
    release_isolated_restore_startup,
)
from installer.maintenance_lock import runtime_instance_lock


@pytest.fixture
def fixture():
    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:
        sandbox = Path(directory).resolve()

        for name in (
            "program",
            "runtime",
            "control",
            "backup-program",
            "backup-runtime",
            "backup-control",
            "backup-output",
        ):
            (sandbox / name).mkdir(mode=0o700)

        (sandbox / "program" / "VERSION").write_text("old")
        (sandbox / "runtime" / "settings").write_text("old")

        (sandbox / "backup-program" / "VERSION").write_text("new")
        (sandbox / "backup-runtime" / "settings").write_text("new")

        archive = sandbox / "backup.tar.gz"

        with prepare_backup_archive(
            sandbox / "backup-program",
            sandbox / "backup-runtime",
            sandbox / "backup-control",
            sandbox / "backup-output",
        ) as prepared:

            # Locate the generated temporary archive.
            candidates = list(
                (sandbox / "backup-output").rglob("*.tar.gz")
            )

            assert len(candidates) == 1

            shutil.copyfile(candidates[0], archive)

        archive.chmod(0o600)

        digest = hashlib.sha256(
            archive.read_bytes()
        ).hexdigest()

        yield sandbox, archive, digest


def restore(fixture, **kwargs):
    sandbox, archive, digest = fixture

    return run_isolated_archive_restore(
        sandbox,
        archive,
        expected_sha256=digest,
        **kwargs,
    )


def test_archive_restore_commit(fixture):
    result = restore(fixture)

    assert result.transaction.state == "committed"
    assert result.preparation_completed
    assert result.shared_runtime_lock
    assert result.transfer.content_verified
    assert not result.production_authorized


def test_archive_restores_both_scopes(fixture):
    restore(fixture)

    sandbox = fixture[0]

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "new"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "new"


def test_archive_digest_preserved(fixture):
    result = restore(fixture)

    assert result.archive_sha256 == fixture[2]

    assert hashlib.sha256(
        fixture[1].read_bytes()
    ).hexdigest() == fixture[2]


def test_archive_cleanup_before_exchange(fixture):
    sandbox = fixture[0]
    observed = []

    def progress(phase, current, total):
        if phase == "restore_applying":
            assert not any(
                (sandbox / "archive-extraction").iterdir()
            )

            observed.append(phase)

    restore(fixture, progress=progress)

    assert observed


def test_runtime_lock_during_all_progress(fixture):
    sandbox = fixture[0]
    phases = []

    def progress(phase, current, total):
        phases.append(phase)

        with pytest.raises(RuntimeError):
            with runtime_instance_lock(
                sandbox / "runtime"
            ):
                pytest.fail("Runtime lock escaped")

    restore(fixture, progress=progress)

    assert "restore_staging_transfer" in phases
    assert "restore_applying" in phases


def test_invalid_archive_checksum(fixture):
    sandbox, archive, digest = fixture

    with pytest.raises((ValueError, RuntimeError)):
        run_isolated_archive_restore(
            sandbox,
            archive,
            expected_sha256="0" * 64,
        )

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_transfer_interruption(fixture):
    def progress(phase, current, total):
        if phase == "restore_staging_transfer":
            raise RuntimeError("Injected transfer failure")

    with pytest.raises((ValueError, RuntimeError)):
        restore(fixture, progress=progress)

    sandbox = fixture[0]

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_archive_restore_rollback(fixture):
    def progress(phase, current, total):
        if phase == "restore_applying":
            raise RuntimeError("Injected exchange failure")

    with pytest.raises(RuntimeError):
        restore(fixture, progress=progress)

    sandbox = fixture[0]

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


def test_archive_restore_release(fixture):
    result = restore(fixture)

    released = release_isolated_restore_startup(
        fixture[0],
        transaction_id=result.transaction.transaction_id,
    )

    assert released.startup_unlocked
    assert released.manifest_verified


def test_runtime_lock_released(fixture):
    restore(fixture)

    with runtime_instance_lock(
        fixture[0] / "runtime"
    ):
        pass


def test_preparation_exit_failure_blocks_exchange(
    fixture, monkeypatch
):
    from contextlib import contextmanager
    import installer.restore_archive_integration as module

    original = module.prepare_extracted_restore

    @contextmanager
    def fail_on_exit(*args, **kwargs):
        with original(*args, **kwargs) as extracted:
            yield extracted

        raise RuntimeError("Preparation exit failed")

    monkeypatch.setattr(
        module,
        "prepare_extracted_restore",
        fail_on_exit,
    )

    with pytest.raises(RuntimeError):
        restore(fixture)

    sandbox = fixture[0]

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None

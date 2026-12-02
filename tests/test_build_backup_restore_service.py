"""End-to-end persistent backup and isolated restore tests."""

from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from installer.backup_restore_service import (
    BackupRestoreService,
)

from installer.restore_journal import (
    inspect_restore_journal,
)

from installer.restore_dynamic_recovery import (
    release_isolated_dynamic_completion,
)


@pytest.fixture
def service(tmp_path):
    roots = []

    for name in (
        "program", "runtime", "control", "archives"
    ):
        root = tmp_path / name
        root.mkdir(mode=0o700)
        roots.append(root)

    (roots[0] / "VERSION").write_text("backup-version")
    (roots[1] / "settings").write_text("backup-settings")

    return BackupRestoreService(*roots)


@pytest.fixture
def sandbox():
    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as temporary:

        root = Path(temporary).resolve()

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

        yield root


@pytest.mark.parametrize(
    "reason",
    ["manual", "before_update", "before_restore"],
)
def test_shared_backup_service(service, reason):
    entry = service.create(reason=reason)

    assert entry.status == "verified"
    assert entry.reason == reason
    assert service.catalog() == (entry,)
    assert service.verify(entry.backup_id) == entry


def test_complete_backup_restore(service, sandbox):
    entry = service.create()

    archive = (
        entry.directory
        / "speedy-oscam-backup.tar.gz"
    )

    original = archive.read_bytes()

    result = service.restore_isolated(
        entry.backup_id,
        sandbox,
        confirmed=True,
    )

    assert not result.production_authorized
    assert result.archive_sha256 == entry.sha256

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "backup-version"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "backup-settings"

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert journal.state == "committed"

    release_isolated_dynamic_completion(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None

    assert archive.read_bytes() == original
    assert service.verify(entry.backup_id) == entry

    assert not list(
        sandbox.glob(".verified-restore-*")
    )


def test_restore_requires_confirmation(
    service, sandbox
):
    entry = service.create()

    with pytest.raises(ValueError):
        service.restore_isolated(
            entry.backup_id, sandbox
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_damaged_backup_refused(service, sandbox):
    entry = service.create()

    (
        entry.directory
        / "speedy-oscam-backup.tar.gz"
    ).write_bytes(b"damaged")

    with pytest.raises(
        (RuntimeError, ValueError, OSError)
    ):
        service.restore_isolated(
            entry.backup_id,
            sandbox,
            confirmed=True,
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


def test_production_path_refused(service):
    entry = service.create()

    with pytest.raises(ValueError):
        service.restore_isolated(
            entry.backup_id,
            service.program_root,
            confirmed=True,
        )


def test_unknown_backup_refused(service, sandbox):
    with pytest.raises(
        (RuntimeError, ValueError, OSError)
    ):
        service.restore_isolated(
            "unknown",
            sandbox,
            confirmed=True,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None

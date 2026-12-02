"""Real backup and isolated update rollback rehearsal."""

from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib

import pytest

from installer.backup_catalog import ARCHIVE_NAME
from installer.backup_restore_service import BackupRestoreService
from installer.release_archive import REQUIRED_FILES
from installer.release_manifest import (
    create_manifest,
    manifest_bytes,
)

from updater.release_identity import ReleaseIdentity
from updater.update_preflight import inspect_update_preflight
from updater.update_backup import (
    prepare_update_backup,
    verify_update_backup,
)
from updater.update_rollback import (
    UpdateRollbackError,
    rehearse_update_rollback,
    require_production_rollback,
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_files(root, files):
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )
        path.write_bytes(content)


@pytest.fixture
def real_backup_fixture(tmp_path):
    program = tmp_path / "speedy_oscam_build"
    runtime = tmp_path / "runtime"
    control = tmp_path / "backup-control"
    archives = tmp_path / "archives"
    available = tmp_path / "available"

    for root in (
        program,
        runtime,
        control,
        archives,
        available,
    ):
        root.mkdir(mode=0o700)

    program_files = {
        relative: relative.encode("ascii")
        for relative in REQUIRED_FILES
    }

    program_files["VERSION"] = b"1.0.0\n"
    program_files["app/rollback_fixture.py"] = (
        b"original = True\n"
    )

    runtime_files = {
        "settings.json": b'{"profile":"original"}\n',
        "patches/custom.patch": b"original patch\n",
        "profiles/default.json": b'{"enabled":true}\n',
        "binaries/oscam": b"\x00\x01\x02\xff",
        "logs/build.log": b"original build log\n",
    }

    write_files(program, program_files)
    write_files(runtime, runtime_files)

    available_files = dict(program_files)
    available_files["VERSION"] = b"1.1.0\n"
    available_files["app/rollback_fixture.py"] = (
        b"original = False\n"
    )

    write_files(available, available_files)

    installed_document = manifest_bytes(
        create_manifest(program)
    )

    available_document = manifest_bytes(
        create_manifest(available)
    )

    installed_identity = ReleaseIdentity(
        version="1.0.0",
        tag="v1.0.0",
        commit_sha="a" * 40,
        manifest_sha256=digest(installed_document),
    )

    available_identity = ReleaseIdentity(
        version="1.1.0",
        tag="v1.1.0",
        commit_sha="b" * 40,
        manifest_sha256=digest(available_document),
    )

    preflight = inspect_update_preflight(
        program,
        installed_identity,
        installed_document,
        available_identity,
        available_document,
    )

    assert preflight.static_preflight_verified is True
    assert preflight.update_candidate is True
    assert preflight.update_authorized is False

    service = BackupRestoreService(
        program,
        runtime,
        control,
        archives,
    )

    return (
        preflight,
        service,
        program_files,
        runtime_files,
    )


def create_backup(fixture):
    preflight, service = fixture[:2]

    evidence = prepare_update_backup(
        preflight,
        service,
        confirmed=True,
    )

    assert evidence.backup_created is True
    assert evidence.backup_verified is True
    assert evidence.backup.reason == "before_update"
    assert evidence.backup.status == "verified"
    assert evidence.backup.size > 0
    assert evidence.production_authorized is False

    archive = (
        evidence.backup.directory / ARCHIVE_NAME
    )

    assert archive.is_file()
    assert digest(archive.read_bytes()) == (
        evidence.backup.sha256
    )

    return evidence


def assert_files(root, expected):
    for relative, content in expected.items():
        path = root / relative

        assert path.is_file(), relative
        assert not path.is_symlink(), relative
        assert path.read_bytes() == content, relative


def assert_original_data(fixture):
    _, service, program_files, runtime_files = fixture

    assert_files(
        service.program_root,
        program_files,
    )

    assert_files(
        service.runtime_root,
        runtime_files,
    )


def prepare_sandbox(sandbox):
    for name in (
        "program",
        "runtime",
        "control",
    ):
        (sandbox / name).mkdir(mode=0o700)

    write_files(
        sandbox / "program",
        {
            "VERSION": b"1.1.0\n",
            "obsolete.py": b"failed update\n",
        },
    )

    write_files(
        sandbox / "runtime",
        {
            "settings.json": b'{"profile":"changed"}\n',
            "obsolete.txt": b"failed update data\n",
        },
    )


def test_real_backup_and_rollback(real_backup_fixture):
    fixture = real_backup_fixture
    _, service, program_files, runtime_files = fixture

    evidence = create_backup(fixture)

    assert verify_update_backup(
        evidence, service
    ) == evidence.backup

    assert_original_data(fixture)

    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:
        sandbox = Path(directory).resolve()

        prepare_sandbox(sandbox)

        result = rehearse_update_rollback(
            evidence,
            service,
            sandbox,
            confirmed=True,
        )

        assert result.archive_reverified is True
        assert result.isolated_restore_completed is True

        assert (
            result.restoration.transaction.state
            == "committed"
        )

        assert_files(
            sandbox / "program",
            program_files,
        )

        assert_files(
            sandbox / "runtime",
            runtime_files,
        )

        assert not (
            sandbox / "program/obsolete.py"
        ).exists()

        assert not (
            sandbox / "runtime/obsolete.txt"
        ).exists()

        assert result.rollback_verified is False
        assert result.production_restore_performed is False
        assert result.update_authorized is False
        assert result.update_performed is False
        assert result.production_authorized is False

        with pytest.raises(UpdateRollbackError):
            require_production_rollback(result)

    assert_original_data(fixture)

    assert verify_update_backup(
        evidence, service
    ) == evidence.backup


def test_real_corrupted_backup_rejected(
    real_backup_fixture,
):
    fixture = real_backup_fixture
    service = fixture[1]

    evidence = create_backup(fixture)

    archive = (
        evidence.backup.directory / ARCHIVE_NAME
    )

    with archive.open("ab") as stream:
        stream.write(b"corrupted archive")

    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:
        sandbox = Path(directory).resolve()

        prepare_sandbox(sandbox)

        before = {
            path.relative_to(sandbox).as_posix():
                path.read_bytes()
            for path in sandbox.rglob("*")
            if path.is_file()
        }

        with pytest.raises(UpdateRollbackError):
            rehearse_update_rollback(
                evidence,
                service,
                sandbox,
                confirmed=True,
            )

        after = {
            path.relative_to(sandbox).as_posix():
                path.read_bytes()
            for path in sandbox.rglob("*")
            if path.is_file()
        }

        assert after == before

    assert_original_data(fixture)


def test_existing_manual_backup_preserved(
    real_backup_fixture,
):
    fixture = real_backup_fixture
    service = fixture[1]

    manual = service.create(reason="manual")

    assert manual.status == "verified"
    assert manual.reason == "manual"

    evidence = create_backup(fixture)

    assert manual.backup_id != (
        evidence.backup.backup_id
    )

    assert service.verify(
        manual.backup_id
    ) == manual

    assert verify_update_backup(
        evidence, service
    ) == evidence.backup

    assert_original_data(fixture)


def test_strict_real_rollback(real_backup_fixture):
    fixture = real_backup_fixture
    _, service, program_files, runtime_files = fixture

    evidence = create_backup(fixture)

    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:

        sandbox = Path(directory).resolve()
        prepare_sandbox(sandbox)

        result = rehearse_update_rollback(
            evidence,
            service,
            sandbox,
            confirmed=True,
            require_exact_inventory=True,
        )

        assert result.isolated_restore_completed is True
        assert result.production_authorized is False
        assert result.rollback_verified is False

        assert_files(
            sandbox / "program",
            program_files,
        )

        assert_files(
            sandbox / "runtime",
            runtime_files,
        )

        with pytest.raises(UpdateRollbackError):
            require_production_rollback(result)

    assert_original_data(fixture)


@pytest.mark.parametrize(
    "damage",
    ["changed", "missing", "additional"],
)
def test_strict_rollback_inventory_damage(
    real_backup_fixture,
    monkeypatch,
    damage,
):
    from installer.backup_manifest import BackupManifestError

    fixture = real_backup_fixture
    service = fixture[1]
    evidence = create_backup(fixture)

    restore = BackupRestoreService.restore_isolated

    def damaged_restore(self, backup_id, sandbox, **kwargs):
        result = restore(
            self,
            backup_id,
            sandbox,
            **kwargs,
        )

        target = (
            sandbox / "program" / "app"
            / "rollback_fixture.py"
        )

        if damage == "changed":
            target.write_bytes(b"damaged")

        elif damage == "missing":
            target.unlink()

        else:
            (sandbox / "program" / "unexpected.py").write_bytes(
                b"unexpected"
            )

        return result

    monkeypatch.setattr(
        BackupRestoreService,
        "restore_isolated",
        damaged_restore,
    )

    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:

        sandbox = Path(directory).resolve()
        prepare_sandbox(sandbox)

        with pytest.raises(UpdateRollbackError) as error:
            rehearse_update_rollback(
                evidence,
                service,
                sandbox,
                confirmed=True,
                require_exact_inventory=True,
            )

        assert isinstance(
            error.value.__cause__,
            BackupManifestError,
        )

    assert_original_data(fixture)


def test_strict_rollback_corrupted_archive(
    real_backup_fixture,
):
    fixture = real_backup_fixture
    service = fixture[1]
    evidence = create_backup(fixture)

    archive = evidence.backup.directory / ARCHIVE_NAME

    with archive.open("ab") as stream:
        stream.write(b"controlled-corruption")

    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:

        sandbox = Path(directory).resolve()
        prepare_sandbox(sandbox)

        target = sandbox / "program" / "VERSION"
        before = target.read_bytes()

        with pytest.raises(UpdateRollbackError):
            rehearse_update_rollback(
                evidence,
                service,
                sandbox,
                confirmed=True,
                require_exact_inventory=True,
            )

        assert target.read_bytes() == before

    assert_original_data(fixture)

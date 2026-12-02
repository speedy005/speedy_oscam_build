from pathlib import Path
import hashlib
import json
import os
import tarfile

import pytest

from installer import backup_archive as module

from installer.backup_archive import (
    BackupArchiveError,
    prepare_backup_archive,
)

from installer.maintenance_lock import (
    runtime_instance_lock,
)

from installer.installation_transaction import (
    inspect_transaction,
)


@pytest.fixture
def roots(tmp_path):
    roots = tuple(
        tmp_path / name
        for name in (
            "speedy_oscam_build",
            "speedy-oscam-build",
            "backup-control",
            "archive-storage",
        )
    )

    for root in roots:
        root.mkdir(mode=0o700)

    return roots


def write_file(root, relative, content=b"fixture"):
    path = root / relative

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    path.write_bytes(content)

    return path


def test_empty_archive(roots):
    with prepare_backup_archive(*roots) as result:
        assert result.path.is_file()
        assert result.file_count == 0
        assert result.size > 0

        with tarfile.open(
            result.path, "r:gz"
        ) as archive:
            assert set(archive.getnames()) == {
                "backup-manifest.json",
                "backup-manifest.sha256",
                "program",
                "runtime",
            }


def test_archive_content(roots):
    program, runtime, _, _ = roots

    write_file(
        program,
        "VERSION",
        b"1.0.0",
    )

    write_file(
        runtime,
        "settings.json",
        b"settings",
    )

    with prepare_backup_archive(*roots) as result:
        assert result.file_count == 2
        assert result.total_bytes == 13

        with tarfile.open(
            result.path, "r:gz"
        ) as archive:
            assert archive.extractfile(
                "program/VERSION"
            ).read() == b"1.0.0"

            assert archive.extractfile(
                "runtime/settings.json"
            ).read() == b"settings"


def test_archive_sha256(roots):
    with prepare_backup_archive(*roots) as result:
        raw = result.path.read_bytes()

        assert result.size == len(raw)

        assert result.sha256 == (
            hashlib.sha256(raw).hexdigest()
        )


def test_embedded_manifest(roots):
    write_file(
        roots[0],
        "VERSION",
        b"1.0.0",
    )

    with prepare_backup_archive(*roots) as result:
        with tarfile.open(
            result.path, "r:gz"
        ) as archive:
            raw = archive.extractfile(
                "backup-manifest.json"
            ).read()

            checksum = archive.extractfile(
                "backup-manifest.sha256"
            ).read()

            assert hashlib.sha256(
                raw
            ).hexdigest() == result.manifest_sha256

            assert checksum == (
                result.manifest_sha256 + "\n"
            ).encode("ascii")

            assert json.loads(raw)["file_count"] == 1


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\x00\xff",
        b"x" * 131072,
        b"x" * 131073,
        b"x" * 524288,
    ],
)
def test_binary_content(roots, content):
    write_file(
        roots[1],
        "support/binaries/oscam",
        content,
    )

    with prepare_backup_archive(*roots) as result:
        with tarfile.open(
            result.path, "r:gz"
        ) as archive:
            assert archive.extractfile(
                "runtime/support/binaries/oscam"
            ).read() == content


def test_executable_permissions(roots):
    path = write_file(
        roots[0],
        "start.sh",
    )

    path.chmod(0o755)

    with prepare_backup_archive(*roots) as result:
        with tarfile.open(
            result.path, "r:gz"
        ) as archive:
            assert archive.getmember(
                "program/start.sh"
            ).mode == 0o755


def test_empty_directory(roots):
    (roots[1] / "empty").mkdir()

    with prepare_backup_archive(*roots) as result:
        with tarfile.open(
            result.path, "r:gz"
        ) as archive:
            assert archive.getmember(
                "runtime/empty"
            ).isdir()


def test_internal_symlink(roots):
    write_file(
        roots[1],
        "compiler",
    )

    (roots[1] / "alias").symlink_to(
        "compiler"
    )

    with prepare_backup_archive(*roots) as result:
        with tarfile.open(
            result.path, "r:gz"
        ) as archive:
            link = archive.getmember(
                "runtime/alias"
            )

            assert link.issym()
            assert link.linkname == "compiler"


def test_unicode_filename(roots):
    write_file(
        roots[1],
        "profiles/Übersicht.json",
    )

    with prepare_backup_archive(*roots) as result:
        with tarfile.open(
            result.path, "r:gz"
        ) as archive:
            assert (
                "runtime/profiles/Übersicht.json"
                in archive.getnames()
            )


def test_configuration_backups_included(roots):
    write_file(
        roots[1],
        "backups/config.tar.gz",
    )

    with prepare_backup_archive(*roots) as result:
        with tarfile.open(
            result.path, "r:gz"
        ) as archive:
            assert (
                "runtime/backups/config.tar.gz"
                in archive.getnames()
            )


def test_excluded_entries(roots):
    write_file(
        roots[0],
        ".venv/bin/python",
    )

    write_file(
        roots[1],
        "full-backup-archives/old.tar.gz",
    )

    with prepare_backup_archive(*roots) as result:
        with tarfile.open(
            result.path, "r:gz"
        ) as archive:
            names = archive.getnames()

            assert not any(
                ".venv" in name
                for name in names
            )

            assert not any(
                "full-backup-archives" in name
                for name in names
            )


def test_private_temporary_archive(roots):
    with prepare_backup_archive(*roots) as result:
        assert (
            result.path.stat().st_mode & 0o777
        ) == 0o600

        assert (
            result.path.parent.stat().st_mode & 0o777
        ) == 0o700


def test_temporary_archive_removed(roots):
    with prepare_backup_archive(*roots) as result:
        path = result.path

    assert not path.exists()
    assert not list(roots[3].iterdir())

    assert inspect_transaction(
        roots[2]
    ).state == "preparation_complete"


@pytest.mark.parametrize(
    "error",
    [RuntimeError, KeyboardInterrupt],
)
def test_exception_cleanup(roots, error):
    with pytest.raises(error):
        with prepare_backup_archive(*roots):
            raise error("fixture")

    assert not list(roots[3].iterdir())

    assert inspect_transaction(
        roots[2]
    ).state == "aborted"

    with runtime_instance_lock(roots[1]):
        pass


def test_running_application_blocks_archive(roots):
    with runtime_instance_lock(roots[1]):
        with pytest.raises(BackupArchiveError):
            with prepare_backup_archive(*roots):
                pytest.fail("Runtime bypassed.")

    assert not list(roots[3].iterdir())


def test_archive_blocks_application(roots):
    with prepare_backup_archive(*roots):
        with pytest.raises(Exception):
            with runtime_instance_lock(roots[1]):
                pytest.fail("Runtime admitted.")


def test_archive_modification_rejected(roots):
    with pytest.raises(BackupArchiveError):
        with prepare_backup_archive(*roots) as result:
            with result.path.open("ab") as stream:
                stream.write(b"unexpected")

    assert not list(roots[3].iterdir())

    assert inspect_transaction(
        roots[2]
    ).state == "aborted"


def test_archive_deletion_rejected(roots):
    with pytest.raises(BackupArchiveError):
        with prepare_backup_archive(*roots) as result:
            result.path.unlink()

    assert not list(roots[3].iterdir())


def test_source_change_during_archiving(roots):
    path = write_file(
        roots[0],
        "VERSION",
        b"1.0.0",
    )

    def progress(stage, completed, total):
        if (
            stage == "backup_archiving"
            and completed == 0
        ):
            path.write_bytes(b"2.0.0")

    with pytest.raises(BackupArchiveError):
        with prepare_backup_archive(
            *roots,
            progress=progress,
        ):
            pytest.fail("Changed source admitted.")

    assert not list(roots[3].iterdir())


def test_source_change_after_archiving(roots):
    path = write_file(
        roots[0],
        "VERSION",
    )

    with pytest.raises(BackupArchiveError):
        with prepare_backup_archive(*roots):
            path.write_bytes(b"changed")

    assert not list(roots[3].iterdir())

    assert inspect_transaction(
        roots[2]
    ).state == "aborted"


def test_special_permission_bits_rejected(roots):
    path = write_file(
        roots[0],
        "unexpected",
    )

    path.chmod(0o4755)

    with pytest.raises(BackupArchiveError):
        with prepare_backup_archive(*roots):
            pytest.fail("Special mode admitted.")


@pytest.mark.parametrize(
    "level",
    [0, 1, 6, 9],
)
def test_compression_levels(roots, level):
    with prepare_backup_archive(
        *roots,
        compression_level=level,
    ) as result:
        with tarfile.open(
            result.path, "r:gz"
        ) as archive:
            assert archive.getnames()


@pytest.mark.parametrize(
    "level",
    [-1, 10, True, None, "6", 1.5],
)
def test_invalid_compression_levels(roots, level):
    with pytest.raises(BackupArchiveError):
        with prepare_backup_archive(
            *roots,
            compression_level=level,
        ):
            pytest.fail("Invalid level admitted.")


@pytest.mark.parametrize(
    "index",
    [0, 1, 2],
)
def test_overlapping_destination(roots, index):
    with pytest.raises(BackupArchiveError):
        with prepare_backup_archive(
            *roots[:3],
            roots[index],
        ):
            pytest.fail("Overlap admitted.")


@pytest.mark.parametrize(
    "index",
    [0, 1, 2],
)
def test_nested_destination(roots, index):
    nested = roots[index] / "archives"
    nested.mkdir(mode=0o700)

    with pytest.raises(BackupArchiveError):
        with prepare_backup_archive(
            *roots[:3],
            nested,
        ):
            pytest.fail("Nested destination admitted.")


def test_missing_destination(roots, tmp_path):
    missing = tmp_path / "missing"

    with pytest.raises(BackupArchiveError):
        with prepare_backup_archive(
            *roots[:3],
            missing,
        ):
            pytest.fail("Missing destination admitted.")

    assert not missing.exists()


def test_symlink_destination(roots, tmp_path):
    alias = tmp_path / "alias"

    alias.symlink_to(
        roots[3],
        target_is_directory=True,
    )

    with pytest.raises(BackupArchiveError):
        with prepare_backup_archive(
            *roots[:3],
            alias,
        ):
            pytest.fail("Symlink destination admitted.")


def test_unsafe_destination_permissions(roots):
    roots[3].chmod(0o755)

    with pytest.raises(BackupArchiveError):
        with prepare_backup_archive(*roots):
            pytest.fail("Unsafe destination admitted.")


def test_deterministic_archive(roots):
    write_file(
        roots[0],
        "VERSION",
        b"1.0.0",
    )

    with prepare_backup_archive(*roots) as result:
        first = result.sha256

    with prepare_backup_archive(*roots) as result:
        assert result.sha256 == first


def test_progress_reporting(roots):
    write_file(roots[0], "VERSION")
    events = []

    with prepare_backup_archive(
        *roots,
        progress=lambda *event: events.append(event),
    ):
        pass

    assert (
        "backup_archiving", 0, 1
    ) in events

    assert (
        "backup_archiving", 1, 1
    ) in events


def test_invalid_progress_callback(roots):
    with pytest.raises(BackupArchiveError):
        with prepare_backup_archive(
            *roots,
            progress=True,
        ):
            pytest.fail("Invalid callback admitted.")


def test_existing_archive_preserved(roots):
    existing = write_file(
        roots[3],
        "existing.tar.gz",
        b"preserve",
    )

    with prepare_backup_archive(*roots):
        pass

    assert existing.read_bytes() == b"preserve"

    assert list(roots[3].iterdir()) == [
        existing
    ]


def test_authorizations_disabled(roots):
    with prepare_backup_archive(*roots) as result:
        assert result.temporary_only is True
        assert result.source_hashes_verified is True
        assert result.runtime_lock_acquired is True
        assert result.independent_archive_verified is False
        assert result.authenticity_verified is False
        assert result.publication_authorized is False
        assert result.restore_authorized is False
        assert result.network_authorized is False


def test_no_execution_or_network(roots, monkeypatch):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    with prepare_backup_archive(*roots):
        pass

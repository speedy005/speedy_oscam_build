import os
import socket
import subprocess

from pathlib import Path

import pytest

from app.services.toolchain_manager.backup_storage import (
    ToolchainBackupError,
    create_toolchain_backup,
)

from app.services.toolchain_manager.download_catalog import (
    ToolchainDownload,
)

from app.services.toolchain_manager.installation_metadata import (
    create_metadata,
    read_metadata,
    write_metadata,
)


ENTRY = ToolchainDownload(
    toolchain_id="test_toolchain",
    version="1.0",
    provider="speedy005",
    url="https://github.com/test/archive.tar.xz",
    filename="archive.tar.xz",
    sha256="a" * 64,
    size_bytes=123,
)


@pytest.fixture(autouse=True)
def block_external_operations(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("External operation forbidden.")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / "toolchains"
    source = root / ENTRY.toolchain_id
    source.mkdir(parents=True)

    (source / "bin").mkdir()
    (source / "lib").mkdir()

    compiler = source / "bin" / "gcc"
    compiler.write_bytes(b"synthetic compiler")
    compiler.chmod(0o755)

    (source / "lib" / "libssl.a").write_bytes(
        b"synthetic library"
    )

    write_metadata(source, create_metadata(ENTRY))

    return root, source, tmp_path / "backups"


def backup(installation):
    root, source, destination = installation

    return create_toolchain_backup(
        root, destination, ENTRY.toolchain_id
    )


def test_complete_backup(installation):
    root, source, destination = installation

    result = backup(installation)
    saved = Path(result.directory)

    assert len(result.backup_id) == 32
    assert result.toolchain_id == ENTRY.toolchain_id
    assert result.version == ENTRY.version

    assert (saved / "bin" / "gcc").read_bytes() == (
        source / "bin" / "gcc"
    ).read_bytes()

    assert (saved / "lib" / "libssl.a").read_bytes() == (
        source / "lib" / "libssl.a"
    ).read_bytes()

    assert read_metadata(saved) == read_metadata(source)


def test_permissions_preserved(installation):
    result = backup(installation)

    compiler = Path(result.directory) / "bin" / "gcc"

    assert compiler.stat().st_mode & 0o777 == 0o755


def test_internal_symlink(installation):
    root, source, destination = installation

    (source / "bin" / "cc").symlink_to("gcc")

    result = backup(installation)

    link = Path(result.directory) / "bin" / "cc"

    assert link.is_symlink()
    assert os.readlink(link) == "gcc"


def test_relative_parent_symlink(installation):
    root, source, destination = installation

    (source / "bin" / "ssl").symlink_to(
        "../lib/libssl.a"
    )

    result = backup(installation)

    link = Path(result.directory) / "bin" / "ssl"

    assert link.is_symlink()
    assert link.read_bytes() == b"synthetic library"


def test_external_symlink_rejected(installation):
    root, source, destination = installation

    (source / "external").symlink_to("../../outside")

    with pytest.raises(ToolchainBackupError):
        backup(installation)


def test_absolute_symlink_rejected(installation):
    root, source, destination = installation

    (source / "absolute").symlink_to("/etc/passwd")

    with pytest.raises(ToolchainBackupError):
        backup(installation)


def test_fifo_rejected(installation):
    root, source, destination = installation

    os.mkfifo(source / "fifo")

    with pytest.raises(ToolchainBackupError):
        backup(installation)


def test_privileged_mode_rejected(installation):
    root, source, destination = installation

    (source / "bin" / "gcc").chmod(0o4755)

    with pytest.raises(ToolchainBackupError):
        backup(installation)


def test_missing_source(tmp_path):
    with pytest.raises(ToolchainBackupError):
        create_toolchain_backup(
            tmp_path / "toolchains",
            tmp_path / "backups",
            "missing",
        )


def test_unknown_version(installation):
    from app.services.toolchain_manager.installation_metadata import (
        METADATA_FILENAME,
    )

    root, source, destination = installation

    (source / METADATA_FILENAME).unlink()

    result = backup(installation)

    assert result.version is None


def test_independent_backups(installation):
    first = backup(installation)
    second = backup(installation)

    assert first.backup_id != second.backup_id
    assert Path(first.directory).is_dir()
    assert Path(second.directory).is_dir()


def test_backup_independent_from_source(installation):
    root, source, destination = installation

    result = backup(installation)

    (source / "bin" / "gcc").write_bytes(b"changed")

    saved = Path(result.directory) / "bin" / "gcc"

    assert saved.read_bytes() == b"synthetic compiler"


def test_overlapping_destination(installation):
    root, source, destination = installation

    with pytest.raises(ToolchainBackupError):
        create_toolchain_backup(
            root,
            source / "backups",
            ENTRY.toolchain_id,
        )


def test_parent_destination_rejected(installation):
    root, source, destination = installation

    with pytest.raises(ToolchainBackupError):
        create_toolchain_backup(
            root, root, ENTRY.toolchain_id
        )


def test_symlink_source(tmp_path):
    root = tmp_path / "toolchains"
    root.mkdir()

    outside = tmp_path / "outside"
    outside.mkdir()

    (root / "test").symlink_to(
        outside, target_is_directory=True
    )

    with pytest.raises(ToolchainBackupError):
        create_toolchain_backup(
            root, tmp_path / "backups", "test"
        )


def test_symlink_backup_root(installation):
    root, source, destination = installation

    outside = destination.parent / "outside"
    outside.mkdir()

    destination.symlink_to(
        outside, target_is_directory=True
    )

    with pytest.raises(ToolchainBackupError):
        backup(installation)

    assert list(outside.iterdir()) == []


def test_failed_copy_cleanup(installation, monkeypatch):
    from app.services.toolchain_manager import backup_storage

    root, source, destination = installation

    def fail_copy(src, dst, **kwargs):
        Path(dst).mkdir()
        raise OSError("Simulated copy failure.")

    monkeypatch.setattr(
        backup_storage.shutil, "copytree", fail_copy
    )

    with pytest.raises(OSError, match="copy failure"):
        backup(installation)

    assert list(destination.iterdir()) == []
    assert (source / "bin" / "gcc").exists()


@pytest.mark.parametrize("toolchain_id", [
    None,
    True,
    "",
    "..",
    "../outside",
    "/tmp/test",
    "a/b",
    "a..b",
    "a" * 129,
])
def test_invalid_id(tmp_path, toolchain_id):
    with pytest.raises(ToolchainBackupError):
        create_toolchain_backup(
            tmp_path / "toolchains",
            tmp_path / "backups",
            toolchain_id,
        )



def test_persistent_backup_record(installation):
    from app.services.toolchain_manager.backup_storage import (
        read_backup_record,
    )

    result = backup(installation)

    assert read_backup_record(
        installation[2], result.backup_id
    ) == result


def test_list_backups(installation):
    from app.services.toolchain_manager.backup_storage import (
        list_toolchain_backups,
    )

    first = backup(installation)
    second = backup(installation)

    result = list_toolchain_backups(installation[2])

    assert len(result["backups"]) == 2
    assert result["invalid"] == ()

    assert {
        item.backup_id for item in result["backups"]
    } == {first.backup_id, second.backup_id}


def test_filter_backups(installation):
    from app.services.toolchain_manager.backup_storage import (
        list_toolchain_backups,
    )

    result = backup(installation)

    assert list_toolchain_backups(
        installation[2],
        toolchain_id=ENTRY.toolchain_id,
    )["backups"] == (result,)

    assert list_toolchain_backups(
        installation[2],
        toolchain_id="other",
    )["backups"] == ()


def test_missing_backup_root(tmp_path):
    from app.services.toolchain_manager.backup_storage import (
        list_toolchain_backups,
    )

    root = tmp_path / "missing"

    assert list_toolchain_backups(root) == {
        "backups": (),
        "invalid": (),
    }

    assert not root.exists()


def test_invalid_backup_record(installation):
    from app.services.toolchain_manager.backup_storage import (
        BACKUP_RECORD,
        list_toolchain_backups,
    )

    result = backup(installation)

    (Path(result.directory) / BACKUP_RECORD).write_text(
        "invalid"
    )

    listing = list_toolchain_backups(installation[2])

    assert listing["backups"] == ()
    assert listing["invalid"] == (result.backup_id,)


def test_unknown_version_persistent(installation):
    from app.services.toolchain_manager.installation_metadata import (
        METADATA_FILENAME,
    )

    from app.services.toolchain_manager.backup_storage import (
        read_backup_record,
    )

    root, source, destination = installation

    (source / METADATA_FILENAME).unlink()

    result = backup(installation)

    restored_record = read_backup_record(
        destination, result.backup_id
    )

    assert restored_record.toolchain_id == ENTRY.toolchain_id
    assert restored_record.version is None


@pytest.mark.parametrize("backup_id", [
    None,
    True,
    "",
    "../outside",
    "/tmp/test",
    "a" * 31,
    "a" * 33,
    "g" * 32,
])
def test_invalid_backup_id(tmp_path, backup_id):
    from app.services.toolchain_manager.backup_storage import (
        read_backup_record,
    )

    with pytest.raises(ToolchainBackupError):
        read_backup_record(tmp_path, backup_id)


def test_backup_record_collision(installation):
    from app.services.toolchain_manager.backup_storage import (
        BACKUP_RECORD,
    )

    root, source, destination = installation

    (source / BACKUP_RECORD).write_text("untrusted")

    with pytest.raises(FileExistsError):
        backup(installation)

    assert list(destination.iterdir()) == []


def test_backup_record_symlink(installation):
    from app.services.toolchain_manager.backup_storage import (
        BACKUP_RECORD,
        list_toolchain_backups,
    )

    result = backup(installation)

    record = Path(result.directory) / BACKUP_RECORD

    record.unlink()
    record.symlink_to("/etc/passwd")

    listing = list_toolchain_backups(installation[2])

    assert listing["backups"] == ()
    assert listing["invalid"] == (result.backup_id,)


def test_backup_version_mismatch(installation):
    import json

    from app.services.toolchain_manager.backup_storage import (
        BACKUP_RECORD,
        read_backup_record,
    )

    result = backup(installation)

    record = Path(result.directory) / BACKUP_RECORD

    data = json.loads(record.read_text())
    data["version"] = "999.0"

    record.write_text(json.dumps(data))

    with pytest.raises(ToolchainBackupError):
        read_backup_record(
            installation[2], result.backup_id
        )



def test_integrity_manifest_created(installation):
    from app.services.toolchain_manager.backup_manifest import (
        read_integrity_manifest,
        verify_backup_integrity,
    )

    result = backup(installation)

    manifest = read_integrity_manifest(
        result.directory, result.backup_id
    )

    assert manifest["schema_version"] == 1
    assert manifest["backup_id"] == result.backup_id
    assert len(manifest["tree_sha256"]) == 64

    report = verify_backup_integrity(
        installation[2], result.backup_id
    )

    assert report["valid"] is True
    assert report["version"] == ENTRY.version


@pytest.mark.parametrize("change", [
    "content",
    "same_size",
    "permissions",
    "missing",
    "added",
    "symlink",
])
def test_backup_integrity_failure(installation, change):
    from app.services.toolchain_manager.backup_manifest import (
        verify_backup_integrity,
    )
    from app.services.toolchain_manager.backup_integrity import (
        BackupIntegrityError,
    )

    result = backup(installation)
    saved = Path(result.directory)
    compiler = saved / "bin" / "gcc"

    if change == "content":
        compiler.write_bytes(b"changed")

    elif change == "same_size":
        compiler.write_bytes(
            b"x" * compiler.stat().st_size
        )

    elif change == "permissions":
        compiler.chmod(0o644)

    elif change == "missing":
        compiler.unlink()

    elif change == "added":
        (saved / "extra").write_text("new")

    elif change == "symlink":
        compiler.unlink()
        compiler.symlink_to("../lib/libssl.a")

    with pytest.raises(BackupIntegrityError):
        verify_backup_integrity(
            installation[2], result.backup_id
        )


def test_missing_integrity_manifest(installation):
    from app.services.toolchain_manager.backup_manifest import (
        verify_backup_integrity,
        MANIFEST_FILENAME,
    )

    result = backup(installation)

    (Path(result.directory) / MANIFEST_FILENAME).unlink()

    with pytest.raises(FileNotFoundError):
        verify_backup_integrity(
            installation[2], result.backup_id
        )


@pytest.mark.parametrize("payload", [
    b"",
    b"invalid",
    b"[]",
    b'{"schema_version":1,"schema_version":2}',
    b"x" * 16385,
])
def test_invalid_integrity_manifest(installation, payload):
    from app.services.toolchain_manager.backup_manifest import (
        verify_backup_integrity,
        MANIFEST_FILENAME,
        BackupIntegrityError,
    )

    result = backup(installation)

    (Path(result.directory) / MANIFEST_FILENAME).write_bytes(
        payload
    )

    with pytest.raises(BackupIntegrityError):
        verify_backup_integrity(
            installation[2], result.backup_id
        )


def test_integrity_manifest_symlink(installation):
    from app.services.toolchain_manager.backup_manifest import (
        verify_backup_integrity,
        MANIFEST_FILENAME,
    )

    result = backup(installation)

    path = Path(result.directory) / MANIFEST_FILENAME
    path.unlink()
    path.symlink_to("/etc/passwd")

    with pytest.raises(
        ToolchainBackupError,
        match="Absolute symbolic link rejected",
    ):
        verify_backup_integrity(
            installation[2], result.backup_id
        )


def test_integrity_manifest_collision(installation):
    from app.services.toolchain_manager.backup_manifest import (
        MANIFEST_FILENAME,
    )

    root, source, destination = installation

    (source / MANIFEST_FILENAME).write_text("untrusted")

    with pytest.raises(FileExistsError):
        backup(installation)

    assert list(destination.iterdir()) == []


def test_corrupt_copy_not_published(installation, monkeypatch):
    from app.services.toolchain_manager import backup_storage
    from app.services.toolchain_manager.backup_integrity import (
        BackupIntegrityError,
    )

    original_copy = backup_storage.shutil.copytree

    def corrupt_copy(src, dst, *args, **kwargs):
        result = original_copy(src, dst, *args, **kwargs)

        if Path(src).resolve() == installation[1].resolve():
            (Path(dst) / "bin" / "gcc").write_bytes(
                b"corrupt copy"
            )

        return result

    monkeypatch.setattr(
        backup_storage.shutil, "copytree", corrupt_copy
    )

    with pytest.raises(BackupIntegrityError):
        backup(installation)

    assert list(installation[2].iterdir()) == []


def test_source_change_during_backup(installation, monkeypatch):
    from app.services.toolchain_manager import backup_storage
    from app.services.toolchain_manager.backup_integrity import (
        BackupIntegrityError,
    )

    original_copy = backup_storage.shutil.copytree

    def changing_copy(src, dst, *args, **kwargs):
        result = original_copy(src, dst, *args, **kwargs)

        if Path(src).resolve() == installation[1].resolve():
            (Path(src) / "bin" / "gcc").write_bytes(
                b"changed during backup"
            )

        return result

    monkeypatch.setattr(
        backup_storage.shutil, "copytree", changing_copy
    )

    with pytest.raises(BackupIntegrityError):
        backup(installation)

    assert list(installation[2].iterdir()) == []


def test_manifest_write_failure(installation, monkeypatch):
    from app.services.toolchain_manager import backup_storage

    def fail_manifest(*args, **kwargs):
        raise OSError("Simulated manifest write failure.")

    monkeypatch.setattr(
        backup_storage,
        "write_integrity_manifest",
        fail_manifest,
    )

    with pytest.raises(OSError, match="manifest write failure"):
        backup(installation)

    assert list(installation[2].iterdir()) == []

import os
import socket
import subprocess

from pathlib import Path

import pytest

from app.services.toolchain_manager import backup_restore

from app.services.toolchain_manager.backup_restore import (
    ToolchainRestoreError,
    restore_toolchain_backup,
)

from app.services.toolchain_manager.backup_storage import (
    create_toolchain_backup,
)

from app.services.toolchain_manager.backup_integrity import (
    BackupIntegrityError,
    RESERVED_FILES,
)

from app.services.toolchain_manager.backup_manifest import (
    verify_backup_integrity,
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
def prepared(tmp_path):
    from dataclasses import replace

    root = tmp_path / "toolchains"
    target = root / ENTRY.toolchain_id
    target.mkdir(parents=True)

    (target / "bin").mkdir()

    compiler = target / "bin" / "gcc"
    compiler.write_bytes(b"old compiler")
    compiler.chmod(0o755)

    (target / "bin" / "cc").symlink_to("gcc")

    (target / "library.a").write_bytes(b"old library")

    write_metadata(target, create_metadata(ENTRY))

    backup_root = tmp_path / "backups"

    record = create_toolchain_backup(
        root, backup_root, ENTRY.toolchain_id
    )

    from app.services.toolchain_manager.installation_metadata import (
        METADATA_FILENAME,
    )

    (target / METADATA_FILENAME).unlink()

    write_metadata(
        target,
        create_metadata(replace(ENTRY, version="2.0")),
    )

    compiler.write_bytes(b"new compiler")
    (target / "library.a").write_bytes(b"new library")

    return root, target, backup_root, record


def restore(prepared, **kwargs):
    root, target, backup_root, record = prepared

    return restore_toolchain_backup(
        root,
        backup_root,
        record.backup_id,
        **kwargs,
    )


def test_restore_existing(prepared):
    result = restore(prepared, confirmed=True)

    root, target, backup_root, record = prepared

    assert result.restored
    assert result.replaced_existing
    assert result.version == "1.0"

    assert (target / "bin" / "gcc").read_bytes() == (
        b"old compiler"
    )

    assert (target / "library.a").read_bytes() == (
        b"old library"
    )

    assert read_metadata(target).version == "1.0"


def test_restore_missing_installation(prepared):
    import shutil

    root, target, backup_root, record = prepared

    shutil.rmtree(target)

    result = restore(prepared, confirmed=True)

    assert result.restored
    assert not result.replaced_existing
    assert target.is_dir()


def test_permissions_preserved(prepared):
    restore(prepared, confirmed=True)

    compiler = prepared[1] / "bin" / "gcc"

    assert compiler.stat().st_mode & 0o777 == 0o755


def test_symlink_preserved(prepared):
    restore(prepared, confirmed=True)

    link = prepared[1] / "bin" / "cc"

    assert link.is_symlink()
    assert os.readlink(link) == "gcc"


def test_backup_records_not_restored(prepared):
    restore(prepared, confirmed=True)

    for name in RESERVED_FILES:
        assert not (prepared[1] / name).exists()


def test_backup_remains_available(prepared):
    restore(prepared, confirmed=True)

    root, target, backup_root, record = prepared

    assert verify_backup_integrity(
        backup_root, record.backup_id
    )["valid"]


@pytest.mark.parametrize("confirmed", [
    False,
    None,
    1,
    "yes",
])
def test_confirmation_required(prepared, confirmed):
    with pytest.raises(ToolchainRestoreError):
        restore(prepared, confirmed=confirmed)

    assert read_metadata(prepared[1]).version == "2.0"


def test_corrupt_backup_rejected(prepared):
    saved = Path(prepared[3].directory)

    (saved / "bin" / "gcc").write_bytes(b"corrupt")

    with pytest.raises(BackupIntegrityError):
        restore(prepared, confirmed=True)

    assert read_metadata(prepared[1]).version == "2.0"


def test_unsafe_target_rejected(prepared):
    import shutil

    root, target, backup_root, record = prepared

    shutil.rmtree(target)

    outside = root.parent / "outside"
    outside.mkdir()

    target.symlink_to(
        outside, target_is_directory=True
    )

    with pytest.raises(ToolchainRestoreError):
        restore(prepared, confirmed=True)

    assert list(outside.iterdir()) == []


def test_file_target_rejected(prepared):
    import shutil

    target = prepared[1]

    shutil.rmtree(target)
    target.write_text("unchanged")

    with pytest.raises(ToolchainRestoreError):
        restore(prepared, confirmed=True)

    assert target.read_text() == "unchanged"


def test_corrupt_restoration_copy(prepared, monkeypatch):
    original = backup_restore.shutil.copytree

    source = Path(prepared[3].directory)

    def corrupt_copy(src, dst, *args, **kwargs):
        result = original(src, dst, *args, **kwargs)

        if Path(src).resolve() == source.resolve():
            (Path(dst) / "bin" / "gcc").write_bytes(
                b"corrupt copy"
            )

        return result

    monkeypatch.setattr(
        backup_restore.shutil,
        "copytree",
        corrupt_copy,
    )

    with pytest.raises(
        ToolchainRestoreError,
        match="integrity check",
    ):
        restore(prepared, confirmed=True)

    assert read_metadata(prepared[1]).version == "2.0"

    assert not list(
        prepared[0].glob(".toolchain-restore-*")
    )


def test_failed_publication_rolls_back(
    prepared, monkeypatch
):
    original = backup_restore.os.replace

    def fail_publication(src, dst, *args, **kwargs):
        if Path(src).name == "restored":
            raise OSError("Simulated publication failure.")

        return original(src, dst, *args, **kwargs)

    monkeypatch.setattr(
        backup_restore.os,
        "replace",
        fail_publication,
    )

    with pytest.raises(
        OSError, match="publication failure"
    ):
        restore(prepared, confirmed=True)

    target = prepared[1]

    assert read_metadata(target).version == "2.0"

    assert (target / "bin" / "gcc").read_bytes() == (
        b"new compiler"
    )

    assert not list(
        prepared[0].glob(".toolchain-restore-*")
    )


def test_failed_rollback_preserves_previous(
    prepared, monkeypatch
):
    original = backup_restore.os.replace

    def fail_replacement(src, dst, *args, **kwargs):
        if Path(src).name in {
            "restored", "previous-installation"
        }:
            raise OSError("Simulated replacement failure.")

        return original(src, dst, *args, **kwargs)

    monkeypatch.setattr(
        backup_restore.os,
        "replace",
        fail_replacement,
    )

    with pytest.raises(
        ToolchainRestoreError,
        match="Rollback failed",
    ):
        restore(prepared, confirmed=True)

    preserved = list(
        prepared[0].glob(
            ".toolchain-restore-*/previous-installation"
        )
    )

    assert len(preserved) == 1
    assert read_metadata(preserved[0]).version == "2.0"

    assert (
        preserved[0] / "bin" / "gcc"
    ).read_bytes() == b"new compiler"


def test_copy_failure_preserves_installation(
    prepared, monkeypatch
):
    def fail_copy(src, dst, *args, **kwargs):
        Path(dst).mkdir()

        raise OSError("Simulated copy failure.")

    monkeypatch.setattr(
        backup_restore.shutil,
        "copytree",
        fail_copy,
    )

    with pytest.raises(OSError, match="copy failure"):
        restore(prepared, confirmed=True)

    assert read_metadata(prepared[1]).version == "2.0"

    assert not list(
        prepared[0].glob(".toolchain-restore-*")
    )


def test_native_protected(tmp_path):
    root = tmp_path / "toolchains"
    target = root / "native"
    target.mkdir(parents=True)

    (target / "compiler").write_text("native")

    backup_root = tmp_path / "backups"

    record = create_toolchain_backup(
        root, backup_root, "native"
    )

    with pytest.raises(
        ToolchainRestoreError,
        match="Native toolchain is protected",
    ):
        restore_toolchain_backup(
            root,
            backup_root,
            record.backup_id,
            confirmed=True,
        )


def test_successful_cleanup(prepared):
    restore(prepared, confirmed=True)

    assert not list(
        prepared[0].glob(".toolchain-restore-*")
    )



def test_automatic_previous_backup(prepared):
    from app.services.toolchain_manager.backup_storage import (
        read_backup_record,
    )

    result = restore(prepared, confirmed=True)

    assert result.previous_backup_id is not None

    previous = read_backup_record(
        prepared[2],
        result.previous_backup_id,
    )

    assert previous.version == "2.0"

    assert (
        Path(previous.directory) / "bin" / "gcc"
    ).read_bytes() == b"new compiler"

    assert verify_backup_integrity(
        prepared[2],
        previous.backup_id,
    )["valid"]


def test_restore_can_be_reversed(prepared):
    first = restore(prepared, confirmed=True)

    root, target, backup_root, record = prepared

    assert read_metadata(target).version == "1.0"

    second = restore_toolchain_backup(
        root,
        backup_root,
        first.previous_backup_id,
        confirmed=True,
    )

    assert second.restored
    assert second.previous_backup_id is not None
    assert read_metadata(target).version == "2.0"

    assert (
        target / "bin" / "gcc"
    ).read_bytes() == b"new compiler"


def test_missing_target_no_previous_backup(prepared):
    import shutil

    shutil.rmtree(prepared[1])

    result = restore(prepared, confirmed=True)

    assert result.previous_backup_id is None


def test_automatic_backup_failure(
    prepared, monkeypatch
):
    def fail_backup(*args, **kwargs):
        raise OSError("Automatic backup failed.")

    monkeypatch.setattr(
        backup_restore,
        "create_toolchain_backup",
        fail_backup,
    )

    with pytest.raises(
        OSError,
        match="Automatic backup failed",
    ):
        restore(prepared, confirmed=True)

    assert read_metadata(prepared[1]).version == "2.0"

    assert (
        prepared[1] / "bin" / "gcc"
    ).read_bytes() == b"new compiler"

    assert not list(
        prepared[0].glob(".toolchain-restore-*")
    )


def test_automatic_backup_corruption(
    prepared, monkeypatch
):
    original = backup_restore.create_toolchain_backup

    def corrupt_backup(*args, **kwargs):
        result = original(*args, **kwargs)

        (
            Path(result.directory) / "bin" / "gcc"
        ).write_bytes(b"corrupt")

        return result

    monkeypatch.setattr(
        backup_restore,
        "create_toolchain_backup",
        corrupt_backup,
    )

    with pytest.raises(BackupIntegrityError):
        restore(prepared, confirmed=True)

    assert read_metadata(prepared[1]).version == "2.0"


def test_installation_changed_after_backup(
    prepared, monkeypatch
):
    original = backup_restore.create_toolchain_backup

    def changing_backup(*args, **kwargs):
        result = original(*args, **kwargs)

        (
            prepared[1] / "bin" / "gcc"
        ).write_bytes(b"external change")

        return result

    monkeypatch.setattr(
        backup_restore,
        "create_toolchain_backup",
        changing_backup,
    )

    with pytest.raises(
        ToolchainRestoreError,
        match="changed after backup",
    ):
        restore(prepared, confirmed=True)

    assert read_metadata(prepared[1]).version == "2.0"

    assert (
        prepared[1] / "bin" / "gcc"
    ).read_bytes() == b"external change"


def test_previous_backup_survives_failed_restore(
    prepared, monkeypatch
):
    from app.services.toolchain_manager.backup_storage import (
        list_toolchain_backups,
    )

    original = backup_restore.os.replace

    def fail_publication(src, dst, *args, **kwargs):
        if Path(src).name == "restored":
            raise OSError("Publication failed.")

        return original(src, dst, *args, **kwargs)

    monkeypatch.setattr(
        backup_restore.os,
        "replace",
        fail_publication,
    )

    with pytest.raises(
        OSError, match="Publication failed"
    ):
        restore(prepared, confirmed=True)

    listing = list_toolchain_backups(prepared[2])

    assert len(listing["backups"]) == 2

    assert {
        item.version for item in listing["backups"]
    } == {"1.0", "2.0"}

    assert read_metadata(prepared[1]).version == "2.0"


def test_confirmation_creates_no_backup(prepared):
    from app.services.toolchain_manager.backup_storage import (
        list_toolchain_backups,
    )

    with pytest.raises(ToolchainRestoreError):
        restore(prepared, confirmed=False)

    listing = list_toolchain_backups(prepared[2])

    assert len(listing["backups"]) == 1


def test_repeated_restore_preserves_all_backups(prepared):
    from app.services.toolchain_manager.backup_storage import (
        list_toolchain_backups,
    )

    first = restore(prepared, confirmed=True)
    second = restore(prepared, confirmed=True)

    assert (
        first.previous_backup_id
        != second.previous_backup_id
    )

    listing = list_toolchain_backups(prepared[2])

    assert len(listing["backups"]) == 3

    for record in listing["backups"]:
        assert verify_backup_integrity(
            prepared[2],
            record.backup_id,
        )["valid"]

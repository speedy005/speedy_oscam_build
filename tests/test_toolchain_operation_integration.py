import pytest

from app.services.toolchain_manager.process_lock import (
    LOCK_FILENAME,
    ToolchainBusyError,
    toolchain_process_lock,
)

from app.services.toolchain_manager.operation_scope import (
    toolchain_operation,
    operation_active,
)

from app.services.toolchain_manager.backup_storage import (
    create_toolchain_backup,
    list_toolchain_backups,
)

from app.services.toolchain_manager.backup_restore import (
    restore_toolchain_backup,
)

from app.services.toolchain_manager.backup_manifest import (
    verify_backup_integrity,
)


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / "toolchains"
    target = root / "test_toolchain"
    target.mkdir(parents=True)

    (target / "compiler").write_bytes(
        b"synthetic compiler"
    )

    backup_root = tmp_path / "backups"

    return root, target, backup_root


def create_backup(installation):
    root, target, backup_root = installation

    return create_toolchain_backup(
        root,
        backup_root,
        target.name,
    )


def test_backup_uses_process_lock(installation):
    root, target, backup_root = installation

    create_backup(installation)

    assert (root / LOCK_FILENAME).is_file()


def test_backup_rejects_busy_root(installation):
    root, target, backup_root = installation

    with toolchain_process_lock(root):
        with pytest.raises(ToolchainBusyError):
            create_backup(installation)

    assert not backup_root.exists()

    assert (target / "compiler").read_bytes() == (
        b"synthetic compiler"
    )


def test_backup_nested_operation(installation):
    root, target, backup_root = installation

    with toolchain_operation(root):
        result = create_backup(installation)

        assert operation_active(root)

        assert verify_backup_integrity(
            backup_root,
            result.backup_id,
        )["valid"]

    assert not operation_active(root)


def test_restore_rejects_busy_root(installation):
    root, target, backup_root = installation

    record = create_backup(installation)

    (target / "compiler").write_bytes(b"new compiler")

    with toolchain_process_lock(root):
        with pytest.raises(ToolchainBusyError):
            restore_toolchain_backup(
                root,
                backup_root,
                record.backup_id,
                confirmed=True,
            )

    assert (target / "compiler").read_bytes() == (
        b"new compiler"
    )

    assert len(
        list_toolchain_backups(backup_root)["backups"]
    ) == 1


def test_restore_nested_operation(installation):
    root, target, backup_root = installation

    record = create_backup(installation)

    (target / "compiler").write_bytes(b"new compiler")

    with toolchain_operation(root):
        result = restore_toolchain_backup(
            root,
            backup_root,
            record.backup_id,
            confirmed=True,
        )

        assert result.restored
        assert result.previous_backup_id is not None
        assert operation_active(root)

    assert not operation_active(root)

    assert (target / "compiler").read_bytes() == (
        b"synthetic compiler"
    )


def test_lock_released_after_backup(installation):
    root, target, backup_root = installation

    create_backup(installation)

    with toolchain_process_lock(root):
        pass


def test_lock_released_after_restore(installation):
    root, target, backup_root = installation

    record = create_backup(installation)

    restore_toolchain_backup(
        root,
        backup_root,
        record.backup_id,
        confirmed=True,
    )

    with toolchain_process_lock(root):
        pass


def test_backup_failure_releases_lock(installation):
    root, target, backup_root = installation

    with pytest.raises(ValueError):
        create_toolchain_backup(
            root,
            backup_root,
            "missing_toolchain",
        )

    with toolchain_process_lock(root):
        pass



@pytest.fixture
def removable_installation(installation, monkeypatch):
    from app.services.toolchain_manager import remover

    root, target, backup_root = installation

    monkeypatch.setattr(
        remover,
        "TOOLCHAIN_DIR",
        root,
    )

    monkeypatch.setattr(
        remover,
        "list_toolchains",
        lambda: [
            {"id": target.name, "name": "Test Toolchain"},
            {"id": "native", "name": "Native"},
            {
                "id": "unsafe_toolchain",
                "name": "Unsafe Test Toolchain",
            },
        ],
    )

    return remover, root, target


def test_remover_rejects_busy_root(
    removable_installation,
):
    remover, root, target = removable_installation

    with toolchain_process_lock(root):
        with pytest.raises(ToolchainBusyError):
            remover.remove_toolchain(
                target.name,
                confirmed=True,
            )

    assert target.is_dir()

    assert (target / "compiler").read_bytes() == (
        b"synthetic compiler"
    )


def test_remover_nested_operation(
    removable_installation,
):
    remover, root, target = removable_installation

    with toolchain_operation(root):
        remover.remove_toolchain(
            target.name,
            confirmed=True,
        )

        assert operation_active(root)
        assert not target.exists()

    assert not operation_active(root)


def test_remover_releases_lock(
    removable_installation,
):
    remover, root, target = removable_installation

    remover.remove_toolchain(
        target.name,
        confirmed=True,
    )

    assert not target.exists()

    with toolchain_process_lock(root):
        pass


def test_remover_preserves_lock_file(
    removable_installation,
):
    remover, root, target = removable_installation

    with toolchain_process_lock(root):
        inode = (root / LOCK_FILENAME).stat().st_ino

    remover.remove_toolchain(
        target.name,
        confirmed=True,
    )

    assert (root / LOCK_FILENAME).is_file()

    assert (
        root / LOCK_FILENAME
    ).stat().st_ino == inode


def test_remover_native_protected(
    removable_installation,
):
    remover, root, target = removable_installation

    native = root / "native"
    native.mkdir()

    (native / "compiler").write_text("protected")

    with pytest.raises(ValueError):
        remover.remove_toolchain(
            "native",
            confirmed=True,
        )

    assert (native / "compiler").read_text() == (
        "protected"
    )


def test_remover_symlink_protected(
    removable_installation,
):
    remover, root, target = removable_installation

    outside = root.parent / "outside"
    outside.mkdir()

    (outside / "protected").write_text("unchanged")

    link = root / "unsafe_toolchain"

    link.symlink_to(
        outside,
        target_is_directory=True,
    )

    with pytest.raises(ValueError):
        remover.remove_toolchain(
            link.name,
            confirmed=True,
        )

    assert link.is_symlink()

    assert (
        outside / "protected"
    ).read_text() == "unchanged"

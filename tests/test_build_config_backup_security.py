"""Descriptor-anchored configuration backup tests."""

import os

import pytest

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)

from app.services.build_engine import (
    config_backup as backup,
)


BUILD_ID = "a" * 32
HEADER = "#define WEBIF 1\n"
SCRIPT = 'addons="WEBIF"\n'


def save(root):
    return backup.save_config_backup(
        root,
        BUILD_ID,
        HEADER,
        SCRIPT,
    )


def test_descriptor_read(tmp_path):
    root = tmp_path / "backups"
    result = save(root)

    with backup.open_backup_directory(root) as fd:
        stored = backup.load_backup_at(
            fd,
            result["backup_id"],
        )

    assert stored["config_h"] == HEADER


def test_parent_symlink_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()

    linked = tmp_path / "linked"
    linked.symlink_to(
        outside,
        target_is_directory=True,
    )

    with pytest.raises((ConfigEditorError, OSError)):
        save(linked / "backups")

    assert not list(outside.iterdir())


def test_nested_directory_creation(tmp_path):
    root = tmp_path / "one" / "two" / "three"

    result = save(root)

    assert result["verified"] is True
    assert root.is_dir()


def test_directory_replacement_read(tmp_path):
    root = tmp_path / "backups"
    moved = tmp_path / "original"

    result = save(root)

    with backup.open_backup_directory(root) as fd:
        root.rename(moved)
        root.mkdir()

        stored = backup.load_backup_at(
            fd,
            result["backup_id"],
        )

        assert stored["config_h"] == HEADER

    assert not list(root.iterdir())


def test_directory_replacement_write(
    tmp_path,
    monkeypatch,
):
    root = tmp_path / "backups"
    moved = tmp_path / "original"

    original_link = os.link

    def replace_directory(*args, **kwargs):
        root.rename(moved)
        root.mkdir()

        return original_link(*args, **kwargs)

    monkeypatch.setattr(
        backup.os,
        "link",
        replace_directory,
    )

    with pytest.raises(
        ConfigEditorError,
        match="Backup directory changed",
    ):
        save(root)

    assert not list(root.iterdir())
    assert len(list(moved.glob("*.json"))) == 1


def test_directory_descriptor_closed(tmp_path):
    root = tmp_path / "backups"

    with backup.open_backup_directory(
        root,
        create=True,
    ) as fd:
        os.fstat(fd)

    with pytest.raises(OSError):
        os.fstat(fd)


def test_descriptor_closed_after_exception(tmp_path):
    root = tmp_path / "backups"

    with pytest.raises(RuntimeError):
        with backup.open_backup_directory(
            root,
            create=True,
        ) as fd:
            raise RuntimeError("Simulated error")

    with pytest.raises(OSError):
        os.fstat(fd)


def test_backup_identity_changed(
    tmp_path,
    monkeypatch,
):
    root = tmp_path / "backups"
    result = save(root)

    original_identity = backup.identity
    calls = 0

    def changed(info):
        nonlocal calls
        calls += 1

        value = original_identity(info)

        if calls == 2:
            return value + ("changed",)

        return value

    monkeypatch.setattr(
        backup,
        "identity",
        changed,
    )

    with pytest.raises(ConfigEditorError):
        backup.load_config_backup(
            root,
            result["backup_id"],
        )


def test_failed_publication_cleanup(
    tmp_path,
    monkeypatch,
):
    root = tmp_path / "backups"

    def fail(*args, **kwargs):
        raise OSError("Simulated publication failure")

    monkeypatch.setattr(
        backup.os,
        "link",
        fail,
    )

    with pytest.raises(OSError):
        save(root)

    assert not list(root.iterdir())


def test_reused_backup_still_verified(tmp_path):
    root = tmp_path / "backups"

    first = save(root)
    second = save(root)

    assert first["backup_id"] == second["backup_id"]
    assert second["reused"] is True
    assert second["verified"] is True

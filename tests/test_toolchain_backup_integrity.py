import hashlib
import os
import shutil

import pytest

from app.services.toolchain_manager.backup_integrity import (
    BackupIntegrityError,
    snapshot_tree,
    compare_snapshots,
    snapshot_digest,
)


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "toolchain"
    root.mkdir()

    (root / "bin").mkdir()
    (root / "lib").mkdir()

    compiler = root / "bin" / "gcc"
    compiler.write_bytes(b"synthetic compiler")
    compiler.chmod(0o755)

    (root / "lib" / "libssl.a").write_bytes(
        b"synthetic library"
    )

    return root


def test_file_hash(tree):
    entries = {
        item.path: item
        for item in snapshot_tree(tree)
    }

    compiler = entries["bin/gcc"]

    assert compiler.kind == "file"
    assert compiler.mode == 0o755
    assert compiler.size == len(b"synthetic compiler")

    assert compiler.sha256 == hashlib.sha256(
        b"synthetic compiler"
    ).hexdigest()


def test_stable_snapshot(tree):
    assert snapshot_tree(tree) == snapshot_tree(tree)


def test_stable_digest(tree):
    first = snapshot_digest(snapshot_tree(tree))
    second = snapshot_digest(snapshot_tree(tree))

    assert first == second
    assert len(first) == 64


def test_identical_copy(tree, tmp_path):
    copied = tmp_path / "backup"

    shutil.copytree(tree, copied, symlinks=True)

    report = compare_snapshots(
        snapshot_tree(tree),
        snapshot_tree(copied),
    )

    assert report.valid


def test_changed_file(tree):
    before = snapshot_tree(tree)

    (tree / "bin" / "gcc").write_bytes(b"changed")

    report = compare_snapshots(
        before, snapshot_tree(tree)
    )

    assert not report.valid
    assert report.changed == ("bin/gcc",)


def test_same_size_changed_file(tree):
    before = snapshot_tree(tree)

    (tree / "bin" / "gcc").write_bytes(
        b"x" * len(b"synthetic compiler")
    )

    report = compare_snapshots(
        before, snapshot_tree(tree)
    )

    assert report.changed == ("bin/gcc",)


def test_missing_file(tree):
    before = snapshot_tree(tree)

    (tree / "lib" / "libssl.a").unlink()

    report = compare_snapshots(
        before, snapshot_tree(tree)
    )

    assert report.missing == ("lib/libssl.a",)


def test_added_file(tree):
    before = snapshot_tree(tree)

    (tree / "extra").write_text("new")

    report = compare_snapshots(
        before, snapshot_tree(tree)
    )

    assert report.added == ("extra",)


def test_changed_permissions(tree):
    before = snapshot_tree(tree)

    (tree / "bin" / "gcc").chmod(0o644)

    report = compare_snapshots(
        before, snapshot_tree(tree)
    )

    assert report.changed == ("bin/gcc",)


def test_changed_root_permissions(tree):
    before = snapshot_tree(tree)

    tree.chmod(0o700)

    report = compare_snapshots(
        before, snapshot_tree(tree)
    )

    assert "." in report.changed


def test_internal_symlink(tree):
    (tree / "bin" / "cc").symlink_to("gcc")

    entries = {
        item.path: item
        for item in snapshot_tree(tree)
    }

    assert entries["bin/cc"].kind == "symlink"
    assert entries["bin/cc"].link_target == "gcc"


def test_changed_symlink(tree):
    link = tree / "bin" / "cc"
    link.symlink_to("gcc")

    before = snapshot_tree(tree)

    link.unlink()
    link.symlink_to("../lib/libssl.a")

    report = compare_snapshots(
        before, snapshot_tree(tree)
    )

    assert report.changed == ("bin/cc",)


@pytest.mark.parametrize("target", [
    "/outside",
    "../outside",
    "../../outside",
])
def test_unsafe_symlink(tree, target):
    (tree / "unsafe").symlink_to(target)

    with pytest.raises(BackupIntegrityError):
        snapshot_tree(tree)


def test_fifo_rejected(tree):
    os.mkfifo(tree / "fifo")

    with pytest.raises(BackupIntegrityError):
        snapshot_tree(tree)


def test_privileged_mode(tree):
    (tree / "bin" / "gcc").chmod(0o4755)

    with pytest.raises(BackupIntegrityError):
        snapshot_tree(tree)


@pytest.mark.parametrize("name", [
    ".speedy-backup.json",
    ".speedy-integrity.json",
])
def test_reserved_record_rejected(tree, name):
    (tree / name).write_text("{}")

    with pytest.raises(BackupIntegrityError):
        snapshot_tree(tree)


def test_exclude_backup_records(tree):
    before = snapshot_tree(tree)

    (tree / ".speedy-backup.json").write_text("{}")
    (tree / ".speedy-integrity.json").write_text("{}")

    assert snapshot_tree(
        tree, exclude_records=True
    ) == before


def test_nested_record_not_excluded(tree):
    (tree / "lib" / ".speedy-backup.json").write_text("{}")

    entries = snapshot_tree(
        tree, exclude_records=True
    )

    assert any(
        item.path == "lib/.speedy-backup.json"
        for item in entries
    )


def test_duplicate_snapshot_rejected(tree):
    entries = snapshot_tree(tree)

    with pytest.raises(BackupIntegrityError):
        compare_snapshots(
            entries + entries, entries
        )


def test_digest_changes(tree):
    before = snapshot_digest(snapshot_tree(tree))

    (tree / "bin" / "gcc").write_bytes(b"changed")

    after = snapshot_digest(snapshot_tree(tree))

    assert before != after


def test_symlink_root_rejected(tree, tmp_path):
    link = tmp_path / "linked"
    link.symlink_to(tree, target_is_directory=True)

    with pytest.raises(OSError):
        snapshot_tree(link)

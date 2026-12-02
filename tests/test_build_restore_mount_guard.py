"""Restore mount protection regression tests."""

from pathlib import Path

import pytest

import installer.restore_mount_guard as guard


ROOT_RECORD = (
    b"1 0 8:1 / / rw - ext4 /dev/sda rw\n"
)


def record(path, identifier=2):
    encoded = str(path).encode()

    encoded = (
        encoded.replace(b"\\", b"\\134")
        .replace(b" ", b"\\040")
        .replace(b"\t", b"\\011")
        .replace(b"\n", b"\\012")
    )

    return (
        str(identifier).encode()
        + b" 1 8:1 / "
        + encoded
        + b" rw - ext4 /dev/sda rw\n"
    )


def test_parse_root():
    assert guard.parse_mountinfo(
        ROOT_RECORD
    ) == frozenset({Path("/")})


def test_parse_bind_mount():
    path = Path("/mnt/example")

    result = guard.parse_mountinfo(
        ROOT_RECORD + record(path)
    )

    assert path in result


@pytest.mark.parametrize("name", [
    "with spaces",
    "with\ttab",
    "with\nnewline",
    "with\\backslash",
])
def test_escaped_mount_paths(name):
    path = Path("/mnt") / name

    assert path in guard.parse_mountinfo(
        ROOT_RECORD + record(path)
    )


@pytest.mark.parametrize("raw", [
    b"",
    b"invalid\n",
    b"1 0 8:1 / / rw\n",
    ROOT_RECORD.rstrip(),
    record(Path("/mnt/example")),
    ROOT_RECORD + ROOT_RECORD,
])
def test_invalid_mount_information(raw):
    with pytest.raises(
        guard.RestoreMountGuardError
    ):
        guard.parse_mountinfo(raw)


def test_actual_mount_information():
    assert Path("/") in guard.read_mountpoints()


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "exchange"
    path.mkdir()
    (path / "sources").mkdir()

    return path


@pytest.mark.parametrize("relative", [
    "sources",
    "sources/tree",
    "sources/tree/deep",
])
def test_mounted_subtree_rejected(
    root, monkeypatch, relative
):
    monkeypatch.setattr(
        guard,
        "read_mountpoints",
        lambda: frozenset({
            Path("/"),
            root / relative,
        }),
    )

    with pytest.raises(
        guard.RestoreMountGuardError,
        match="mounted filesystem",
    ):
        guard.require_unmounted_exchange(
            root, "sources"
        )


def test_parent_mount_allowed(root, monkeypatch):
    monkeypatch.setattr(
        guard,
        "read_mountpoints",
        lambda: frozenset({
            Path("/"),
            root.parent,
        }),
    )

    guard.require_unmounted_exchange(
        root, "sources"
    )


def test_unrelated_mount_allowed(
    root, monkeypatch
):
    monkeypatch.setattr(
        guard,
        "read_mountpoints",
        lambda: frozenset({
            Path("/"),
            root / "sources-other",
        }),
    )

    guard.require_unmounted_exchange(
        root, "sources"
    )


def test_mount_change_rejected(
    root, monkeypatch
):
    snapshots = iter([
        frozenset({Path("/")}),
        frozenset({
            Path("/"),
            root / "sources/tree",
        }),
    ])

    monkeypatch.setattr(
        guard,
        "read_mountpoints",
        lambda: next(snapshots),
    )

    with pytest.raises(
        guard.RestoreMountGuardError,
        match="changed",
    ):
        guard.require_unmounted_exchange(
            root, "sources"
        )


@pytest.mark.parametrize("name", [
    "",
    ".",
    "..",
    "../outside",
    "nested/file",
    "nested\\file",
    "invalid\nname",
])
def test_invalid_exchange_name(root, name):
    with pytest.raises(
        guard.RestoreMountGuardError
    ):
        guard.require_unmounted_exchange(
            root, name
        )


def test_missing_entry_allowed(root):
    guard.require_unmounted_exchange(
        root, "new-file"
    )


def test_existing_file_allowed(root):
    (root / "file").write_text("content")

    guard.require_unmounted_exchange(
        root, "file"
    )


def test_guard_preserves_content(root):
    path = root / "sources/file"
    path.write_text("original")

    inode = path.stat().st_ino

    guard.require_unmounted_exchange(
        root, "sources"
    )

    assert path.read_text() == "original"
    assert path.stat().st_ino == inode

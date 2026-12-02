"""Offline tests for safe target file access."""

import hashlib
import os

import pytest

from app.services.library_manager.safe_files import (
    SafeLibraryFileError,
    read_target_file,
)


@pytest.fixture
def root(tmp_path):
    directory = tmp_path / "sysroot"
    directory.mkdir()

    library = directory / "usr/lib"
    library.mkdir(parents=True)

    (library / "libtest.so.1").write_bytes(
        b"synthetic library"
    )

    return directory


def test_regular_file(root):
    result = read_target_file(
        root, "usr/lib/libtest.so.1"
    )

    assert result.data == b"synthetic library"
    assert result.size_bytes == len(result.data)

    assert result.sha256 == hashlib.sha256(
        result.data
    ).hexdigest()

    assert result.real_path == "usr/lib/libtest.so.1"


def test_relative_symlink(root):
    (root / "usr/lib/libtest.so").symlink_to(
        "libtest.so.1"
    )

    result = read_target_file(
        root, "usr/lib/libtest.so"
    )

    assert result.real_path == "usr/lib/libtest.so.1"


def test_absolute_target_symlink(root):
    (root / "libtest.so").symlink_to(
        "/usr/lib/libtest.so.1"
    )

    result = read_target_file(
        root, "libtest.so"
    )

    assert result.real_path == "usr/lib/libtest.so.1"


def test_relative_directory_symlink(root):
    (root / "lib").symlink_to(
        "usr/lib",
        target_is_directory=True,
    )

    result = read_target_file(
        root, "lib/libtest.so.1"
    )

    assert result.real_path == "usr/lib/libtest.so.1"


def test_absolute_directory_symlink(root):
    (root / "lib").symlink_to(
        "/usr/lib",
        target_is_directory=True,
    )

    result = read_target_file(
        root, "lib/libtest.so.1"
    )

    assert result.real_path == "usr/lib/libtest.so.1"


def test_symlink_chain(root):
    (root / "first.so").symlink_to("second.so")

    (root / "second.so").symlink_to(
        "/usr/lib/libtest.so.1"
    )

    result = read_target_file(root, "first.so")

    assert result.real_path == "usr/lib/libtest.so.1"


def test_relative_parent_inside_root(root):
    (root / "usr/libtest.so").symlink_to(
        "../usr/lib/libtest.so.1"
    )

    result = read_target_file(
        root, "usr/libtest.so"
    )

    assert result.real_path == "usr/lib/libtest.so.1"


def test_relative_escape(root):
    (root.parent / "outside.so").write_bytes(
        b"outside"
    )

    (root / "escape.so").symlink_to(
        "../outside.so"
    )

    with pytest.raises(SafeLibraryFileError):
        read_target_file(root, "escape.so")


def test_absolute_host_path_not_followed(root):
    outside = root.parent / "outside.so"
    outside.write_bytes(b"outside")

    (root / "escape.so").symlink_to(outside)

    with pytest.raises(FileNotFoundError):
        read_target_file(root, "escape.so")


def test_nested_symlink_escape(root):
    (root / "first.so").symlink_to("second.so")

    (root / "second.so").symlink_to(
        "../outside.so"
    )

    with pytest.raises(SafeLibraryFileError):
        read_target_file(root, "first.so")


def test_symlink_cycle(root):
    (root / "first.so").symlink_to("second.so")
    (root / "second.so").symlink_to("first.so")

    with pytest.raises(
        SafeLibraryFileError,
        match="Symlink limit",
    ):
        read_target_file(root, "first.so")


def test_symlink_limit(root):
    (root / "first.so").symlink_to("second.so")

    (root / "second.so").symlink_to(
        "/usr/lib/libtest.so.1"
    )

    with pytest.raises(SafeLibraryFileError):
        read_target_file(
            root, "first.so", max_symlinks=1
        )


def test_missing_file(root):
    with pytest.raises(FileNotFoundError):
        read_target_file(root, "missing.so")


def test_broken_symlink(root):
    (root / "broken.so").symlink_to("missing.so")

    with pytest.raises(FileNotFoundError):
        read_target_file(root, "broken.so")


def test_directory_rejected(root):
    with pytest.raises(SafeLibraryFileError):
        read_target_file(root, "usr/lib")


def test_fifo_rejected(root):
    os.mkfifo(root / "fifo.so")

    with pytest.raises(SafeLibraryFileError):
        read_target_file(root, "fifo.so")


def test_symlink_root_rejected(root):
    link = root.parent / "linked-root"
    link.symlink_to(root, target_is_directory=True)

    with pytest.raises(OSError):
        read_target_file(
            link, "usr/lib/libtest.so.1"
        )


def test_symlink_root_parent_rejected(root):
    link = root.parent / "linked-parent"

    link.symlink_to(
        root.parent,
        target_is_directory=True,
    )

    with pytest.raises(OSError):
        read_target_file(
            link / root.name,
            "usr/lib/libtest.so.1",
        )


def test_file_size_limit(root):
    with pytest.raises(
        SafeLibraryFileError,
        match="size limit",
    ):
        read_target_file(
            root,
            "usr/lib/libtest.so.1",
            max_bytes=4,
        )


@pytest.mark.parametrize(
    "value",
    [
        "",
        None,
        "/usr/lib/libtest.so.1",
        "../outside.so",
        "usr/../../../outside.so",
        "lib" + chr(0),
        "lib" + chr(92) + "test",
    ],
)
def test_unsafe_path(root, value):
    with pytest.raises(SafeLibraryFileError):
        read_target_file(root, value)


@pytest.mark.parametrize(
    "value", [0, -1, True, None, "100"]
)
def test_invalid_byte_limit(root, value):
    with pytest.raises(SafeLibraryFileError):
        read_target_file(
            root,
            "usr/lib/libtest.so.1",
            max_bytes=value,
        )


@pytest.mark.parametrize(
    "value", [0, -1, True, None, "40"]
)
def test_invalid_symlink_limit(root, value):
    with pytest.raises(SafeLibraryFileError):
        read_target_file(
            root,
            "usr/lib/libtest.so.1",
            max_symlinks=value,
        )


def test_file_change_detected(root, monkeypatch):
    from app.services.library_manager import safe_files

    original = safe_files.os.fstat
    calls = 0

    def changed(fd):
        nonlocal calls

        info = original(fd)

        if stat_is_regular(info):
            calls += 1

            if calls == 2:
                (root / "usr/lib/libtest.so.1").write_bytes(
                    b"changed library content"
                )

                return original(fd)

        return info

    def stat_is_regular(info):
        import stat
        return stat.S_ISREG(info.st_mode)

    monkeypatch.setattr(
        safe_files.os, "fstat", changed
    )

    with pytest.raises(
        SafeLibraryFileError,
        match="changed",
    ):
        read_target_file(
            root, "usr/lib/libtest.so.1"
        )

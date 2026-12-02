"""Offline tests for target library discovery."""

import pytest

from app.services.library_manager.inventory import (
    LibraryInventoryError,
    library_kind,
    scan_library_inventory,
)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("libssl.a", "static"),
        ("libcrypto.a", "static"),
        ("libusb-1.0.so", "shared"),
        ("libssl.so.3", "shared"),
        ("libpcsclite.so.1.0.0", "shared"),
        ("libdvbcsa.so.1", "shared"),
        ("README.txt", None),
        ("libssl.h", None),
        ("libssl.so.backup", None),
        ("openssl.pc", None),
    ],
)
def test_library_kind(name, expected):
    assert library_kind(name) == expected


def test_empty_inventory(tmp_path):
    assert scan_library_inventory(tmp_path) == ()


def test_discover_libraries(tmp_path):
    directory = tmp_path / "usr" / "lib"
    directory.mkdir(parents=True)

    (directory / "libssl.a").write_bytes(b"static")
    (directory / "libssl.so.3").write_bytes(b"shared")
    (directory / "README.txt").write_text("ignored")

    result = scan_library_inventory(tmp_path)

    assert len(result) == 2
    assert result[0].kind == "static"
    assert result[1].kind == "shared"
    assert result[0].size_bytes == 6
    assert result[0].relative_path == "usr/lib/libssl.a"


def test_internal_symlink(tmp_path):
    (tmp_path / "libssl.so.3").write_bytes(b"shared")

    (tmp_path / "libssl.so").symlink_to(
        "libssl.so.3"
    )

    result = scan_library_inventory(tmp_path)

    assert len(result) == 2
    assert result[0].link_target == "libssl.so.3"


def test_external_symlink_rejected(tmp_path):
    root = tmp_path / "sysroot"
    root.mkdir()

    (tmp_path / "outside.so").write_bytes(b"outside")

    (root / "libssl.so").symlink_to(
        "../outside.so"
    )

    with pytest.raises(LibraryInventoryError):
        scan_library_inventory(root)


def test_absolute_symlink_rejected(tmp_path):
    target = tmp_path / "libssl.so.3"
    target.write_bytes(b"shared")

    (tmp_path / "libssl.so").symlink_to(target)

    with pytest.raises(LibraryInventoryError):
        scan_library_inventory(tmp_path)


def test_broken_symlink_rejected(tmp_path):
    (tmp_path / "libssl.so").symlink_to("missing.so")

    with pytest.raises(LibraryInventoryError):
        scan_library_inventory(tmp_path)


def test_missing_root(tmp_path):
    with pytest.raises(LibraryInventoryError):
        scan_library_inventory(tmp_path / "missing")


def test_symlink_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()

    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)

    with pytest.raises(LibraryInventoryError):
        scan_library_inventory(link)


def test_entry_limit(tmp_path):
    for index in range(3):
        (tmp_path / f"libtest{index}.a").write_bytes(b"test")

    with pytest.raises(
        LibraryInventoryError,
        match="limit exceeded",
    ):
        scan_library_inventory(tmp_path, max_entries=2)


@pytest.mark.parametrize("limit", [0, -1, True, None, "10"])
def test_invalid_limit(tmp_path, limit):
    with pytest.raises(LibraryInventoryError):
        scan_library_inventory(tmp_path, max_entries=limit)


def test_inventory_serialization(tmp_path):
    (tmp_path / "libz.a").write_bytes(b"test")

    item = scan_library_inventory(tmp_path)[0]

    assert item.to_dict() == {
        "name": "libz.a",
        "relative_path": "libz.a",
        "kind": "static",
        "size_bytes": 4,
        "link_target": None,
    }

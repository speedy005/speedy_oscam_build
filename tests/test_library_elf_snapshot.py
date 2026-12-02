"""Integrated safe ELF snapshot tests."""

from dataclasses import replace
import hashlib
import struct

import pytest

from tests.test_library_elf_dynamic import make_elf

from app.services.library_manager.elf_snapshot import (
    ElfSnapshotError,
    inspect_elf_snapshot,
)
from app.services.library_manager.elf_info import (
    parse_elf_header,
)
from app.services.library_manager.elf_abi import (
    AbiStatus,
)
from app.services.library_manager.safe_files import (
    SafeLibraryFileError,
)


def elf_bytes(flags=0x05000400, **kwargs):
    data = bytearray(
        make_elf(interpreter=False, **kwargs)
    )

    struct.pack_into("<I", data, 36, flags)

    return bytes(data)


@pytest.fixture
def environment(tmp_path):
    root = tmp_path / "sysroot"
    root.mkdir()

    directory = root / "usr/lib"
    directory.mkdir(parents=True)

    data = elf_bytes()

    path = directory / "libtest.so.1"
    path.write_bytes(data)

    target = replace(
        parse_elf_header(data),
        file_type="executable",
    )

    return root, path, data, target


def test_snapshot(environment):
    root, path, data, target = environment

    result = inspect_elf_snapshot(
        root,
        "usr/lib/libtest.so.1",
        target=target,
    )

    assert result.compatible
    assert result.file.data == data
    assert result.file.sha256 == (
        hashlib.sha256(data).hexdigest()
    )
    assert result.elf.architecture == "arm"
    assert result.dynamic.soname == "libtest.so.1"


def test_actual_dependencies(environment):
    root, _, _, target = environment

    result = inspect_elf_snapshot(
        root,
        "usr/lib/libtest.so.1",
        target=target,
    )

    assert result.dynamic.needed == (
        "libssl.so.3",
        "libcrypto.so.3",
    )


def test_relative_symlink(environment):
    root, path, _, target = environment

    link = path.parent / "libtest.so"
    link.symlink_to(path.name)

    result = inspect_elf_snapshot(
        root,
        "usr/lib/libtest.so",
        target=target,
    )

    assert result.compatible
    assert result.file.real_path == (
        "usr/lib/libtest.so.1"
    )


def test_absolute_target_symlink(environment):
    root, _, _, target = environment

    (root / "libtest.so").symlink_to(
        "/usr/lib/libtest.so.1"
    )

    result = inspect_elf_snapshot(
        root,
        "libtest.so",
        target=target,
    )

    assert result.compatible


def test_wrong_float_abi(environment):
    root, path, _, target = environment

    path.write_bytes(
        elf_bytes(flags=0x05000200)
    )

    result = inspect_elf_snapshot(
        root,
        "usr/lib/libtest.so.1",
        target=target,
    )

    assert not result.compatible
    assert result.abi.status == (
        AbiStatus.INCOMPATIBLE
    )


def test_unknown_float_abi(environment):
    root, path, _, target = environment

    path.write_bytes(
        elf_bytes(flags=0x05000000)
    )

    result = inspect_elf_snapshot(
        root,
        "usr/lib/libtest.so.1",
        target=target,
    )

    assert result.abi.status == AbiStatus.UNKNOWN


def test_without_target(environment):
    root, _, _, _ = environment

    result = inspect_elf_snapshot(
        root, "usr/lib/libtest.so.1"
    )

    assert result.abi is None
    assert not result.compatible


def test_invalid_elf(environment):
    root, path, _, _ = environment

    path.write_bytes(b"not an ELF file")

    with pytest.raises(ValueError):
        inspect_elf_snapshot(
            root, "usr/lib/libtest.so.1"
        )


def test_invalid_library_type(environment):
    root, path, data, _ = environment

    changed = bytearray(data)
    struct.pack_into("<H", changed, 16, 1)

    path.write_bytes(changed)

    with pytest.raises(ElfSnapshotError):
        inspect_elf_snapshot(
            root, "usr/lib/libtest.so.1"
        )


def test_library_without_dynamic_segment(environment):
    root, path, _, _ = environment

    path.write_bytes(
        elf_bytes(dynamic=False)
    )

    with pytest.raises(ElfSnapshotError):
        inspect_elf_snapshot(
            root, "usr/lib/libtest.so.1"
        )


def test_library_with_interpreter(environment):
    root, path, _, _ = environment

    path.write_bytes(make_elf())

    with pytest.raises(ElfSnapshotError):
        inspect_elf_snapshot(
            root, "usr/lib/libtest.so.1"
        )


def test_interpreter_role(environment):
    root, _, _, target = environment

    result = inspect_elf_snapshot(
        root,
        "usr/lib/libtest.so.1",
        target=target,
        role="interpreter",
    )

    assert result.compatible


def test_nested_interpreter(environment):
    root, path, _, _ = environment

    path.write_bytes(make_elf())

    with pytest.raises(ElfSnapshotError):
        inspect_elf_snapshot(
            root,
            "usr/lib/libtest.so.1",
            role="interpreter",
        )


def test_binary_role(environment):
    root, path, _, _ = environment

    path.write_bytes(make_elf())

    result = inspect_elf_snapshot(
        root,
        "usr/lib/libtest.so.1",
        role="binary",
    )

    assert result.dynamic.interpreter is not None


def test_privileged_mode(environment):
    root, path, _, _ = environment

    path.chmod(0o4755)

    if not path.stat().st_mode & 0o4000:
        pytest.skip("Filesystem does not support setuid.")

    with pytest.raises(ElfSnapshotError):
        inspect_elf_snapshot(
            root, "usr/lib/libtest.so.1"
        )


def test_size_limit(environment):
    root, _, _, _ = environment

    with pytest.raises(SafeLibraryFileError):
        inspect_elf_snapshot(
            root,
            "usr/lib/libtest.so.1",
            max_bytes=10,
        )


def test_external_symlink(environment):
    root, _, _, _ = environment

    (root / "escape.so").symlink_to(
        "../outside.so"
    )

    with pytest.raises(SafeLibraryFileError):
        inspect_elf_snapshot(root, "escape.so")


@pytest.mark.parametrize(
    "role", ["unknown", None, "", True]
)
def test_invalid_role(environment, role):
    root, _, _, _ = environment

    with pytest.raises(ElfSnapshotError):
        inspect_elf_snapshot(
            root,
            "usr/lib/libtest.so.1",
            role=role,
        )


def test_invalid_target(environment):
    root, _, _, _ = environment

    with pytest.raises(ElfSnapshotError):
        inspect_elf_snapshot(
            root,
            "usr/lib/libtest.so.1",
            target="arm",
        )


def test_serialization(environment):
    root, _, data, target = environment

    result = inspect_elf_snapshot(
        root,
        "usr/lib/libtest.so.1",
        target=target,
    ).to_dict()

    assert result["compatible"] is True
    assert result["sha256"] == (
        hashlib.sha256(data).hexdigest()
    )
    assert "data" not in result

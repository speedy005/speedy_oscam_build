"""Integrated target dependency snapshot tests."""

import struct

import pytest

from tests.test_library_elf_dynamic import make_elf

from app.services.library_manager.snapshot_resolver import (
    SnapshotResolutionError,
    resolve_elf_snapshots,
)


def synthetic_elf(
    needed=(),
    soname=None,
    runpath=None,
    rpath=None,
    interpreter=False,
    flags=0x05000400,
):
    strings = bytearray(bytes(1))
    tags = []

    def add(tag, value):
        offset = len(strings)
        strings.extend(value.encode("utf-8"))
        strings.extend(bytes(1))
        tags.append((tag, offset))

    for name in needed:
        add(1, name)

    if soname is not None:
        add(14, soname)

    if runpath is not None:
        add(29, runpath)

    if rpath is not None:
        add(15, rpath)

    tags.extend([
        (5, 0x10400),
        (10, len(strings)),
        (0, 0),
    ])

    data = bytearray(
        make_elf(
            tags=tags,
            interpreter=interpreter,
        )
    )

    struct.pack_into("<I", data, 36, flags)

    data[1024:1024 + len(strings)] = strings

    return bytes(data)


@pytest.fixture
def environment(tmp_path):
    root = tmp_path / "sysroot"
    root.mkdir()

    binary = tmp_path / "oscam"

    def write_binary(**kwargs):
        binary.write_bytes(
            synthetic_elf(**kwargs)
        )

    def write_library(relative, **kwargs):
        path = root / relative

        path.parent.mkdir(
            parents=True, exist_ok=True
        )

        path.write_bytes(
            synthetic_elf(**kwargs)
        )

        return path

    write_binary()

    return root, binary, write_binary, write_library


def test_no_dependencies(environment):
    root, binary, _, _ = environment

    report = resolve_elf_snapshots(binary, root)

    assert report.libraries == ()
    assert report.interpreter is None
    assert report.total_bytes == binary.stat().st_size


def test_direct_dependency(environment):
    root, binary, write_binary, write = environment

    write_binary(needed=("liba.so",))

    write(
        "lib/liba.so",
        soname="liba.so",
    )

    report = resolve_elf_snapshots(binary, root)

    assert len(report.libraries) == 1
    assert report.libraries[0].name == "liba.so"
    assert report.libraries[0].snapshot.compatible


def test_recursive_dependencies(environment):
    root, binary, write_binary, write = environment

    write_binary(needed=("liba.so",))

    write(
        "lib/liba.so",
        needed=("libb.so",),
    )

    write("lib/libb.so")

    report = resolve_elf_snapshots(binary, root)

    assert [
        item.name for item in report.libraries
    ] == ["liba.so", "libb.so"]


def test_cyclic_dependencies(environment):
    root, binary, write_binary, write = environment

    write_binary(needed=("liba.so",))

    write(
        "lib/liba.so",
        needed=("libb.so",),
    )

    write(
        "lib/libb.so",
        needed=("liba.so",),
    )

    report = resolve_elf_snapshots(binary, root)

    assert len(report.libraries) == 2


def test_missing_dependency(environment):
    root, binary, write_binary, _ = environment

    write_binary(needed=("libmissing.so",))

    with pytest.raises(
        SnapshotResolutionError,
        match="Missing dependency",
    ):
        resolve_elf_snapshots(binary, root)


def test_absolute_target_symlink(environment):
    root, binary, write_binary, write = environment

    write_binary(needed=("liba.so",))

    write("usr/lib/liba.so.1")

    (root / "lib").mkdir()

    (root / "lib/liba.so").symlink_to(
        "/usr/lib/liba.so.1"
    )

    report = resolve_elf_snapshots(binary, root)

    assert (
        report.libraries[0].snapshot.file.real_path
        == "usr/lib/liba.so.1"
    )


def test_directory_symlink(environment):
    root, binary, write_binary, write = environment

    write_binary(needed=("liba.so",))

    write("usr/lib/liba.so")

    (root / "lib").symlink_to(
        "/usr/lib",
        target_is_directory=True,
    )

    report = resolve_elf_snapshots(binary, root)

    assert len(report.libraries) == 1


def test_program_loader(environment):
    root, binary, write_binary, write = environment

    write_binary(interpreter=True)

    write("lib/ld-linux.so.3")

    report = resolve_elf_snapshots(binary, root)

    assert report.interpreter is not None
    assert report.interpreter.compatible


def test_loader_dependencies(environment):
    root, binary, write_binary, write = environment

    write_binary(interpreter=True)

    write(
        "lib/ld-linux.so.3",
        needed=("libc.so.6",),
    )

    write("lib/libc.so.6")

    report = resolve_elf_snapshots(binary, root)

    assert report.libraries[0].name == "libc.so.6"


def test_missing_loader(environment):
    root, binary, write_binary, _ = environment

    write_binary(interpreter=True)

    with pytest.raises(FileNotFoundError):
        resolve_elf_snapshots(binary, root)


def test_incompatible_library(environment):
    root, binary, write_binary, write = environment

    write_binary(needed=("liba.so",))

    write(
        "lib/liba.so",
        flags=0x05000200,
    )

    with pytest.raises(
        SnapshotResolutionError,
        match="ABI",
    ):
        resolve_elf_snapshots(binary, root)


def test_runpath(environment):
    root, binary, write_binary, write = environment

    write_binary(
        needed=("liba.so",),
        runpath="/opt/lib",
    )

    write("lib/liba.so")
    write("opt/lib/liba.so")

    report = resolve_elf_snapshots(binary, root)

    assert (
        report.libraries[0].snapshot.file.real_path
        == "opt/lib/liba.so"
    )


def test_origin(environment):
    root, binary, write_binary, write = environment

    write_binary(
        needed=("liba.so",),
        runpath="$ORIGIN/../lib",
    )

    write("opt/lib/liba.so")

    report = resolve_elf_snapshots(
        binary,
        root,
        target_binary_path="/opt/bin/oscam",
    )

    assert (
        report.libraries[0].snapshot.file.real_path
        == "opt/lib/liba.so"
    )


def test_inherited_rpath_rejected(environment):
    root, binary, write_binary, _ = environment

    write_binary(
        needed=("liba.so",),
        rpath="/opt/lib",
    )

    with pytest.raises(
        SnapshotResolutionError,
        match="Inherited RPATH",
    ):
        resolve_elf_snapshots(binary, root)


def test_conflicting_dependencies(environment):
    root, binary, write_binary, write = environment

    write_binary(
        needed=("liba.so", "libb.so"),
    )

    write(
        "lib/liba.so",
        needed=("libc.so",),
        runpath="/opt/a",
    )

    write(
        "lib/libb.so",
        needed=("libc.so",),
        runpath="/opt/b",
    )

    write("opt/a/libc.so")
    write("opt/b/libc.so")

    with pytest.raises(
        SnapshotResolutionError,
        match="Conflicting dependency",
    ):
        resolve_elf_snapshots(binary, root)


def test_wrong_soname(environment):
    root, binary, write_binary, write = environment

    write_binary(needed=("liba.so",))

    write(
        "lib/liba.so",
        soname="libother.so",
    )

    with pytest.raises(
        SnapshotResolutionError,
        match="SONAME mismatch",
    ):
        resolve_elf_snapshots(binary, root)


def test_dependency_limit(environment):
    root, binary, write_binary, write = environment

    write_binary(
        needed=("liba.so", "libb.so"),
    )

    write("lib/liba.so")
    write("lib/libb.so")

    with pytest.raises(
        SnapshotResolutionError,
        match="context limit",
    ):
        resolve_elf_snapshots(
            binary,
            root,
            max_dependencies=1,
        )


def test_total_size_limit(environment):
    root, binary, write_binary, write = environment

    write_binary(needed=("liba.so",))
    write("lib/liba.so")

    with pytest.raises(ValueError):
        resolve_elf_snapshots(
            binary,
            root,
            max_total_bytes=3000,
        )


@pytest.mark.parametrize(
    "value", [0, -1, True, None, "100"]
)
def test_invalid_limit(environment, value):
    root, binary, _, _ = environment

    with pytest.raises(SnapshotResolutionError):
        resolve_elf_snapshots(
            binary,
            root,
            max_total_bytes=value,
        )


def test_serialization(environment):
    root, binary, write_binary, write = environment

    write_binary(needed=("liba.so",))
    write("lib/liba.so")

    report = resolve_elf_snapshots(
        binary, root
    ).to_dict()

    assert report["successful"] is True

    snapshot = report["libraries"][0]["snapshot"]

    assert len(snapshot["sha256"]) == 64
    assert "data" not in snapshot

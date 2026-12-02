"""Offline recursive dependency resolution tests."""

from dataclasses import replace

import pytest

from app.services.library_manager import (
    dependency_resolver as resolver,
)
from app.services.library_manager.elf_info import ElfInfo
from app.services.library_manager.elf_dynamic import (
    ElfDynamicInfo,
)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    root = tmp_path / "sysroot"
    root.mkdir()

    binary = tmp_path / "oscam"
    binary.write_bytes(b"synthetic")

    target = ElfInfo(
        architecture="arm",
        machine=40,
        bits=32,
        endian="little",
        file_type="executable",
        os_abi=0,
        abi_version=0,
        flags=0x05000400,
    )

    headers = {binary: target}
    metadata = {}

    def define(
        path,
        needed=(),
        soname=None,
        info=None,
    ):
        path.parent.mkdir(
            parents=True, exist_ok=True
        )

        path.write_bytes(b"synthetic")

        headers[path] = info or replace(
            target, file_type="shared_object"
        )

        metadata[path] = ElfDynamicInfo(
            needed=tuple(needed),
            soname=soname,
            rpath=None,
            runpath=None,
            interpreter=None,
            dynamic=True,
        )

        return path

    def set_binary(needed):
        define(binary, needed, info=target)

    set_binary(())

    monkeypatch.setattr(
        resolver, "read_elf_info",
        lambda path: headers[path],
    )

    monkeypatch.setattr(
        resolver, "read_elf_dynamic",
        lambda path: metadata[path],
    )

    return root, binary, define, set_binary, target


def test_no_dependencies(environment):
    root, binary, _, _, _ = environment

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert report.successful
    assert report.libraries == ()


def test_direct_dependency(environment):
    root, binary, define, set_binary, _ = environment

    set_binary(("libssl.so.3",))
    define(
        root / "libssl.so.3",
        soname="libssl.so.3",
    )

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert report.successful
    assert len(report.libraries) == 1
    assert report.libraries[0].name == "libssl.so.3"


def test_recursive_dependencies(environment):
    root, binary, define, set_binary, _ = environment

    set_binary(("libssl.so.3",))

    define(
        root / "libssl.so.3",
        ("libcrypto.so.3",),
    )

    define(
        root / "libcrypto.so.3",
        ("libc.so.6",),
    )

    define(root / "libc.so.6")

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert report.successful

    assert [
        item.name for item in report.libraries
    ] == [
        "libssl.so.3",
        "libcrypto.so.3",
        "libc.so.6",
    ]


def test_cyclic_dependencies(environment):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so",))

    define(root / "liba.so", ("libb.so",))
    define(root / "libb.so", ("liba.so",))

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert report.successful
    assert len(report.libraries) == 2


def test_duplicate_dependencies(environment):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so", "liba.so"))
    define(root / "liba.so")

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert len(report.libraries) == 1


def test_missing_dependency(environment):
    root, binary, _, set_binary, _ = environment

    set_binary(("libmissing.so",))

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert not report.successful
    assert report.issues[0].reason == "missing"


def test_missing_indirect_dependency(environment):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so",))
    define(root / "liba.so", ("libmissing.so",))

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert not report.successful
    assert report.issues[0].required_by == "liba.so"


def test_wrong_architecture(environment):
    root, binary, define, set_binary, target = environment

    set_binary(("liba.so",))

    define(
        root / "liba.so",
        info=replace(
            target,
            architecture="x86_64",
            machine=62,
            bits=64,
            file_type="shared_object",
        ),
    )

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert not report.successful

    assert report.issues[0].reason == (
        "no_compatible_candidate"
    )


def test_wrong_float_abi(environment):
    root, binary, define, set_binary, target = environment

    set_binary(("liba.so",))

    define(
        root / "liba.so",
        info=replace(
            target,
            file_type="shared_object",
            flags=0x05000200,
        ),
    )

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert not report.successful


def test_unknown_abi(environment):
    root, binary, define, set_binary, target = environment

    set_binary(("liba.so",))

    define(
        root / "liba.so",
        info=replace(
            target,
            file_type="shared_object",
            flags=0x05000000,
        ),
    )

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert report.issues[0].reason == "unknown_abi"


def test_ambiguous_candidates(environment):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so",))

    define(root / "lib" / "liba.so")
    define(root / "usr/lib" / "liba.so")

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert not report.successful

    assert report.issues[0].reason == (
        "ambiguous_candidates"
    )


def test_internal_symlink(environment):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so.1",))

    define(
        root / "liba.so.1.2",
        soname="liba.so.1",
    )

    (root / "liba.so.1").symlink_to(
        "liba.so.1.2"
    )

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert report.successful

    assert report.libraries[0].real_path == (
        "liba.so.1.2"
    )


def test_wrong_soname(environment):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so",))

    define(
        root / "liba.so",
        soname="libother.so",
    )

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert not report.successful


@pytest.mark.parametrize(
    "name",
    [
        "../liba.so",
        "/lib/liba.so",
        "lib/a.so",
        "..",
        "",
    ],
)
def test_unsafe_dependency(environment, name):
    root, binary, _, set_binary, _ = environment

    set_binary((name,))

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert report.issues[0].reason == (
        "unsafe_dependency_name"
    )


def test_dependency_limit(environment):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so",))

    define(root / "liba.so", ("libb.so",))
    define(root / "libb.so")

    with pytest.raises(
        resolver.DependencyResolutionError,
        match="limit exceeded",
    ):
        resolver.resolve_dependencies(
            binary, root, max_dependencies=1
        )


@pytest.mark.parametrize(
    "limit", [0, -1, True, None, "10"]
)
def test_invalid_limit(environment, limit):
    root, binary, _, _, _ = environment

    with pytest.raises(
        resolver.DependencyResolutionError
    ):
        resolver.resolve_dependencies(
            binary, root, max_dependencies=limit
        )


def test_report_serialization(environment):
    root, binary, _, _, _ = environment

    report = resolver.resolve_dependencies(
        binary, root
    )

    assert report.to_dict()["successful"] is True


def test_strict_search_default_directory(environment):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so",))
    define(root / "usr/lib/liba.so")

    report = resolver.resolve_dependencies(
        binary, root, strict_search=True
    )

    assert report.successful
    assert report.libraries[0].relative_path == (
        "usr/lib/liba.so"
    )


def test_strict_search_priority(environment):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so",))

    define(root / "lib/liba.so")
    define(root / "usr/lib/liba.so")

    report = resolver.resolve_dependencies(
        binary, root, strict_search=True
    )

    assert report.successful
    assert report.libraries[0].relative_path == (
        "lib/liba.so"
    )


def test_strict_search_ignores_unlisted_directory(
    environment
):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so",))
    define(root / "unlisted/liba.so")

    report = resolver.resolve_dependencies(
        binary, root, strict_search=True
    )

    assert not report.successful
    assert report.issues[0].reason == "missing"


def test_strict_search_custom_defaults(environment):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so",))
    define(root / "lib64/liba.so")

    report = resolver.resolve_dependencies(
        binary,
        root,
        strict_search=True,
        default_paths=("lib64",),
    )

    assert report.successful


@pytest.mark.parametrize(
    "rpath,runpath,expected",
    [
        ("/opt/lib", None, "opt/lib/liba.so"),
        ("/opt/lib", "/new/lib", "new/lib/liba.so"),
        (None, "$ORIGIN/../lib", "usr/lib/liba.so"),
        (None, "${ORIGIN}/../lib", "usr/lib/liba.so"),
    ],
)
def test_strict_embedded_search_paths(
    environment, monkeypatch, rpath, runpath, expected
):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so",))

    for directory in (
        "lib", "usr/lib", "opt/lib", "new/lib"
    ):
        define(root / directory / "liba.so")

    original_reader = resolver.read_elf_dynamic

    def reader(path):
        result = original_reader(path)

        if path == binary:
            return replace(
                result,
                rpath=rpath,
                runpath=runpath,
            )

        return result

    monkeypatch.setattr(
        resolver, "read_elf_dynamic", reader
    )

    report = resolver.resolve_dependencies(
        binary, root, strict_search=True
    )

    assert report.successful
    assert report.libraries[0].relative_path == expected


def test_strict_recursive_origin(
    environment, monkeypatch
):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so",))

    first = define(
        root / "opt/lib/liba.so",
        ("libb.so",),
    )

    define(root / "opt/lib/plugins/libb.so")

    original_reader = resolver.read_elf_dynamic

    def reader(path):
        result = original_reader(path)

        if path == binary:
            return replace(
                result, runpath="/opt/lib"
            )

        if path == first:
            return replace(
                result, runpath="$ORIGIN/plugins"
            )

        return result

    monkeypatch.setattr(
        resolver, "read_elf_dynamic", reader
    )

    report = resolver.resolve_dependencies(
        binary, root, strict_search=True
    )

    assert report.successful
    assert len(report.libraries) == 2

    assert report.libraries[1].relative_path == (
        "opt/lib/plugins/libb.so"
    )


def test_strict_unsafe_search_path(
    environment, monkeypatch
):
    root, binary, define, set_binary, _ = environment

    set_binary(("liba.so",))
    define(root / "lib/liba.so")

    original_reader = resolver.read_elf_dynamic

    def reader(path):
        result = original_reader(path)

        if path == binary:
            return replace(
                result, runpath="/../../outside"
            )

        return result

    monkeypatch.setattr(
        resolver, "read_elf_dynamic", reader
    )

    report = resolver.resolve_dependencies(
        binary, root, strict_search=True
    )

    assert not report.successful
    assert report.issues[0].reason == (
        "unsupported_search_path"
    )


@pytest.mark.parametrize(
    "value", [None, 0, 1, "true"]
)
def test_invalid_strict_search(environment, value):
    root, binary, _, _, _ = environment

    with pytest.raises(
        resolver.DependencyResolutionError
    ):
        resolver.resolve_dependencies(
            binary, root, strict_search=value
        )

"""Offline target interpreter validation tests."""

from dataclasses import replace

import pytest

from app.services.library_manager import (
    interpreter as service,
)

from app.services.library_manager.elf_info import ElfInfo
from app.services.library_manager.elf_dynamic import (
    ElfDynamicInfo,
)

from app.services.library_manager.interpreter import (
    InterpreterStatus,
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

    metadata = {
        binary: ElfDynamicInfo(
            needed=("libc.so.6",),
            soname=None,
            rpath=None,
            runpath=None,
            interpreter="/lib/ld-linux-armhf.so.3",
            dynamic=True,
        )
    }

    def define_loader(
        relative="lib/ld-linux-armhf.so.3",
        info=None,
        interpreter=None,
    ):
        path = root / relative

        path.parent.mkdir(
            parents=True, exist_ok=True
        )

        path.write_bytes(b"synthetic")

        headers[path] = info or replace(
            target, file_type="shared_object"
        )

        metadata[path] = ElfDynamicInfo(
            needed=(),
            soname=None,
            rpath=None,
            runpath=None,
            interpreter=interpreter,
            dynamic=True,
        )

        return path

    def set_interpreter(value):
        metadata[binary] = replace(
            metadata[binary],
            interpreter=value,
        )

    def read_info(path):
        if path not in headers:
            raise ValueError("Invalid ELF file.")

        return headers[path]

    monkeypatch.setattr(
        service, "read_elf_info", read_info
    )

    monkeypatch.setattr(
        service,
        "read_elf_dynamic",
        lambda path: metadata[path],
    )

    return (
        root,
        binary,
        target,
        define_loader,
        set_interpreter,
    )


def test_no_interpreter(environment):
    root, binary, _, _, set_loader = environment

    set_loader(None)

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.successful
    assert result.status == (
        InterpreterStatus.NOT_REQUIRED
    )


def test_valid_interpreter(environment):
    root, binary, _, define, _ = environment

    define()

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.successful
    assert result.status == InterpreterStatus.VERIFIED
    assert result.real_path == (
        "lib/ld-linux-armhf.so.3"
    )


def test_missing_interpreter(environment):
    root, binary, _, _, _ = environment

    result = service.inspect_interpreter(
        binary, root
    )

    assert not result.successful
    assert result.status == InterpreterStatus.MISSING


def test_wrong_architecture(environment):
    root, binary, target, define, _ = environment

    define(
        info=replace(
            target,
            architecture="x86_64",
            machine=62,
            bits=64,
            file_type="shared_object",
        )
    )

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.status == (
        InterpreterStatus.INCOMPATIBLE
    )


def test_wrong_float_abi(environment):
    root, binary, target, define, _ = environment

    define(
        info=replace(
            target,
            file_type="shared_object",
            flags=0x05000200,
        )
    )

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.status == (
        InterpreterStatus.INCOMPATIBLE
    )


def test_unknown_abi(environment):
    root, binary, target, define, _ = environment

    define(
        info=replace(
            target,
            file_type="shared_object",
            flags=0x05000000,
        )
    )

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.status == (
        InterpreterStatus.UNKNOWN_ABI
    )


def test_invalid_elf(environment):
    root, binary, _, _, _ = environment

    directory = root / "lib"
    directory.mkdir()

    (directory / "ld-linux-armhf.so.3").write_bytes(
        b"invalid"
    )

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.status == (
        InterpreterStatus.INVALID_ELF
    )


def test_invalid_elf_type(environment):
    root, binary, target, define, _ = environment

    define(
        info=replace(
            target,
            file_type="relocatable",
        )
    )

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.status == (
        InterpreterStatus.INVALID_ELF
    )


def test_nested_interpreter(environment):
    root, binary, _, define, _ = environment

    define(interpreter="/lib/other-loader.so")

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.status == (
        InterpreterStatus.INVALID_ELF
    )


def test_internal_symlink(environment):
    root, binary, _, define, _ = environment

    define("lib/ld-2.25.so")

    (root / "lib/ld-linux-armhf.so.3").symlink_to(
        "ld-2.25.so"
    )

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.successful
    assert result.real_path == "lib/ld-2.25.so"


def test_absolute_symlink(environment):
    root, binary, _, define, _ = environment

    target = define("lib/ld-2.25.so")

    (root / "lib/ld-linux-armhf.so.3").symlink_to(
        target
    )

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.status == (
        InterpreterStatus.UNSAFE_PATH
    )


def test_external_symlink(environment):
    root, binary, _, _, _ = environment

    directory = root / "lib"
    directory.mkdir()

    outside = root.parent / "outside.so"
    outside.write_bytes(b"outside")

    (directory / "ld-linux-armhf.so.3").symlink_to(
        "../../outside.so"
    )

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.status == (
        InterpreterStatus.UNSAFE_PATH
    )


def test_directory_loader(environment):
    root, binary, _, _, _ = environment

    (root / "lib/ld-linux-armhf.so.3").mkdir(
        parents=True
    )

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.status == (
        InterpreterStatus.UNSAFE_PATH
    )


@pytest.mark.parametrize(
    "value",
    [
        "/../../outside.so",
        "lib/loader.so",
        "/",
        "$ORIGIN/loader.so",
    ],
)
def test_unsafe_interpreter_path(environment, value):
    root, binary, _, _, set_loader = environment

    set_loader(value)

    result = service.inspect_interpreter(
        binary, root
    )

    assert result.status == (
        InterpreterStatus.UNSAFE_PATH
    )


def test_missing_sysroot(environment):
    root, binary, _, _, _ = environment

    with pytest.raises(ValueError):
        service.inspect_interpreter(
            binary, root / "missing"
        )


def test_symlink_sysroot(environment):
    root, binary, _, _, _ = environment

    link = root.parent / "linked-root"
    link.symlink_to(root, target_is_directory=True)

    with pytest.raises(ValueError):
        service.inspect_interpreter(
            binary, link
        )


def test_serialization(environment):
    root, binary, _, define, _ = environment

    define()

    result = service.inspect_interpreter(
        binary, root
    ).to_dict()

    assert result["successful"] is True
    assert result["status"] == "verified"

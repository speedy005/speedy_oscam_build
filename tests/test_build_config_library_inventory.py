"""Offline tests for configuration library inspection."""

import struct

import pytest

from app.services.build_engine.config_library_inventory import (
    inspect_required_libraries,
    inspect_library_file,
    inspect_header,
    validate_directories,
)


TARGET = {
    "machine": 40,
    "bits": 32,
    "endian": "little",
    "flags": 0x400,
}


def elf_header(machine=40, flags=0x5000400, kind=3):
    ident = (
        bytes.fromhex("7f454c46")
        + bytes([1, 1, 1])
        + bytes(9)
    )

    return ident + struct.pack(
        "<HHIIIIIHHHHHH",
        kind, machine, 1,
        0, 0, 0, flags,
        52, 0, 0, 0, 0, 0,
    )


@pytest.fixture
def root(tmp_path):
    (tmp_path / "usr/lib").mkdir(parents=True)
    (tmp_path / "usr/include/openssl").mkdir(
        parents=True
    )
    (tmp_path / "usr/lib/pkgconfig").mkdir()

    return tmp_path


def inspect(root, names=("libssl",)):
    return inspect_required_libraries(
        root,
        names,
        target=TARGET,
    )


def record(root):
    return inspect(root)["records"][0]


def test_missing_library(root):
    assert record(root)["status"] == "not_found"


def test_shared_library(root):
    (root / "usr/lib/libssl.so").write_bytes(
        elf_header()
    )

    assert record(root)["status"] == "detected"


def test_wrong_machine(root):
    (root / "usr/lib/libssl.so").write_bytes(
        elf_header(machine=8)
    )

    assert (
        record(root)["status"]
        == "architecture_mismatch"
    )


def test_wrong_arm_float_abi(root):
    (root / "usr/lib/libssl.so").write_bytes(
        elf_header(flags=0x5000200)
    )

    assert (
        record(root)["status"]
        == "architecture_mismatch"
    )


def test_static_archive(root):
    (root / "usr/lib/libssl.a").write_bytes(
        b"!<arch>\n"
    )

    item = record(root)

    assert item["status"] == "review_required"
    assert item["files"][0]["kind"] == "static"


def test_invalid_archive(root):
    (root / "usr/lib/libssl.a").write_bytes(
        b"invalid"
    )

    assert record(root)["status"] == "review_required"


def test_linker_script(root):
    (root / "usr/lib/libssl.so").write_text(
        "GROUP ( libssl.so.3 )"
    )

    assert record(root)["status"] == "review_required"


def test_relative_symlink(root):
    directory = root / "usr/lib"

    (directory / "libssl.so.3").write_bytes(
        elf_header()
    )

    (directory / "libssl.so").symlink_to(
        "libssl.so.3"
    )

    assert record(root)["status"] == "detected"


def test_target_absolute_symlink(root):
    directory = root / "usr/lib"

    (directory / "libssl.so.3").write_bytes(
        elf_header()
    )

    (directory / "libssl.so").symlink_to(
        "/usr/lib/libssl.so.3"
    )

    assert record(root)["status"] == "detected"


def test_escaping_symlink(root):
    (root / "usr/lib/libssl.so").symlink_to(
        "../../../outside.so"
    )

    assert record(root)["status"] == "review_required"


def test_header_detection(root):
    header = root / "usr/include/openssl/opensslv.h"

    header.write_text(
        '#define OPENSSL_VERSION_STR "3.6.5"\n'
    )

    item = record(root)

    assert item["headers"][0]["status"] == "detected"
    assert item["version_metadata"]["version"] == "3.6.5"


def test_metadata_without_binary(root):
    (root / "usr/lib/pkgconfig/libssl.pc").write_text(
        "Name: OpenSSL\n"
        "Description: Test library\n"
        "Version: 3.6.5\n"
        "Libs: -lssl\n"
    )

    item = record(root)

    assert item["status"] == "not_found"
    assert item["version_metadata"]["version"] == "3.6.5"


def test_version_conflict(root):
    (root / "usr/include/openssl/opensslv.h").write_text(
        '#define OPENSSL_VERSION_STR "3.6.5"\n'
    )

    (root / "usr/lib/pkgconfig/libssl.pc").write_text(
        "Name: OpenSSL\n"
        "Description: Test library\n"
        "Version: 3.5.5\n"
        "Libs: -lssl\n"
    )

    assert (
        record(root)["version_metadata"]["status"]
        == "conflict"
    )


def test_separate_ssl_and_crypto(root):
    (root / "usr/lib/libssl.so").write_bytes(
        elf_header()
    )

    result = inspect(root, ("libssl", "libcrypto"))

    states = {
        item["name"]: item["status"]
        for item in result["records"]
    }

    assert states == {
        "libssl": "detected",
        "libcrypto": "not_found",
    }


def test_no_execution_claim(root):
    result = inspect(root)

    assert result["host_fallback"] is False
    assert result["compiler_executed"] is False
    assert result["link_verified"] is False
    assert result["abi_verified"] is False
    assert result["library_availability_verified"] is False


def test_unknown_target(root):
    (root / "usr/lib/libssl.so").write_bytes(
        elf_header()
    )

    item = inspect_library_file(
        root,
        "usr/lib/libssl.so",
        None,
    )

    assert item["status"] == "review_required"


def test_executable_not_shared_library(root):
    (root / "usr/lib/libssl.so").write_bytes(
        elf_header(kind=2)
    )

    assert record(root)["status"] == "review_required"


def test_missing_header(root):
    assert inspect_header(
        root,
        "usr/include/openssl/opensslv.h",
    ) is None


def test_empty_requirements(root):
    assert inspect(root, ())["records"] == []


def test_duplicate_requirements(root):
    assert len(
        inspect(root, ("libssl", "libssl"))["records"]
    ) == 1


@pytest.mark.parametrize("name", [
    "../libssl",
    "/usr/lib/libssl",
    "ssl",
    "",
    None,
    "libssl;command",
])
def test_invalid_library_name(root, name):
    with pytest.raises(ValueError):
        inspect(root, (name,))


@pytest.mark.parametrize("directory", [
    "/usr/lib",
    "../lib",
    "usr/../lib",
    "",
    "usr//lib",
    ".",
    "usr/lib\n",
])
def test_invalid_directory(directory):
    with pytest.raises(ValueError):
        validate_directories((directory,))


def test_directory_limit():
    with pytest.raises(ValueError):
        validate_directories(("lib",) * 33)


def test_library_limit(root):
    with pytest.raises(ValueError):
        inspect(root, ("libssl",) * 33)


def test_duplicate_directories():
    assert validate_directories(
        ("lib", "usr/lib", "lib")
    ) == ("lib", "usr/lib")

from pathlib import Path

import pytest

from app.services.toolchain_manager import checker


@pytest.fixture
def setup_toolchain(tmp_path, monkeypatch):
    root = tmp_path / "toolchains"
    root.mkdir()

    install = root / "test_toolchain"
    (install / "bin").mkdir(parents=True)
    (install / "sysroot").mkdir()

    prefix = "test-linux-"

    for suffix in ("gcc", "g++", "ld", "ar", "strip", "gdb"):
        binary = install / "bin" / f"{prefix}{suffix}"
        binary.write_text("#!/bin/sh\n", encoding="utf-8")
        binary.chmod(0o755)

    monkeypatch.setattr(checker, "TOOLCHAIN_DIR", root)
    monkeypatch.setattr(
        checker,
        "list_toolchains",
        lambda: [{
            "id": "test_toolchain",
            "compiler": prefix,
            "sysroot": "sysroot",
        }],
    )

    return install


def test_check_complete_toolchain(setup_toolchain):
    result = checker.check_toolchain("test_toolchain")

    assert result["status"] == "ready"
    assert result["installed"] is True
    assert result["compiler_found"] is True
    assert result["sysroot_found"] is True
    assert result["missing_tools"] == []


def test_check_missing_toolchain(tmp_path, monkeypatch):
    monkeypatch.setattr(checker, "TOOLCHAIN_DIR", tmp_path)
    monkeypatch.setattr(
        checker,
        "list_toolchains",
        lambda: [{
            "id": "test_toolchain",
            "compiler": "test-linux-",
            "sysroot": "sysroot",
        }],
    )

    result = checker.check_toolchain("test_toolchain")

    assert result["status"] == "not_installed"
    assert result["installed"] is False


def test_check_missing_compiler(setup_toolchain):
    compiler = setup_toolchain / "bin" / "test-linux-gcc"
    compiler.unlink()

    result = checker.check_toolchain("test_toolchain")

    assert result["status"] == "incomplete"
    assert result["compiler_found"] is False
    assert "gcc" in result["missing_tools"]


def test_check_missing_sysroot(setup_toolchain):
    (setup_toolchain / "sysroot").rmdir()

    result = checker.check_toolchain("test_toolchain")

    assert result["status"] == "incomplete"
    assert result["sysroot_found"] is False


def test_check_non_executable_compiler(setup_toolchain):
    compiler = setup_toolchain / "bin" / "test-linux-gcc"
    compiler.chmod(0o644)

    result = checker.check_toolchain("test_toolchain")

    assert result["compiler_found"] is False


def test_check_rejects_invalid_id():
    with pytest.raises(ValueError):
        checker.check_toolchain("../outside")


def test_check_rejects_unknown_toolchain(monkeypatch, tmp_path):
    monkeypatch.setattr(checker, "TOOLCHAIN_DIR", tmp_path)
    monkeypatch.setattr(checker, "list_toolchains", lambda: [])

    with pytest.raises(ValueError, match="Unbekannte Toolchain"):
        checker.check_toolchain("unknown")


def test_check_rejects_unsafe_compiler_prefix(setup_toolchain, monkeypatch):
    monkeypatch.setattr(
        checker,
        "list_toolchains",
        lambda: [{
            "id": "test_toolchain",
            "compiler": "../../outside-",
            "sysroot": "sysroot",
        }],
    )

    with pytest.raises(ValueError, match="Compiler-Präfix"):
        checker.check_toolchain("test_toolchain")


def test_check_rejects_bin_symlink_escape(setup_toolchain, tmp_path):
    bin_dir = setup_toolchain / "bin"
    external_dir = tmp_path / "external"
    external_dir.mkdir()

    for path in bin_dir.iterdir():
        path.unlink()

    bin_dir.rmdir()
    bin_dir.symlink_to(external_dir, target_is_directory=True)

    result = checker.check_toolchain("test_toolchain")

    assert result["status"] == "incomplete"
    assert result["compiler_found"] is False


def test_check_rejects_compiler_symlink_escape(setup_toolchain, tmp_path):
    compiler = setup_toolchain / "bin" / "test-linux-gcc"
    external_compiler = tmp_path / "external-gcc"
    external_compiler.write_text("#!/bin/sh\n", encoding="utf-8")
    external_compiler.chmod(0o755)

    compiler.unlink()
    compiler.symlink_to(external_compiler)

    result = checker.check_toolchain("test_toolchain")

    assert result["status"] == "incomplete"
    assert result["compiler_found"] is False
    assert "gcc" in result["missing_tools"]


def test_check_detects_linux_kernel_version(setup_toolchain):
    header = setup_toolchain / "sysroot/include/linux/version.h"
    header.parent.mkdir(parents=True)
    header.write_text(
        "#define LINUX_VERSION_CODE 330753\n",
        encoding="utf-8",
    )

    result = checker.check_toolchain("test_toolchain")

    assert result["linux_headers"]["found"] is True
    assert result["linux_headers"]["version"] == "5.12.1"


def test_check_detects_glibc(setup_toolchain):
    libc = setup_toolchain / "sysroot/lib/libc.so.6"
    libc.parent.mkdir(parents=True)
    libc.write_bytes(b"test GLIBC_2.31 test GLIBC_2.35 test")

    result = checker.check_toolchain("test_toolchain")

    assert result["libc"]["type"] == "glibc"
    assert result["libc"]["version"] == "2.35"


def test_check_detects_dependency_headers_in_include(setup_toolchain):
    sysroot = setup_toolchain / "sysroot"
    headers = {
        "openssl/crypto.h": "crypto",
        "PCSC/winscard.h": "pcsclite",
        "libusb-1.0/libusb.h": "libusb",
        "pthread.h": "pthread",
        "dvbcsa/dvbcsa.h": "dvbcsa",
        "zlib.h": "zlib",
    }

    for relative, _name in headers.items():
        header = sysroot / "include" / relative
        header.parent.mkdir(parents=True, exist_ok=True)
        header.write_text("/* test header */\n", encoding="utf-8")

    result = checker.check_toolchain("test_toolchain")
    detected = result["dependency_headers"]

    for name in headers.values():
        assert detected[name]["found"] is True


def test_check_detects_dependency_headers_in_usr_include(setup_toolchain):
    header = setup_toolchain / "sysroot/usr/include/openssl/crypto.h"
    header.parent.mkdir(parents=True)
    header.write_text("/* test header */\n", encoding="utf-8")

    result = checker.check_toolchain("test_toolchain")

    assert result["dependency_headers"]["crypto"]["found"] is True
    assert result["dependency_headers"]["crypto"]["path"] == (
        "usr/include/openssl/crypto.h"
    )


def test_check_reports_missing_dependency_headers(setup_toolchain):
    result = checker.check_toolchain("test_toolchain")

    for name in ("crypto", "pcsclite", "libusb", "pthread", "dvbcsa", "zlib"):
        assert result["dependency_headers"][name]["found"] is False
        assert result["dependency_headers"][name]["path"] is None


def test_check_rejects_dependency_header_symlink_escape(setup_toolchain, tmp_path):
    sysroot = setup_toolchain / "sysroot"
    external = tmp_path / "external-crypto.h"
    external.write_text("/* external header */\n", encoding="utf-8")

    include = sysroot / "include/openssl"
    include.mkdir(parents=True)
    (include / "crypto.h").symlink_to(external)

    result = checker.check_toolchain("test_toolchain")

    assert result["dependency_headers"]["crypto"]["found"] is False

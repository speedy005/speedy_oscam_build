"""Tests for passive QEMU smoke-test planning."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from app.services.toolchain_manager.qemu_smoke_test import (
    plan_qemu_smoke_test,
)


def _setup(root):
    binary = root / "oscam"
    binary.write_bytes(b"mock binary")
    sysroot = root / "sysroot"
    sysroot.mkdir()
    return binary, sysroot


def test_disabled_by_default():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        result = plan_qemu_smoke_test(
            root / "missing", root / "missing-sysroot", "arm-linux-"
        )
    assert result["status"] == "disabled"
    assert result["execution_allowed"] is False


def test_missing_binary():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        result = plan_qemu_smoke_test(
            root / "missing", root, "arm-linux-", enabled=True
        )
    assert result["status"] == "skip"
    assert result["reason"] == "binary_missing"


def test_unknown_architecture():
    with TemporaryDirectory() as directory:
        binary, sysroot = _setup(Path(directory))
        result = plan_qemu_smoke_test(
            binary, sysroot, "", enabled=True
        )
    assert result["reason"] == "target_architecture_unknown"


def test_missing_sysroot():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        binary, _ = _setup(root)
        with patch(
            "app.services.toolchain_manager.qemu_smoke_test.shutil.which",
            return_value="/usr/bin/qemu-arm",
        ):
            result = plan_qemu_smoke_test(
                binary, root / "missing", "arm-linux-", enabled=True
            )
    assert result["reason"] == "sysroot_missing"


def test_qemu_not_found():
    with TemporaryDirectory() as directory:
        binary, sysroot = _setup(Path(directory))
        with patch(
            "app.services.toolchain_manager.qemu_smoke_test.shutil.which",
            return_value=None,
        ):
            result = plan_qemu_smoke_test(
                binary, sysroot, "arm-linux-", enabled=True
            )
    assert result["reason"] == "qemu_not_found"
    assert result["qemu_binary"] == "qemu-arm"


def test_ready_for_manual_review():
    with TemporaryDirectory() as directory:
        binary, sysroot = _setup(Path(directory))
        with patch(
            "app.services.toolchain_manager.qemu_smoke_test.shutil.which",
            return_value="/usr/bin/qemu-arm",
        ):
            result = plan_qemu_smoke_test(
                binary,
                sysroot,
                "arm-linux-",
                enabled=True,
                timeout=8,
                expected_output="Server running",
                parameters="-b 10000",
            )

    assert result["status"] == "ready_for_manual_review"
    assert result["execution_allowed"] is False
    assert result["timeout"] == 8
    assert result["target_verified"] is False
    assert result["parameters"] == "-b 10000"


def test_sysroot_usr_suffix():
    with TemporaryDirectory() as directory:
        binary, sysroot = _setup(Path(directory))
        usr = sysroot / "usr"
        usr.mkdir()
        with patch(
            "app.services.toolchain_manager.qemu_smoke_test.shutil.which",
            return_value="/usr/bin/qemu-arm",
        ):
            result = plan_qemu_smoke_test(
                binary, usr, "arm-linux-", enabled=True
            )
    assert result["sysroot"] == str(sysroot.resolve())


@pytest.mark.parametrize("timeout", [0, -1, 301, True, 2.5, "5"])
def test_invalid_timeout(timeout):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        with pytest.raises(ValueError):
            plan_qemu_smoke_test(
                root / "oscam",
                root,
                "arm-linux-",
                timeout=timeout,
            )


def test_never_executes_qemu():
    with TemporaryDirectory() as directory:
        binary, sysroot = _setup(Path(directory))
        with (
            patch(
                "app.services.toolchain_manager.qemu_smoke_test.shutil.which",
                return_value="/usr/bin/qemu-arm",
            ),
            patch(
                "subprocess.run",
                side_effect=AssertionError("Execution forbidden"),
            ),
            patch(
                "subprocess.Popen",
                side_effect=AssertionError("Execution forbidden"),
            ),
        ):
            result = plan_qemu_smoke_test(
                binary, sysroot, "arm-linux-", enabled=True
            )

    assert result["status"] == "ready_for_manual_review"
    assert result["execution_allowed"] is False

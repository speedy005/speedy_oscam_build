"""Tests for the passive published-binary QEMU adapter."""

from pathlib import Path
from unittest.mock import patch

import pytest

from app.services.build_engine.qemu_diagnostics import (
    plan_published_binary_qemu_test,
)


MODULE = "app.services.build_engine.qemu_diagnostics"


def _catalog(*, sysroot="sysroot", compiler="arm-linux-"):
    return [{
        "id": "test_arm",
        "sysroot": sysroot,
        "compiler": compiler,
    }]


def test_disabled_by_default(tmp_path):
    with (
        patch(f"{MODULE}.list_toolchains", return_value=_catalog()),
        patch(f"{MODULE}.TOOLCHAIN_DIR", tmp_path / "toolchains"),
        patch(f"{MODULE}.ARTIFACT_DIR", tmp_path / "artifacts"),
    ):
        result = plan_published_binary_qemu_test(
            "test_arm", "oscam-test"
        )

    assert result["status"] == "disabled"
    assert result["execution_allowed"] is False
    assert result["toolchain_id"] == "test_arm"
    assert result["binary_name"] == "oscam-test"


def test_passes_catalog_paths_to_planner(tmp_path):
    expected = {
        "status": "ready_for_manual_review",
        "execution_allowed": False,
    }

    with (
        patch(f"{MODULE}.list_toolchains", return_value=_catalog()),
        patch(f"{MODULE}.TOOLCHAIN_DIR", tmp_path / "toolchains"),
        patch(f"{MODULE}.ARTIFACT_DIR", tmp_path / "artifacts"),
        patch(
            f"{MODULE}.plan_qemu_smoke_test",
            return_value=expected.copy(),
        ) as planner,
    ):
        result = plan_published_binary_qemu_test(
            "test_arm",
            "oscam-test",
            enabled=True,
            timeout=9,
            expected_output="Server running",
            parameters="-b 10000",
        )

    planner.assert_called_once_with(
        tmp_path / "artifacts" / "oscam-test",
        tmp_path / "toolchains" / "test_arm" / "sysroot",
        "arm-linux-",
        enabled=True,
        timeout=9,
        expected_output="Server running",
        parameters="-b 10000",
    )
    assert result["toolchain_id"] == "test_arm"
    assert result["binary_name"] == "oscam-test"
    assert result["execution_allowed"] is False


@pytest.mark.parametrize(
    "toolchain_id",
    ["", "../escape", ".", "..", "test/arm", "test arm", None],
)
def test_rejects_invalid_toolchain_id(toolchain_id):
    with patch(
        f"{MODULE}.list_toolchains",
        side_effect=AssertionError("Catalog must not be read"),
    ):
        with pytest.raises(ValueError):
            plan_published_binary_qemu_test(
                toolchain_id, "oscam-test"
            )


@pytest.mark.parametrize(
    "binary_name",
    ["", "../oscam-test", "oscam", "other-test", "oscam test", None],
)
def test_rejects_invalid_binary_name(binary_name):
    with patch(
        f"{MODULE}.list_toolchains",
        side_effect=AssertionError("Catalog must not be read"),
    ):
        with pytest.raises(ValueError):
            plan_published_binary_qemu_test(
                "test_arm", binary_name
            )


def test_unknown_toolchain():
    with patch(f"{MODULE}.list_toolchains", return_value=[]):
        with pytest.raises(ValueError, match="Unbekannte Toolchain"):
            plan_published_binary_qemu_test(
                "test_arm", "oscam-test"
            )


@pytest.mark.parametrize(
    "sysroot",
    ["", "../outside", "/tmp/outside", "sysroot/../../outside",
     "sysroot with spaces"],
)
def test_rejects_invalid_sysroot(sysroot):
    with patch(
        f"{MODULE}.list_toolchains",
        return_value=_catalog(sysroot=sysroot),
    ):
        with pytest.raises(ValueError, match="Sysroot"):
            plan_published_binary_qemu_test(
                "test_arm", "oscam-test"
            )


def test_no_qemu_or_compiler_execution(tmp_path):
    with (
        patch(f"{MODULE}.list_toolchains", return_value=_catalog()),
        patch(f"{MODULE}.TOOLCHAIN_DIR", tmp_path / "toolchains"),
        patch(f"{MODULE}.ARTIFACT_DIR", tmp_path / "artifacts"),
        patch(
            "subprocess.run",
            side_effect=AssertionError("Execution forbidden"),
        ),
        patch(
            "subprocess.Popen",
            side_effect=AssertionError("Execution forbidden"),
        ),
    ):
        result = plan_published_binary_qemu_test(
            "test_arm", "oscam-test", enabled=True
        )

    assert result["execution_allowed"] is False
    assert result["reason"] == "binary_missing"

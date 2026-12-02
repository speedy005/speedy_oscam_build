"""Offline regression tests for downloader rollback handling."""

import ast
import os
import shutil
import socket
import subprocess

from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def block_external_operations(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("External operation forbidden.")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(os, "system", blocked)


@pytest.fixture
def rollback_code():
    module = (
        Path(__file__).resolve().parents[1]
        / "app/services/toolchain_manager/installer.py"
    )

    tree = ast.parse(module.read_text(encoding="utf-8"))

    handlers = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.ExceptHandler)
        and isinstance(node.type, ast.Name)
        and node.type.id == "BaseException"
        and "old_installation_moved" in ast.unparse(node)
    ]

    assert len(handlers) == 1

    simulation = ast.parse(
        "try:\n"
        "    raise simulated_error\n"
        "except BaseException:\n"
        "    pass\n"
    )

    simulation.body[0].handlers = handlers

    ast.fix_missing_locations(simulation)

    return compile(
        simulation,
        "<downloader-rollback-regression>",
        "exec",
    )


@pytest.mark.parametrize(
    "mode",
    [
        "restore_success",
        "occupied",
        "symlink",
        "restore_failure",
        "keyboard_interrupt",
        "missing_backup",
    ],
)
def test_downloader_rollback(
    tmp_path,
    rollback_code,
    mode,
):
    work = tmp_path / "work"
    work.mkdir()

    backup = work / "previous-installation"
    target = tmp_path / "toolchain"

    if mode != "missing_backup":
        backup.mkdir()
        (backup / "original.txt").write_text(
            "original",
            encoding="utf-8",
        )

    if mode == "occupied":
        target.mkdir()
        (target / "foreign.txt").write_text(
            "foreign",
            encoding="utf-8",
        )

    if mode == "symlink":
        target.symlink_to(tmp_path / "missing")

    def simulated_replace(src, dst):
        if mode == "restore_failure":
            raise OSError("Simulated restore failure.")

        os.replace(src, dst)

    error = (
        KeyboardInterrupt()
        if mode == "keyboard_interrupt"
        else OSError("Simulated activation failure.")
    )

    scope = {
        "backup": backup,
        "target": target,
        "old_installation_moved": True,
        "preserve_work_dir": False,
        "simulated_error": error,
        "os": SimpleNamespace(
            replace=simulated_replace,
        ),
    }

    expected_error = (
        KeyboardInterrupt
        if mode == "keyboard_interrupt"
        else OSError
        if mode == "restore_success"
        else RuntimeError
    )

    with pytest.raises(expected_error):
        exec(rollback_code, scope)

    if not scope["preserve_work_dir"]:
        shutil.rmtree(work)

    if mode in (
        "restore_success",
        "keyboard_interrupt",
    ):
        assert not work.exists()
        assert (
            target / "original.txt"
        ).read_text() == "original"

    elif mode == "missing_backup":
        assert work.is_dir()
        assert not target.exists()
        assert scope["preserve_work_dir"] is True

    else:
        assert (
            backup / "original.txt"
        ).read_text() == "original"

        assert scope["preserve_work_dir"] is True

    if mode == "occupied":
        assert (
            target / "foreign.txt"
        ).read_text() == "foreign"

    if mode == "symlink":
        assert target.is_symlink()

from pathlib import Path
import os

import pytest

from installer import backup_inventory as module

from installer.backup_inventory import (
    BackupInventoryError,
    inspect_backup_inventory,
)


@pytest.fixture
def roots(tmp_path):
    program = tmp_path / "speedy_oscam_build"
    runtime = tmp_path / "speedy-oscam-build"

    program.mkdir(mode=0o700)
    runtime.mkdir(mode=0o700)

    return program, runtime


def write_file(root, relative, content=b"fixture"):
    path = root / relative
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    path.write_bytes(content)
    return path


def inventory_paths(result):
    return {
        (entry.scope, entry.relative_path)
        for entry in result.entries
    }


def test_empty_inventory(roots):
    result = inspect_backup_inventory(*roots)

    assert result.entries == ()
    assert result.total_bytes == 0
    assert result.file_count == 0
    assert result.directory_count == 0
    assert result.symlink_count == 0


@pytest.mark.parametrize(
    "relative",
    [
        "app/main.py",
        "app/frontend/index.html",
        "app/frontend/images/speedy_oscam_build.png",
        "installer/install.py",
        "updater/update.py",
        "VERSION",
        "CHANGELOG.md",
        "requirements.txt",
        "requirements.lock",
        "start.sh",
        "install.sh",
        "backups/config.json",
    ],
)
def test_program_files_included(roots, relative):
    program, _ = roots
    write_file(program, relative)

    result = inspect_backup_inventory(*roots)

    assert (
        "program", relative
    ) in inventory_paths(result)


@pytest.mark.parametrize(
    "relative",
    [
        "sources/oscam/source.c",
        "toolchains/compiler",
        "libraries/libexample.a",
        "profiles/default.json",
        "patches/example.patch",
        "source-config/oscamsource.url",
        "backups/config.json",
        "backups/history/config.json",
        "support/binaries/oscam",
        "logs/build.log",
        "workspaces/build-info.json",
        "settings.json",
        "custom-data/example.txt",
    ],
)
def test_runtime_files_included(roots, relative):
    _, runtime = roots
    write_file(runtime, relative)

    result = inspect_backup_inventory(*roots)

    assert (
        "runtime", relative
    ) in inventory_paths(result)


@pytest.mark.parametrize(
    "relative,excluded",
    [
        (".venv/bin/python", ".venv"),
        (".git/config", ".git"),
        (".pytest_cache/data", ".pytest_cache"),
        (".mypy_cache/data", ".mypy_cache"),
        (".ruff_cache/data", ".ruff_cache"),
        ("app/__pycache__/main.pyc", "app/__pycache__"),
        ("app/main.pyc", "app/main.pyc"),
        ("app/main.pyo", "app/main.pyo"),
        ("OSCam_Test_Tests.txt", "OSCam_Test_Tests.txt"),
        (
            "full-backup-archives/archive.tar.gz",
            "full-backup-archives",
        ),
    ],
)
def test_program_exclusions(
    roots, relative, excluded
):
    program, _ = roots
    write_file(program, relative)

    result = inspect_backup_inventory(*roots)

    assert (
        "program", relative
    ) not in inventory_paths(result)

    assert f"program/{excluded}" in result.excluded


@pytest.mark.parametrize(
    "relative,excluded",
    [
        (
            ".speedy-build-station.lock",
            ".speedy-build-station.lock",
        ),
        (
            ".speedy-runtime-state",
            ".speedy-runtime-state",
        ),
        (
            "full-backup-archives/archive.tar.gz",
            "full-backup-archives",
        ),
        (
            "sources/__pycache__/example.pyc",
            "sources/__pycache__",
        ),
    ],
)
def test_runtime_exclusions(
    roots, relative, excluded
):
    _, runtime = roots
    write_file(runtime, relative)

    result = inspect_backup_inventory(*roots)

    assert (
        "runtime", relative
    ) not in inventory_paths(result)

    assert f"runtime/{excluded}" in result.excluded


def test_configuration_backups_preserved(roots):
    program, runtime = roots

    write_file(program, "backups/config.json")
    write_file(runtime, "backups/settings.json")
    write_file(runtime, "backups/config.tar.gz")

    result = inspect_backup_inventory(*roots)
    paths = inventory_paths(result)

    assert (
        "program", "backups/config.json"
    ) in paths

    assert (
        "runtime", "backups/settings.json"
    ) in paths

    assert (
        "runtime", "backups/config.tar.gz"
    ) in paths


def test_source_git_metadata_preserved(roots):
    _, runtime = roots

    write_file(
        runtime,
        "sources/oscam/.git/config",
    )

    result = inspect_backup_inventory(*roots)

    assert (
        "runtime",
        "sources/oscam/.git/config",
    ) in inventory_paths(result)


def test_counts_and_sizes(roots):
    program, runtime = roots

    write_file(program, "app/main.py", b"12345")
    write_file(runtime, "logs/build.log", b"123")
    write_file(runtime, "empty.txt", b"")

    result = inspect_backup_inventory(*roots)

    assert result.total_bytes == 8
    assert result.file_count == 3
    assert result.directory_count == 2


def test_executable_permissions_preserved(roots):
    program, _ = roots

    path = write_file(program, "start.sh")
    path.chmod(0o755)

    result = inspect_backup_inventory(*roots)

    entry = next(
        item for item in result.entries
        if item.relative_path == "start.sh"
    )

    assert entry.mode == 0o755


def test_empty_directory_included(roots):
    _, runtime = roots
    (runtime / "empty").mkdir()

    result = inspect_backup_inventory(*roots)

    assert result.directory_count == 1

    assert (
        "runtime", "empty"
    ) in inventory_paths(result)


def test_internal_symlink_preserved(roots):
    _, runtime = roots

    write_file(runtime, "toolchains/compiler")

    (runtime / "toolchains/alias").symlink_to(
        "compiler"
    )

    result = inspect_backup_inventory(*roots)

    entry = next(
        item for item in result.entries
        if item.relative_path == "toolchains/alias"
    )

    assert entry.kind == "symlink"
    assert entry.link_target == "compiler"
    assert result.symlink_count == 1
    assert result.file_count == 1


def test_directory_symlink_not_traversed(roots):
    _, runtime = roots

    write_file(runtime, "sources/example.c")

    (runtime / "alias").symlink_to(
        "sources",
        target_is_directory=True,
    )

    result = inspect_backup_inventory(*roots)

    assert result.file_count == 1
    assert result.symlink_count == 1

    assert (
        "runtime", "alias/example.c"
    ) not in inventory_paths(result)


def test_external_symlink_rejected(
    roots, tmp_path
):
    _, runtime = roots

    external = tmp_path / "external"
    external.write_bytes(b"preserve")

    (runtime / "external").symlink_to(
        "../external"
    )

    with pytest.raises(BackupInventoryError):
        inspect_backup_inventory(*roots)

    assert external.read_bytes() == b"preserve"


def test_absolute_symlink_rejected(roots):
    _, runtime = roots

    target = write_file(runtime, "target")

    (runtime / "alias").symlink_to(target)

    with pytest.raises(BackupInventoryError):
        inspect_backup_inventory(*roots)


def test_fifo_rejected(roots):
    _, runtime = roots

    os.mkfifo(runtime / "unexpected")

    with pytest.raises(BackupInventoryError):
        inspect_backup_inventory(*roots)


def test_overlapping_roots_rejected(roots):
    program, _ = roots

    with pytest.raises(BackupInventoryError):
        inspect_backup_inventory(program, program)


def test_nested_roots_rejected(roots):
    program, _ = roots

    nested = program / "runtime"
    nested.mkdir()

    with pytest.raises(BackupInventoryError):
        inspect_backup_inventory(program, nested)


@pytest.mark.parametrize("index", [0, 1])
def test_missing_root_rejected(
    roots, tmp_path, index
):
    arguments = list(roots)
    missing = tmp_path / "missing"
    arguments[index] = missing

    with pytest.raises(BackupInventoryError):
        inspect_backup_inventory(*arguments)

    assert not missing.exists()


@pytest.mark.parametrize("index", [0, 1])
def test_symlink_root_rejected(
    roots, tmp_path, index
):
    alias = tmp_path / "alias"

    alias.symlink_to(
        roots[index],
        target_is_directory=True,
    )

    arguments = list(roots)
    arguments[index] = alias

    with pytest.raises(BackupInventoryError):
        inspect_backup_inventory(*arguments)


def test_relative_root_rejected(roots):
    _, runtime = roots

    with pytest.raises(BackupInventoryError):
        inspect_backup_inventory(
            Path("relative"),
            runtime,
        )


def test_deterministic_inventory(roots):
    program, runtime = roots

    write_file(program, "z.txt")
    write_file(program, "a.txt")
    write_file(runtime, "example.txt")

    first = inspect_backup_inventory(*roots)
    second = inspect_backup_inventory(*roots)

    assert first == second


def test_entry_limit(roots, monkeypatch):
    program, _ = roots

    write_file(program, "one")
    write_file(program, "two")

    monkeypatch.setattr(
        module,
        "MAX_BACKUP_ENTRIES",
        1,
    )

    with pytest.raises(BackupInventoryError):
        inspect_backup_inventory(*roots)


def test_depth_limit(roots, monkeypatch):
    _, runtime = roots

    write_file(runtime, "a/b/c/example.txt")

    monkeypatch.setattr(
        module,
        "MAX_BACKUP_DEPTH",
        2,
    )

    with pytest.raises(BackupInventoryError):
        inspect_backup_inventory(*roots)


@pytest.mark.parametrize(
    "name",
    ["bad\nname", "bad\tname", "bad\\name"],
)
def test_unsafe_names_rejected(roots, name):
    _, runtime = roots
    write_file(runtime, name)

    with pytest.raises(BackupInventoryError):
        inspect_backup_inventory(*roots)


def test_unicode_names_preserved(roots):
    _, runtime = roots

    write_file(
        runtime,
        "profiles/Übersicht.json",
    )

    result = inspect_backup_inventory(*roots)

    assert (
        "runtime",
        "profiles/Übersicht.json",
    ) in inventory_paths(result)


def test_inventory_does_not_modify_files(roots):
    program, runtime = roots

    first = write_file(program, "VERSION", b"1.0.0")
    second = write_file(runtime, "settings.json")

    before = {
        path: (
            path.read_bytes(),
            path.stat().st_mtime_ns,
            path.stat().st_ino,
        )
        for path in (first, second)
    }

    inspect_backup_inventory(*roots)

    for path, expected in before.items():
        assert (
            path.read_bytes(),
            path.stat().st_mtime_ns,
            path.stat().st_ino,
        ) == expected


def test_authorizations_disabled(roots):
    result = inspect_backup_inventory(*roots)

    assert result.inventory_only is True
    assert result.content_hashes_verified is False
    assert result.runtime_lock_verified is False
    assert result.backup_created is False
    assert result.restore_authorized is False
    assert result.network_authorized is False


def test_no_execution_or_network(roots, monkeypatch):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    inspect_backup_inventory(*roots)

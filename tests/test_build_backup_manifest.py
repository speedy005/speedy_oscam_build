from pathlib import Path
from dataclasses import replace
import hashlib
import json
import os

import pytest

from installer import backup_manifest as module

from installer.backup_inventory import (
    inspect_backup_inventory,
)

from installer.backup_manifest import (
    BackupManifestError,
    prepare_backup_manifest,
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


def get_entry(result, scope, relative):
    return next(
        entry
        for entry in result.entries
        if entry.scope == scope
        and entry.relative_path == relative
    )


def test_empty_manifest(roots):
    result = prepare_backup_manifest(*roots)

    assert result.entries == ()
    assert result.file_count == 0
    assert result.total_bytes == 0


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"example",
        b"\x00\x01\xff",
        b"x" * 131072,
        b"x" * 131073,
        b"x" * 524288,
    ],
)
def test_file_sha256(roots, content):
    program, _ = roots

    write_file(
        program,
        "app/example.bin",
        content,
    )

    result = prepare_backup_manifest(*roots)

    entry = get_entry(
        result,
        "program",
        "app/example.bin",
    )

    assert entry.sha256 == (
        hashlib.sha256(content).hexdigest()
    )

    assert entry.size == len(content)
    assert result.total_bytes == len(content)


def test_runtime_sha256(roots):
    _, runtime = roots

    write_file(
        runtime,
        "support/binaries/oscam",
        b"binary fixture",
    )

    result = prepare_backup_manifest(*roots)

    entry = get_entry(
        result,
        "runtime",
        "support/binaries/oscam",
    )

    assert entry.sha256 == hashlib.sha256(
        b"binary fixture"
    ).hexdigest()


def test_manifest_sha256(roots):
    result = prepare_backup_manifest(*roots)

    assert result.sha256 == hashlib.sha256(
        result.document
    ).hexdigest()


def test_manifest_schema(roots):
    result = prepare_backup_manifest(*roots)

    payload = json.loads(result.document)

    assert payload["schema"] == 1

    assert payload["format"] == (
        "speedy-oscam-build-backup"
    )

    assert payload["hash_algorithm"] == "sha256"


def test_manifest_deterministic(roots):
    program, runtime = roots

    write_file(program, "VERSION", b"1.0.0")
    write_file(runtime, "settings.json")

    first = prepare_backup_manifest(*roots)
    second = prepare_backup_manifest(*roots)

    assert first == second
    assert first.document == second.document


def test_manifest_canonical_json(roots):
    result = prepare_backup_manifest(*roots)

    expected = (
        json.dumps(
            json.loads(result.document),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        + b"\n"
    )

    assert result.document == expected


def test_content_change_changes_manifest(roots):
    program, _ = roots

    path = write_file(
        program,
        "example",
        b"first",
    )

    first = prepare_backup_manifest(*roots)

    path.write_bytes(b"other")

    second = prepare_backup_manifest(*roots)

    assert first.sha256 != second.sha256


def test_permission_change_changes_manifest(roots):
    program, _ = roots

    path = write_file(program, "start.sh")
    path.chmod(0o644)

    first = prepare_backup_manifest(*roots)

    path.chmod(0o755)

    second = prepare_backup_manifest(*roots)

    assert first.sha256 != second.sha256


def test_executable_permissions_recorded(roots):
    program, _ = roots

    path = write_file(program, "start.sh")
    path.chmod(0o755)

    result = prepare_backup_manifest(*roots)

    assert get_entry(
        result, "program", "start.sh"
    ).mode == 0o755


def test_directory_has_no_file_hash(roots):
    _, runtime = roots

    (runtime / "empty").mkdir()

    result = prepare_backup_manifest(*roots)

    entry = get_entry(
        result, "runtime", "empty"
    )

    assert entry.kind == "directory"
    assert entry.sha256 is None


def test_symlink_recorded_without_following(roots):
    _, runtime = roots

    write_file(runtime, "compiler")

    (runtime / "alias").symlink_to("compiler")

    result = prepare_backup_manifest(*roots)

    entry = get_entry(
        result, "runtime", "alias"
    )

    assert entry.kind == "symlink"
    assert entry.link_target == "compiler"
    assert entry.sha256 is None
    assert result.file_count == 1


def test_excluded_files_not_hashed(roots):
    program, runtime = roots

    write_file(program, ".venv/bin/python")
    write_file(runtime, ".speedy-runtime-state")

    result = prepare_backup_manifest(*roots)

    assert result.file_count == 0
    assert "program/.venv" in result.excluded

    assert (
        "runtime/.speedy-runtime-state"
        in result.excluded
    )


def test_configuration_backups_hashed(roots):
    _, runtime = roots

    write_file(
        runtime,
        "backups/config.tar.gz",
        b"configuration backup",
    )

    result = prepare_backup_manifest(*roots)

    entry = get_entry(
        result,
        "runtime",
        "backups/config.tar.gz",
    )

    assert entry.sha256 == hashlib.sha256(
        b"configuration backup"
    ).hexdigest()


def test_manifest_contains_no_absolute_roots(roots):
    result = prepare_backup_manifest(*roots)

    for root in roots:
        assert str(root).encode() not in (
            result.document
        )


def test_unicode_path_preserved(roots):
    _, runtime = roots

    relative = "profiles/Übersicht.json"

    write_file(runtime, relative)

    result = prepare_backup_manifest(*roots)

    assert any(
        entry["path"] == relative
        for entry in json.loads(
            result.document
        )["entries"]
    )


def test_progress_reporting(roots):
    program, runtime = roots

    write_file(program, "VERSION")
    write_file(runtime, "settings.json")

    events = []

    prepare_backup_manifest(
        *roots,
        progress=lambda *event: events.append(event),
    )

    assert events == [
        ("backup_hashing", 0, 2),
        ("backup_hashing", 1, 2),
        ("backup_hashing", 2, 2),
        ("backup_inventory_verification", 0, 1),
        ("backup_inventory_verification", 1, 1),
    ]


@pytest.mark.parametrize(
    "callback",
    [True, 1, "invalid", [], {}],
)
def test_invalid_progress_callback(roots, callback):
    with pytest.raises(BackupManifestError):
        prepare_backup_manifest(
            *roots,
            progress=callback,
        )


@pytest.mark.parametrize(
    "action",
    [
        "modify",
        "delete",
        "replace",
        "chmod",
        "add",
    ],
)
def test_inventory_change_rejected(roots, action):
    program, _ = roots

    path = write_file(program, "example")

    def progress(stage, completed, total):
        if stage != "backup_hashing" or completed != 1:
            return

        if action == "modify":
            path.write_bytes(b"changed")

        elif action == "delete":
            path.unlink()

        elif action == "replace":
            path.unlink()
            path.write_bytes(b"fixture")

        elif action == "chmod":
            path.chmod(0o700)

        elif action == "add":
            write_file(program, "new-file")

    with pytest.raises(BackupManifestError):
        prepare_backup_manifest(
            *roots,
            progress=progress,
        )


def test_final_callback_change_rejected(roots):
    program, _ = roots

    path = write_file(program, "example")

    def progress(stage, completed, total):
        if (
            stage == "backup_inventory_verification"
            and completed == 1
        ):
            path.write_bytes(b"changed")

    with pytest.raises(BackupManifestError):
        prepare_backup_manifest(
            *roots,
            progress=progress,
        )


def test_file_replacement_before_hashing(roots):
    program, _ = roots

    path = write_file(program, "example")

    inventory = inspect_backup_inventory(*roots)
    entry = inventory.entries[0]

    path.unlink()
    path.write_bytes(b"replacement")

    with pytest.raises(BackupManifestError):
        module._hash_file(program, entry)


def test_file_symlink_replacement_rejected(roots):
    program, runtime = roots

    path = write_file(program, "example")
    external = write_file(runtime, "external")

    inventory = inspect_backup_inventory(*roots)

    entry = next(
        item for item in inventory.entries
        if item.scope == "program"
    )

    path.unlink()
    path.symlink_to(external)

    with pytest.raises(
        (BackupManifestError, OSError)
    ):
        module._hash_file(program, entry)

    assert external.read_bytes() == b"fixture"


def test_parent_symlink_replacement_rejected(roots):
    program, runtime = roots

    write_file(program, "nested/example")
    write_file(runtime, "example")

    inventory = inspect_backup_inventory(*roots)

    entry = next(
        item for item in inventory.entries
        if item.relative_path == "nested/example"
    )

    (program / "nested").rename(
        program / "original"
    )

    (program / "nested").symlink_to(
        runtime,
        target_is_directory=True,
    )

    with pytest.raises(
        (BackupManifestError, OSError)
    ):
        module._hash_file(program, entry)


@pytest.mark.parametrize(
    "relative",
    [
        "../external",
        "/absolute",
        "nested/../example",
        "nested//example",
        "nested\\example",
        "",
        "./example",
    ],
)
def test_unsafe_relative_path(roots, relative):
    program, _ = roots

    write_file(program, "example")

    entry = inspect_backup_inventory(
        *roots
    ).entries[0]

    entry = replace(
        entry,
        relative_path=relative,
    )

    with pytest.raises(BackupManifestError):
        module._hash_file(program, entry)


def test_file_growth_during_read(roots, monkeypatch):
    program, _ = roots

    path = write_file(
        program,
        "example",
        b"x" * 100,
    )

    entry = inspect_backup_inventory(
        *roots
    ).entries[0]

    original = os.read
    changed = False

    def read(descriptor, count):
        nonlocal changed

        chunk = original(descriptor, count)

        if not changed:
            changed = True

            with path.open("ab") as stream:
                stream.write(b"additional")

        return chunk

    monkeypatch.setattr(module.os, "read", read)

    with pytest.raises(BackupManifestError):
        module._hash_file(program, entry)


def test_file_shrink_during_read(roots, monkeypatch):
    program, _ = roots

    path = write_file(
        program,
        "example",
        b"x" * 100,
    )

    entry = inspect_backup_inventory(
        *roots
    ).entries[0]

    original = os.read
    changed = False

    def read(descriptor, count):
        nonlocal changed

        chunk = original(descriptor, count)

        if not changed:
            changed = True
            path.write_bytes(b"x")

        return chunk

    monkeypatch.setattr(module.os, "read", read)

    with pytest.raises(BackupManifestError):
        module._hash_file(program, entry)


def test_manifest_size_limit(roots, monkeypatch):
    monkeypatch.setattr(
        module,
        "MAX_MANIFEST_BYTES",
        1,
    )

    with pytest.raises(BackupManifestError):
        prepare_backup_manifest(*roots)


def test_missing_root_rejected(roots, tmp_path):
    _, runtime = roots

    with pytest.raises(BackupManifestError):
        prepare_backup_manifest(
            tmp_path / "missing",
            runtime,
        )


def test_overlapping_roots_rejected(roots):
    program, _ = roots

    with pytest.raises(BackupManifestError):
        prepare_backup_manifest(
            program,
            program,
        )


def test_manifest_does_not_create_files(roots):
    program, runtime = roots

    write_file(program, "VERSION")
    write_file(runtime, "settings.json")

    before = inspect_backup_inventory(*roots)

    prepare_backup_manifest(*roots)

    assert inspect_backup_inventory(
        *roots
    ) == before


def test_authorizations_disabled(roots):
    result = prepare_backup_manifest(*roots)

    assert result.content_hashes_verified is True
    assert result.inventory_revalidated is True
    assert result.runtime_lock_verified is False
    assert result.archive_verified is False
    assert result.authenticity_verified is False
    assert result.backup_created is False
    assert result.restore_authorized is False
    assert result.network_authorized is False


def test_no_execution_or_network(roots, monkeypatch):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail(
            "Execution or network prohibited."
        )

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    prepare_backup_manifest(*roots)

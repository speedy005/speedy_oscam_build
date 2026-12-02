"""Offline tests for persistent configuration recovery."""

import json

import pytest

from app.services.build_engine import (
    config_recovery_storage as recovery,
)

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)


BUILD_ID = "a" * 32


@pytest.fixture
def record():
    return recovery.make_recovery_record(
        BUILD_ID,
        backup_id="b" * 64,
        original_sha256="c" * 64,
        rules_sha256="d" * 64,
        recipe_sha256="e" * 64,
        candidate_sha256="f" * 64,
    )


def test_missing_directory(tmp_path):
    status = recovery.recovery_status(
        tmp_path / "recovery", BUILD_ID
    )

    assert status["status"] == "clear"
    assert status["recovery_required"] is False


def test_missing_record(tmp_path):
    status = recovery.recovery_status(
        tmp_path, BUILD_ID
    )

    assert status["recovery_required"] is False


def test_save_and_load(tmp_path, record):
    root = tmp_path / "recovery"

    assert recovery.save_recovery_record(
        root, record
    ) == record

    assert recovery.load_recovery_record(
        root, BUILD_ID
    ) == record


def test_pending_status(tmp_path, record):
    recovery.save_recovery_record(tmp_path, record)

    status = recovery.recovery_status(
        tmp_path, BUILD_ID
    )

    assert status["status"] == "pending"
    assert status["recovery_required"] is True
    assert status["record"] == record


def test_pending_blocks_operation(tmp_path, record):
    recovery.save_recovery_record(tmp_path, record)

    with pytest.raises(ConfigEditorError):
        recovery.require_recovery_clear(
            tmp_path, BUILD_ID
        )


def test_clear_allows_operation(tmp_path):
    result = recovery.require_recovery_clear(
        tmp_path, BUILD_ID
    )

    assert result["recovery_required"] is False


def test_existing_record_not_overwritten(
    tmp_path, record
):
    recovery.save_recovery_record(tmp_path, record)

    changed = {
        **record,
        "backup_id": "1" * 64,
    }

    with pytest.raises(FileExistsError):
        recovery.save_recovery_record(
            tmp_path, changed
        )

    assert recovery.load_recovery_record(
        tmp_path, BUILD_ID
    ) == record


def test_other_build_isolated(tmp_path, record):
    recovery.save_recovery_record(tmp_path, record)

    status = recovery.recovery_status(
        tmp_path, "1" * 32
    )

    assert status["recovery_required"] is False


@pytest.mark.parametrize("field", [
    "backup_id",
    "original_sha256",
    "rules_sha256",
    "recipe_sha256",
    "candidate_sha256",
])
def test_invalid_checksum(record, field):
    with pytest.raises(ConfigEditorError):
        recovery.validate_recovery_record({
            **record,
            field: "invalid",
        })


@pytest.mark.parametrize("value", [
    "",
    "../recovery",
    "a" * 31,
    "A" * 32,
    None,
])
def test_invalid_build_id(tmp_path, value):
    with pytest.raises(ConfigEditorError):
        recovery.recovery_status(tmp_path, value)


def test_unknown_field(record):
    with pytest.raises(ConfigEditorError):
        recovery.validate_recovery_record({
            **record,
            "workspace_path": "/tmp",
        })


def test_invalid_schema(record):
    with pytest.raises(ConfigEditorError):
        recovery.validate_recovery_record({
            **record,
            "schema_version": True,
        })


def test_invalid_recovery_state(record):
    with pytest.raises(ConfigEditorError):
        recovery.validate_recovery_record({
            **record,
            "recovery_required": False,
        })


def test_unchanged_candidate(record):
    with pytest.raises(ConfigEditorError):
        recovery.validate_recovery_record({
            **record,
            "candidate_sha256":
                record["original_sha256"],
        })


@pytest.mark.parametrize("content", [
    "",
    "corrupt",
    "{}",
    "[]",
    '{"schema_version":1,"schema_version":1}',
    "x" * 8193,
])
def test_corrupt_record_blocks(tmp_path, content):
    path = tmp_path / f"{BUILD_ID}.json"
    path.write_text(content)

    status = recovery.recovery_status(
        tmp_path, BUILD_ID
    )

    assert status["status"] == "unavailable"
    assert status["recovery_required"] is True


def test_wrong_build_identity(tmp_path, record):
    path = tmp_path / f"{BUILD_ID}.json"

    path.write_text(json.dumps({
        **record,
        "build_id": "1" * 32,
    }))

    assert recovery.recovery_status(
        tmp_path, BUILD_ID
    )["recovery_required"] is True


def test_symlink_record(tmp_path, record):
    target = tmp_path / "target.json"
    target.write_text(json.dumps(record))

    path = tmp_path / f"{BUILD_ID}.json"
    path.symlink_to(target)

    assert recovery.recovery_status(
        tmp_path, BUILD_ID
    )["recovery_required"] is True


def test_hardlink_record(tmp_path, record):
    target = tmp_path / "target.json"
    target.write_text(json.dumps(record))

    path = tmp_path / f"{BUILD_ID}.json"
    path.hardlink_to(target)

    assert recovery.recovery_status(
        tmp_path, BUILD_ID
    )["recovery_required"] is True


def test_symlink_directory(tmp_path):
    target = tmp_path / "target"
    target.mkdir()

    link = tmp_path / "recovery"
    link.symlink_to(target, target_is_directory=True)

    assert recovery.recovery_status(
        link, BUILD_ID
    )["recovery_required"] is True


def test_failed_sync_keeps_marker(
    tmp_path, record, monkeypatch
):
    def fail(*args):
        raise OSError("Simulated sync failure")

    monkeypatch.setattr(recovery.os, "fsync", fail)

    with pytest.raises(OSError):
        recovery.save_recovery_record(
            tmp_path, record
        )

    assert recovery.recovery_status(
        tmp_path, BUILD_ID
    )["recovery_required"] is True


def test_status_does_not_create_directory(tmp_path):
    root = tmp_path / "recovery"

    recovery.recovery_status(root, BUILD_ID)

    assert not root.exists()

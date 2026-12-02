"""Offline tests for the shared configuration recovery guard."""

import pytest

from app.services.build_engine import (
    config_recovery_guard as guard,
    config_recovery_storage as storage,
)

BUILD_ID = "a" * 32
OTHER_ID = "b" * 32


@pytest.fixture
def environment(tmp_path, monkeypatch):
    monkeypatch.setattr(
        guard.config, "BACKUP_DIR", tmp_path
    )

    root = tmp_path / "configuration" / "recovery"

    record = storage.make_recovery_record(
        BUILD_ID,
        backup_id="b" * 64,
        original_sha256="c" * 64,
        rules_sha256="d" * 64,
        recipe_sha256="e" * 64,
        candidate_sha256="f" * 64,
    )

    return root, record


def test_missing_storage_allows_new_build(environment):
    result = guard.require_build_recovery_clear(BUILD_ID)

    assert result["status"] == "clear"
    assert result["recovery_required"] is False


def test_empty_storage_allows_build(environment):
    root, _ = environment
    root.mkdir(parents=True)

    assert guard.require_build_recovery_clear(
        BUILD_ID
    )["status"] == "clear"


def test_pending_recovery_blocks_build(environment):
    root, record = environment
    storage.save_recovery_record(root, record)

    with pytest.raises(guard.RecoveryOperationBlocked):
        guard.require_build_recovery_clear(BUILD_ID)


def test_pending_record_preserved(environment):
    root, record = environment
    storage.save_recovery_record(root, record)

    with pytest.raises(guard.RecoveryOperationBlocked):
        guard.require_build_recovery_clear(BUILD_ID)

    assert storage.load_recovery_record(
        root, BUILD_ID
    ) == record


def test_other_build_not_blocked(environment):
    root, record = environment
    storage.save_recovery_record(root, record)

    assert guard.require_build_recovery_clear(
        OTHER_ID
    )["status"] == "clear"


def test_corrupt_record_blocks_build(environment):
    root, _ = environment
    root.mkdir(parents=True)

    (root / f"{BUILD_ID}.json").write_text("corrupt")

    with pytest.raises(guard.RecoveryOperationBlocked):
        guard.require_build_recovery_clear(BUILD_ID)


def test_symlink_record_blocks_build(environment):
    root, _ = environment
    root.mkdir(parents=True)

    (root / f"{BUILD_ID}.json").symlink_to(
        root / "missing.json"
    )

    with pytest.raises(guard.RecoveryOperationBlocked):
        guard.require_build_recovery_clear(BUILD_ID)


def test_invalid_storage_blocks_build(environment):
    root, _ = environment
    root.parent.mkdir(parents=True)
    root.write_text("not a directory")

    with pytest.raises(guard.RecoveryOperationBlocked):
        guard.require_build_recovery_clear(BUILD_ID)


def test_completed_recovery_allows_build(environment):
    root, record = environment
    storage.save_recovery_record(root, record)

    storage.complete_recovery_record(
        root,
        record,
        actual_sha256=record["candidate_sha256"],
        actual_rules_sha256=record["rules_sha256"],
        actual_recipe_sha256=record["recipe_sha256"],
    )

    assert guard.require_build_recovery_clear(
        BUILD_ID
    )["status"] == "clear"


@pytest.mark.parametrize("status", [
    {},
    {"status": "pending"},
    {"status": "unavailable"},
    {"status": "unknown"},
    {"status": "clear", "recovery_required": True},
    {"status": "clear", "recovery_required": False},
    {
        "status": "clear",
        "recovery_required": False,
        "build_id": OTHER_ID,
        "record": None,
    },
    {
        "status": "clear",
        "recovery_required": False,
        "build_id": BUILD_ID,
        "record": {},
    },
])
def test_unexpected_status_blocks(monkeypatch, status):
    monkeypatch.setattr(
        guard,
        "inspect_build_recovery",
        lambda build_id: status,
    )

    with pytest.raises(guard.RecoveryOperationBlocked):
        guard.require_build_recovery_clear(BUILD_ID)

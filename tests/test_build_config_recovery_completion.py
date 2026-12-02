"""Offline tests for controlled recovery completion."""

import pytest

from app.services.build_engine import (
    config_recovery_storage as recovery,
)

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)


BUILD_ID = "a" * 32


@pytest.fixture
def environment(tmp_path):
    record = recovery.make_recovery_record(
        BUILD_ID,
        backup_id="b" * 64,
        original_sha256="c" * 64,
        rules_sha256="d" * 64,
        recipe_sha256="e" * 64,
        candidate_sha256="f" * 64,
    )

    recovery.save_recovery_record(tmp_path, record)

    def complete(**overrides):
        kwargs = {
            "actual_sha256": record["candidate_sha256"],
            "actual_rules_sha256": record["rules_sha256"],
            "actual_recipe_sha256": record["recipe_sha256"],
        }

        kwargs.update(overrides)

        return recovery.complete_recovery_record(
            tmp_path,
            record,
            **kwargs,
        )

    return tmp_path, record, complete


def test_candidate_verified(environment):
    root, _, complete = environment

    result = complete()

    assert result["successful"] is True
    assert result["outcome"] == "candidate_verified"
    assert result["recovery_required"] is False
    assert result["workspace_modified"] is False

    assert recovery.recovery_status(
        root, BUILD_ID
    )["status"] == "clear"


def test_original_verified(environment):
    root, record, complete = environment

    result = complete(
        actual_sha256=record["original_sha256"]
    )

    assert result["outcome"] == "original_verified"

    assert recovery.recovery_status(
        root, BUILD_ID
    )["status"] == "clear"


@pytest.mark.parametrize("field", [
    "actual_sha256",
    "actual_rules_sha256",
    "actual_recipe_sha256",
])
def test_unknown_revision_blocks_completion(
    environment, field
):
    root, record, complete = environment

    with pytest.raises(ConfigEditorError):
        complete(**{field: "1" * 64})

    assert recovery.load_recovery_record(
        root, BUILD_ID
    ) == record


@pytest.mark.parametrize("field", [
    "actual_sha256",
    "actual_rules_sha256",
    "actual_recipe_sha256",
])
def test_invalid_checksum(environment, field):
    root, record, complete = environment

    with pytest.raises(ConfigEditorError):
        complete(**{field: "invalid"})

    assert recovery.load_recovery_record(
        root, BUILD_ID
    ) == record


def test_missing_record(environment):
    root, _, complete = environment

    (root / f"{BUILD_ID}.json").unlink()

    with pytest.raises(FileNotFoundError):
        complete()


def test_changed_record(environment):
    root, record, complete = environment

    (root / f"{BUILD_ID}.json").unlink()

    changed = {
        **record,
        "backup_id": "1" * 64,
    }

    recovery.save_recovery_record(root, changed)

    with pytest.raises(ConfigEditorError):
        complete()

    assert recovery.load_recovery_record(
        root, BUILD_ID
    ) == changed


def test_corrupt_record(environment):
    root, _, complete = environment

    path = root / f"{BUILD_ID}.json"
    path.write_text("corrupt")

    with pytest.raises(ConfigEditorError):
        complete()

    assert path.read_text() == "corrupt"


def test_other_build_preserved(environment):
    root, record, complete = environment

    other = {
        **record,
        "build_id": "1" * 32,
    }

    recovery.save_recovery_record(root, other)

    complete()

    assert recovery.load_recovery_record(
        root, other["build_id"]
    ) == other


def test_repeated_completion_rejected(environment):
    _, _, complete = environment

    complete()

    with pytest.raises(FileNotFoundError):
        complete()


def test_unlink_failure_keeps_record(
    environment, monkeypatch
):
    root, record, complete = environment

    def fail(*args, **kwargs):
        raise OSError("Simulated unlink failure")

    monkeypatch.setattr(recovery.os, "unlink", fail)

    with pytest.raises(OSError):
        complete()

    assert recovery.load_recovery_record(
        root, BUILD_ID
    ) == record


def test_sync_failure_recreates_marker(
    environment, monkeypatch
):
    root, _, complete = environment

    original = recovery.os.fsync
    calls = []

    def fail_once(fd):
        calls.append(fd)

        if len(calls) == 1:
            raise OSError("Simulated sync failure")

        return original(fd)

    monkeypatch.setattr(
        recovery.os, "fsync", fail_once
    )

    with pytest.raises(ConfigEditorError):
        complete()

    assert recovery.recovery_status(
        root, BUILD_ID
    )["recovery_required"] is True


def test_disappearing_record_blocks(
    environment, monkeypatch
):
    root, _, _ = environment

    def disappear(*args, **kwargs):
        raise FileNotFoundError("Record disappeared")

    monkeypatch.setattr(
        recovery, "read_record_at", disappear
    )

    status = recovery.recovery_status(
        root, BUILD_ID
    )

    assert status["status"] == "unavailable"
    assert status["recovery_required"] is True


def test_disappearing_directory_blocks(
    environment, monkeypatch
):
    root, _, _ = environment

    def disappear(*args, **kwargs):
        raise FileNotFoundError("Directory disappeared")

    monkeypatch.setattr(
        recovery,
        "verify_backup_directory",
        disappear,
    )

    status = recovery.recovery_status(
        root, BUILD_ID
    )

    assert status["status"] == "unavailable"
    assert status["recovery_required"] is True


def test_missing_record_directory_disappears(
    tmp_path, monkeypatch
):
    def disappear(*args, **kwargs):
        raise FileNotFoundError("Directory disappeared")

    monkeypatch.setattr(
        recovery,
        "verify_backup_directory",
        disappear,
    )

    status = recovery.recovery_status(
        tmp_path, BUILD_ID
    )

    assert status["status"] == "unavailable"
    assert status["recovery_required"] is True

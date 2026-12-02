"""Offline tests for configuration publication safeguards."""

import pytest

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)

from app.services.build_engine.config_backup import (
    digest,
    save_config_backup,
)

from app.services.build_engine.config_publication import (
    verify_publication,
)


BUILD_ID = "a" * 32
HEADER = "//#define WEBIF 1\n"
CANDIDATE = "#define WEBIF 1\n"
SCRIPT = 'addons="WEBIF"\n'


def checksum(text):
    return digest(text.encode("utf-8"))


@pytest.fixture
def prepared(tmp_path):
    root = tmp_path / "backups"

    backup = save_config_backup(
        root,
        BUILD_ID,
        HEADER,
        SCRIPT,
    )

    transaction = {
        "successful": True,
        "build_id": BUILD_ID,
        "mode": "transaction_preview",
        "published": False,
        "workspace_modified": False,
        "rules_complete": True,
        "original_sha256": checksum(HEADER),
        "rules_sha256": checksum(SCRIPT),
        "candidate_sha256": checksum(CANDIDATE),
        "content": CANDIDATE,
        "backup_verified": True,
        "backup": backup,
    }

    return transaction, root


def verify(prepared, **overrides):
    transaction, root = prepared

    arguments = {
        "build_id": BUILD_ID,
        "backup_dir": root,
        "current_content": HEADER,
        "current_script": SCRIPT,
        "expected_candidate_sha256": checksum(CANDIDATE),
    }

    arguments.update(overrides)

    return verify_publication(
        transaction,
        **arguments,
    )


def test_valid_transaction(prepared):
    result = verify(prepared)

    assert result["verified"] is True
    assert result["content"] == CANDIDATE


def test_verification_does_not_publish(prepared):
    result = verify(prepared)

    assert result["published"] is False
    assert result["workspace_modified"] is False


@pytest.mark.parametrize("field,value", [
    ("successful", False),
    ("build_id", "b" * 32),
    ("mode", "unknown"),
    ("published", True),
    ("workspace_modified", True),
    ("rules_complete", False),
    ("rules_complete", None),
    ("rules_complete", 1),
    ("original_sha256", "0" * 64),
    ("rules_sha256", "0" * 64),
    ("candidate_sha256", "0" * 64),
    ("backup_verified", False),
    ("backup", None),
])
def test_invalid_transaction(prepared, field, value):
    transaction, _ = prepared
    transaction[field] = value

    with pytest.raises(ConfigEditorError):
        verify(prepared)


def test_original_changed(prepared):
    with pytest.raises(ConfigEditorError):
        verify(
            prepared,
            current_content=HEADER + "\n",
        )


def test_script_changed(prepared):
    with pytest.raises(ConfigEditorError):
        verify(
            prepared,
            current_script=SCRIPT + "\n",
        )


def test_wrong_approved_candidate(prepared):
    with pytest.raises(ConfigEditorError):
        verify(
            prepared,
            expected_candidate_sha256="0" * 64,
        )


def test_candidate_tampered(prepared):
    transaction, _ = prepared
    transaction["content"] = "modified"

    with pytest.raises(ConfigEditorError):
        verify(prepared)


def test_no_changes(prepared):
    transaction, _ = prepared

    transaction["content"] = HEADER
    transaction["candidate_sha256"] = checksum(HEADER)

    with pytest.raises(ConfigEditorError):
        verify(
            prepared,
            expected_candidate_sha256=checksum(HEADER),
        )


def test_backup_missing(prepared):
    transaction, root = prepared

    backup_id = transaction["backup"]["backup_id"]
    (root / f"{backup_id}.json").unlink()

    with pytest.raises(FileNotFoundError):
        verify(prepared)


def test_backup_corrupted(prepared):
    transaction, root = prepared

    backup_id = transaction["backup"]["backup_id"]
    (root / f"{backup_id}.json").write_text("invalid")

    with pytest.raises(ConfigEditorError):
        verify(prepared)


def test_backup_wrong_build(prepared):
    transaction, root = prepared

    transaction["backup"] = save_config_backup(
        root,
        "b" * 32,
        HEADER,
        SCRIPT,
    )

    with pytest.raises(ConfigEditorError):
        verify(prepared)


def test_backup_wrong_header(prepared):
    transaction, root = prepared

    transaction["backup"] = save_config_backup(
        root,
        BUILD_ID,
        HEADER + "\n",
        SCRIPT,
    )

    with pytest.raises(ConfigEditorError):
        verify(prepared)


def test_backup_wrong_script(prepared):
    transaction, root = prepared

    transaction["backup"] = save_config_backup(
        root,
        BUILD_ID,
        HEADER,
        SCRIPT + "\n",
    )

    with pytest.raises(ConfigEditorError):
        verify(prepared)


def test_unverified_backup(prepared):
    transaction, _ = prepared
    transaction["backup"]["verified"] = False

    with pytest.raises(ConfigEditorError):
        verify(prepared)

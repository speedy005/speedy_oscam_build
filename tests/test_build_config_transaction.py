"""Offline tests for configuration transaction preparation."""

from contextlib import contextmanager

import pytest

from app.services.build_engine import (
    config_transaction as transaction,
)

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)

from app.services.build_engine.config_rules import (
    inspect_module_rules,
)

from app.services.build_engine.config_backup import (
    load_config_backup,
)


BUILD_ID = "a" * 32

HEADER = (
    "#define WEBIF 1\n"
    "//#define WITH_EMU 1\n"
)

SCRIPT = (
    'addons="WEBIF WITH_EMU"\n'
    'protocols=""\n'
    'readers=""\n'
    'card_readers=""\n'
)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()

    (root / "config.h").write_text(HEADER)
    (root / "config.sh").write_text(SCRIPT)

    state = {"locked": False}

    @contextmanager
    def access(build_id, **kwargs):
        assert build_id == BUILD_ID
        assert not state["locked"]

        state["locked"] = True

        try:
            yield (
                (root / "config.h").read_text(),
                (root / "config.sh").read_text(),
            )
        finally:
            state["locked"] = False

    monkeypatch.setattr(
        transaction,
        "configuration_access",
        access,
    )

    return {
        "workspace": root,
        "backup_dir": tmp_path / "backups",
        "state": state,
    }


def prepare(env, changes=None, **overrides):
    catalog = inspect_module_rules(
        HEADER,
        SCRIPT,
    )

    arguments = {
        "backup_dir": env["backup_dir"],
        "expected_sha256": catalog["sha256"],
        "expected_rules_sha256": catalog["rules_sha256"],
    }

    arguments.update(overrides)

    return transaction.prepare_configuration_transaction(
        BUILD_ID,
        {"WITH_EMU": True} if changes is None else changes,
        **arguments,
    )


def test_prepare_transaction(environment):
    result = prepare(environment)

    assert result["successful"] is True
    assert result["changed_count"] == 1
    assert result["mode"] == "transaction_preview"


def test_automatic_backup(environment):
    result = prepare(environment)

    assert result["backup_verified"] is True
    assert result["backup"]["verified"] is True


def test_backup_original_header(environment):
    result = prepare(environment)

    stored = load_config_backup(
        environment["backup_dir"],
        result["backup"]["backup_id"],
    )

    assert stored["config_h"] == HEADER


def test_backup_original_script(environment):
    result = prepare(environment)

    stored = load_config_backup(
        environment["backup_dir"],
        result["backup"]["backup_id"],
    )

    assert stored["config_sh"] == SCRIPT


def test_candidate_changed(environment):
    result = prepare(environment)

    assert result["content"] == HEADER.replace(
        "//#define WITH_EMU",
        "#define WITH_EMU",
    )


def test_workspace_unchanged(environment):
    prepare(environment)

    root = environment["workspace"]

    assert (root / "config.h").read_text() == HEADER
    assert (root / "config.sh").read_text() == SCRIPT


def test_publication_disabled(environment):
    result = prepare(environment)

    assert result["published"] is False
    assert result["publication_supported"] is False
    assert result["workspace_modified"] is False


def test_no_change_no_backup(environment):
    result = prepare(environment, {})

    assert result["changed_count"] == 0
    assert result["backup"] is None
    assert not environment["backup_dir"].exists()


def test_identical_backup_reused(environment):
    first = prepare(environment)
    second = prepare(environment)

    assert second["backup"]["reused"] is True

    assert first["backup"]["backup_id"] == (
        second["backup"]["backup_id"]
    )


@pytest.mark.parametrize("field", [
    "expected_sha256",
    "expected_rules_sha256",
])
def test_stale_checksum(environment, field):
    with pytest.raises(ConfigEditorError):
        prepare(
            environment,
            **{field: "0" * 64},
        )

    assert not environment["backup_dir"].exists()


@pytest.mark.parametrize("changes", [
    {"UNKNOWN": True},
    {"WITH_EMU": "true"},
    {"WITH_EMU": 1},
])
def test_invalid_changes(environment, changes):
    with pytest.raises(ConfigEditorError):
        prepare(environment, changes)

    assert not environment["backup_dir"].exists()


def test_lock_released(environment):
    prepare(environment)

    assert not environment["state"]["locked"]


def test_backup_created_under_lock(
    environment,
    monkeypatch,
):
    original = transaction.save_config_backup

    def checked(*args, **kwargs):
        assert environment["state"]["locked"]
        return original(*args, **kwargs)

    monkeypatch.setattr(
        transaction,
        "save_config_backup",
        checked,
    )

    prepare(environment)


def test_backup_failure(
    environment,
    monkeypatch,
):
    def fail(*args, **kwargs):
        raise OSError("Simulated storage failure")

    monkeypatch.setattr(
        transaction,
        "save_config_backup",
        fail,
    )

    with pytest.raises(OSError):
        prepare(environment)

    assert not environment["state"]["locked"]

    assert (
        environment["workspace"] / "config.h"
    ).read_text() == HEADER


def test_backup_verification_failure(
    environment,
    monkeypatch,
):
    original = transaction.load_config_backup

    def invalid(*args, **kwargs):
        data = original(*args, **kwargs)
        data["config_h"] = "incorrect"
        return data

    monkeypatch.setattr(
        transaction,
        "load_config_backup",
        invalid,
    )

    with pytest.raises(ConfigEditorError):
        prepare(environment)

    assert not environment["state"]["locked"]


def test_candidate_checksum_failure(
    environment,
    monkeypatch,
):
    original = transaction.preview_module_rules

    def invalid(*args, **kwargs):
        result = original(*args, **kwargs)
        result["candidate_sha256"] = "0" * 64
        return result

    monkeypatch.setattr(
        transaction,
        "preview_module_rules",
        invalid,
    )

    with pytest.raises(ConfigEditorError):
        prepare(environment)

    assert not environment["backup_dir"].exists()


def test_incomplete_rules_not_published(environment):
    result = prepare(environment)

    assert result["rules_complete"] is False
    assert result["published"] is False

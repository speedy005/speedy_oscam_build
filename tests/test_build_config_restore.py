"""Offline integration tests for configuration restoration."""

from contextlib import contextmanager
import hashlib

import pytest

from app.services.build_engine import config_restore as restore
from app.services.build_engine import config_apply as apply
from app.services.build_engine import config_backup_compare as compare
from app.services.build_engine import config_reference_validation as reference

from app.services.build_engine.config_compatibility import (
    REFERENCE_DEPENDENCIES,
)

from app.services.build_engine.config_backup import (
    save_config_backup,
    load_config_backup,
)

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)


BUILD_ID = "a" * 32
RECIPE = "b" * 64

HEADER = (
    "#define WEBIF 1\n"
    "//#define MODULE_STREAMRELAY 1\n"
)

CANDIDATE = HEADER.replace(
    "//#define MODULE_STREAMRELAY",
    "#define MODULE_STREAMRELAY",
)

SCRIPT = (
    'addons="WEBIF"\n'
    'protocols="MODULE_STREAMRELAY"\n'
    'readers=""\n'
    'card_readers=""\n'
    "update_deps() {\n"
    + "\n".join(REFERENCE_DEPENDENCIES)
    + "\n}\n"
)


def sha(text):
    return hashlib.sha256(
        text.encode("utf-8")
    ).hexdigest()


@pytest.fixture
def environment(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()

    backups = tmp_path / "backups"

    header = root / "config.h"
    script = root / "config.sh"

    header.write_text(CANDIDATE)
    script.write_text(SCRIPT)

    original = save_config_backup(
        backups,
        BUILD_ID,
        HEADER,
        SCRIPT,
    )

    backup_id = original["backup_id"]

    context = {
        "profile_resolved": True,
        "recipe_sha256": RECIPE,
        "configured_flags": [],
    }

    class Monitor:
        def get_session(self, build_id):
            assert build_id == BUILD_ID

            return {
                "status": "running",
                "toolchain": "test-cross",
            }

    @contextmanager
    def comparison_access(*args, **kwargs):
        yield header.read_text(), script.read_text()

    @contextmanager
    def workspace_access(*args, **kwargs):
        yield root

    @contextmanager
    def toolchain_access(*args, **kwargs):
        yield

    monkeypatch.setattr(
        compare,
        "configuration_access",
        comparison_access,
    )

    monkeypatch.setattr(
        compare,
        "resolve_studio_toolchain",
        lambda *_: (
            context["configured_flags"],
            dict(context),
        ),
    )

    monkeypatch.setattr(
        apply,
        "patch_build_access",
        workspace_access,
    )

    monkeypatch.setattr(
        apply,
        "lock_workspace",
        workspace_access,
    )

    monkeypatch.setattr(
        apply,
        "toolchain_build_access",
        toolchain_access,
    )

    monkeypatch.setattr(
        apply,
        "inspect_toolchain_context",
        lambda *_: dict(context),
    )

    monkeypatch.setattr(
        reference,
        "REFERENCE_SCRIPT_SHA256",
        sha(SCRIPT),
    )

    monkeypatch.setattr(
        reference,
        "REFERENCE_HEADER_LAYOUT_SHA256",
        reference.header_layout_sha256(HEADER),
    )

    monkeypatch.setattr(
        reference,
        "REFERENCE_PROTECTED_STATES",
        {},
    )

    def execute(**overrides):
        kwargs = {
            "backup_dir": backups,
            "expected_sha256": sha(CANDIDATE),
            "expected_rules_sha256": sha(SCRIPT),
            "expected_recipe_sha256": RECIPE,
            "expected_candidate_sha256": sha(HEADER),
            "monitor": Monitor(),
        }

        selected = overrides.pop(
            "backup_id",
            backup_id,
        )

        kwargs.update(overrides)

        return restore.restore_configuration_backup(
            BUILD_ID,
            selected,
            **kwargs,
        )

    return root, backups, backup_id, context, execute


def test_restore_success(environment):
    root, _, backup_id, _, execute = environment

    result = execute()

    assert result["successful"] is True
    assert result["restored"] is True
    assert result["published"] is True
    assert result["mode"] == "restore"
    assert result["restored_backup_id"] == backup_id

    assert (root / "config.h").read_text() == HEADER
    assert (root / "config.sh").read_text() == SCRIPT


def test_safety_backup_created(environment):
    _, backups, backup_id, _, execute = environment

    result = execute()

    safety_id = result["backup"]["backup_id"]

    assert safety_id != backup_id
    assert result["backup_verified"] is True

    safety = load_config_backup(
        backups,
        safety_id,
    )

    assert safety["config_h"] == CANDIDATE
    assert safety["config_sh"] == SCRIPT


def test_original_backup_unchanged(environment):
    _, backups, backup_id, _, execute = environment

    path = backups / f"{backup_id}.json"
    original = path.read_bytes()

    execute()

    assert path.read_bytes() == original


@pytest.mark.parametrize("field", [
    "expected_sha256",
    "expected_rules_sha256",
    "expected_recipe_sha256",
    "expected_candidate_sha256",
])
def test_stale_revision(environment, field):
    root, backups, _, _, execute = environment

    with pytest.raises(ConfigEditorError):
        execute(**{field: "f" * 64})

    assert (root / "config.h").read_text() == CANDIDATE
    assert len(list(backups.glob("*.json"))) == 1


def test_other_build_backup(environment):
    root, backups, _, _, execute = environment

    other = save_config_backup(
        backups,
        "f" * 32,
        HEADER,
        SCRIPT,
    )

    with pytest.raises(ConfigEditorError):
        execute(backup_id=other["backup_id"])

    assert (root / "config.h").read_text() == CANDIDATE


def test_missing_backup(environment):
    root, _, _, _, execute = environment

    with pytest.raises(FileNotFoundError):
        execute(backup_id="f" * 64)

    assert (root / "config.h").read_text() == CANDIDATE


def test_corrupt_backup(environment):
    root, backups, backup_id, _, execute = environment

    (backups / f"{backup_id}.json").write_text(
        "corrupt"
    )

    with pytest.raises(ConfigEditorError):
        execute()

    assert (root / "config.h").read_text() == CANDIDATE


def test_modified_rules(environment):
    root, _, _, _, execute = environment

    (root / "config.sh").write_text(
        SCRIPT + "# modified\n"
    )

    with pytest.raises(ConfigEditorError):
        execute()

    assert (root / "config.h").read_text() == CANDIDATE


def test_unresolved_toolchain(environment):
    root, _, _, context, execute = environment

    context["profile_resolved"] = False

    with pytest.raises(ConfigEditorError):
        execute()

    assert (root / "config.h").read_text() == CANDIDATE


def test_incompatible_backup(environment):
    root, backups, _, _, execute = environment

    invalid = save_config_backup(
        backups,
        BUILD_ID,
        HEADER + "// modified layout\n",
        SCRIPT,
    )

    with pytest.raises(ConfigEditorError):
        execute(backup_id=invalid["backup_id"])

    assert (root / "config.h").read_text() == CANDIDATE


def test_repeated_restore_rejected(environment):
    _, backups, _, _, execute = environment

    execute()

    with pytest.raises(ConfigEditorError):
        execute()

    assert len(list(backups.glob("*.json"))) == 2


def test_safety_backup_failure(
    environment, monkeypatch
):
    root, _, _, _, execute = environment

    def fail(*args, **kwargs):
        raise OSError("Backup failure")

    monkeypatch.setattr(
        apply,
        "save_config_backup",
        fail,
    )

    with pytest.raises(OSError):
        execute()

    assert (root / "config.h").read_text() == CANDIDATE


def test_workspace_changed_after_comparison(
    environment, monkeypatch
):
    root, backups, _, _, execute = environment

    original = restore.compare_configuration_backup

    modified = CANDIDATE.replace(
        "#define WEBIF",
        "//#define WEBIF",
    )

    def change(*args, **kwargs):
        result = original(*args, **kwargs)

        (root / "config.h").write_text(modified)

        return result

    monkeypatch.setattr(
        restore,
        "compare_configuration_backup",
        change,
    )

    with pytest.raises(ConfigEditorError):
        execute()

    assert (root / "config.h").read_text() == modified
    assert len(list(backups.glob("*.json"))) == 1


def test_recipe_changed_after_comparison(
    environment, monkeypatch
):
    root, backups, _, context, execute = environment

    original = restore.compare_configuration_backup

    def change(*args, **kwargs):
        result = original(*args, **kwargs)
        context["recipe_sha256"] = "f" * 64
        return result

    monkeypatch.setattr(
        restore,
        "compare_configuration_backup",
        change,
    )

    with pytest.raises(ConfigEditorError):
        execute()

    assert (root / "config.h").read_text() == CANDIDATE
    assert len(list(backups.glob("*.json"))) == 1


def test_restore_can_be_reversed(environment):
    root, _, _, _, execute = environment

    first = execute()

    second = execute(
        backup_id=first["backup"]["backup_id"],
        expected_sha256=sha(HEADER),
        expected_candidate_sha256=sha(CANDIDATE),
    )

    assert second["restored"] is True
    assert (root / "config.h").read_text() == CANDIDATE
    assert (root / "config.sh").read_text() == SCRIPT

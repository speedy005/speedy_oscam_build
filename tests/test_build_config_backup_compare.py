"""Offline configuration backup comparison tests."""

from contextlib import contextmanager

import pytest

from app.services.build_engine import (
    config_backup_compare as compare,
)

from app.services.build_engine import (
    config_reference_validation as reference,
)

from app.services.build_engine.config_backup import (
    save_config_backup,
)

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)

import hashlib

from app.services.build_engine.config_compatibility import (
    REFERENCE_DEPENDENCIES,
)


BUILD_ID = "a" * 32
RECIPE = "b" * 64

HEADER = (
    "#define WEBIF 1\n"
    "//#define MODULE_STREAMRELAY 1\n"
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

CANDIDATE = HEADER.replace(
    "//#define MODULE_STREAMRELAY",
    "#define MODULE_STREAMRELAY",
)


def sha(text):
    return hashlib.sha256(
        text.encode("utf-8")
    ).hexdigest()



@pytest.fixture
def environment(tmp_path, monkeypatch):
    root = tmp_path / "backups"

    state = {
        "content": HEADER,
        "script": SCRIPT,
        "flags": [],
        "resolved": True,
    }

    @contextmanager
    def access(*args, **kwargs):
        yield state["content"], state["script"]

    def toolchain(*args):
        return state["flags"], {
            "profile_resolved": state["resolved"],
            "recipe_sha256": RECIPE,
            "configured_flags": state["flags"],
        }

    monkeypatch.setattr(
        compare,
        "configuration_access",
        access,
    )

    monkeypatch.setattr(
        compare,
        "resolve_studio_toolchain",
        toolchain,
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

    def save(
        content=CANDIDATE,
        script=SCRIPT,
        build_id=BUILD_ID,
    ):
        return save_config_backup(
            root,
            build_id,
            content,
            script,
        )["backup_id"]

    def inspect(backup_id):
        return compare.compare_configuration_backup(
            BUILD_ID,
            backup_id,
            backup_dir=root,
        )

    return root, state, save, inspect


def test_valid_comparison(environment):
    _, _, save, inspect = environment

    result = inspect(save())

    assert result["successful"] is True
    assert result["backup_verified"] is True
    assert result["restore_supported"] is True
    assert result["changed_count"] == 1


def test_module_difference(environment):
    _, _, save, inspect = environment

    result = inspect(save())
    change = result["changes"][0]

    assert change["name"] == "MODULE_STREAMRELAY"
    assert change["current"] is False
    assert change["backup"] is True


def test_restore_requested_changes(environment):
    _, _, save, inspect = environment

    result = inspect(save())

    assert result["requested_changes"] == {
        "MODULE_STREAMRELAY": True,
    }


def test_candidate_hash(environment):
    _, _, save, inspect = environment

    assert inspect(save())["candidate_sha256"] == (
        sha(CANDIDATE)
    )


def test_revision(environment):
    _, _, save, inspect = environment

    result = inspect(save())

    assert result["revision"] == {
        "config_sha256": sha(HEADER),
        "rules_sha256": sha(SCRIPT),
        "recipe_sha256": RECIPE,
    }


def test_libdvbcsa_added(environment):
    _, _, save, inspect = environment

    result = inspect(save())

    assert "libdvbcsa" in (
        result["library_changes"]["added"]
    )


def test_libdvbcsa_removed(environment):
    _, state, save, inspect = environment

    state["content"] = CANDIDATE

    result = inspect(save(content=HEADER))

    assert "libdvbcsa" in (
        result["library_changes"]["removed"]
    )


def test_identical_configuration(environment):
    _, _, save, inspect = environment

    result = inspect(save(content=HEADER))

    assert result["changed_count"] == 0
    assert result["restore_supported"] is False


def test_other_build_rejected(environment):
    _, _, save, inspect = environment

    backup_id = save(build_id="f" * 32)

    with pytest.raises(
        ConfigEditorError,
        match="another build",
    ):
        inspect(backup_id)


def test_changed_rules_rejected(environment):
    _, _, save, inspect = environment

    backup_id = save(script=SCRIPT + "# changed\n")

    with pytest.raises(
        ConfigEditorError,
        match="rules differ",
    ):
        inspect(backup_id)


def test_unknown_reference_not_restorable(environment):
    _, state, save, inspect = environment

    modified = SCRIPT + "# unknown\n"
    state["script"] = modified

    result = inspect(save(script=modified))

    assert result["restore_supported"] is False


def test_unresolved_toolchain(environment):
    _, state, save, inspect = environment

    state["resolved"] = False

    result = inspect(save())

    assert result["revision"] is None
    assert result["restore_supported"] is False


def test_modified_layout_not_restorable(environment):
    _, _, save, inspect = environment

    result = inspect(
        save(content=CANDIDATE + "// changed\n")
    )

    assert result["restore_supported"] is False


def test_missing_backup(environment):
    _, _, _, inspect = environment

    with pytest.raises(FileNotFoundError):
        inspect("f" * 64)


def test_corrupt_backup(environment):
    root, _, save, inspect = environment

    backup_id = save()

    (root / f"{backup_id}.json").write_text(
        "corrupt"
    )

    with pytest.raises(ConfigEditorError):
        inspect(backup_id)


@pytest.mark.parametrize("backup_id", [
    "",
    "../backup",
    "a" * 63,
    "a" * 65,
    "G" * 64,
])
def test_invalid_backup_id(environment, backup_id):
    _, _, _, inspect = environment

    with pytest.raises(ConfigEditorError):
        inspect(backup_id)


def test_comparison_is_read_only(environment):
    root, state, save, inspect = environment

    backup_id = save()
    path = root / f"{backup_id}.json"

    original = path.read_bytes()

    result = inspect(backup_id)

    assert path.read_bytes() == original
    assert state["content"] == HEADER
    assert state["script"] == SCRIPT
    assert result["workspace_modified"] is False
    assert result["published"] is False


def test_no_raw_source_exposed(environment):
    _, _, save, inspect = environment

    result = inspect(save())

    assert "content" not in result
    assert "config_h" not in result
    assert "config_sh" not in result
    assert "backup_dir" not in result

"""Offline integration tests for configuration publication."""

from contextlib import contextmanager
import hashlib

import pytest

from app.services.build_engine import config_apply as service
from app.services.build_engine import (
    config_reference_validation as reference,
)

from app.services.build_engine.config_compatibility import (
    REFERENCE_DEPENDENCIES,
)

from app.services.build_engine.config_backup import (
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
    root = tmp_path / "workspace"
    root.mkdir()

    backup_dir = tmp_path / "backups"

    (root / "config.h").write_text(HEADER)
    (root / "config.sh").write_text(SCRIPT)

    events = []

    session = {
        "status": "running",
        "toolchain": "test-cross",
    }

    class Monitor:
        def get_session(self, build_id):
            assert build_id == BUILD_ID
            return session

    context = {
        "profile_resolved": True,
        "recipe_sha256": RECIPE,
        "configured_flags": [],
    }

    @contextmanager
    def toolchain_lock(*args):
        events.append("toolchain_enter")
        try:
            yield
        finally:
            events.append("toolchain_exit")

    @contextmanager
    def build_access(*args, **kwargs):
        events.append("build_enter")
        try:
            yield root
        finally:
            events.append("build_exit")

    @contextmanager
    def workspace_lock(*args):
        events.append("workspace_enter")
        try:
            yield root
        finally:
            events.append("workspace_exit")

    monkeypatch.setattr(
        service,
        "toolchain_build_access",
        toolchain_lock,
    )

    monkeypatch.setattr(
        service,
        "patch_build_access",
        build_access,
    )

    monkeypatch.setattr(
        service,
        "lock_workspace",
        workspace_lock,
    )

    monkeypatch.setattr(
        service,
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

    def apply(**overrides):
        kwargs = {
            "backup_dir": backup_dir,
            "expected_sha256": sha(HEADER),
            "expected_rules_sha256": sha(SCRIPT),
            "expected_recipe_sha256": RECIPE,
            "expected_candidate_sha256": sha(CANDIDATE),
            "monitor": Monitor(),
        }

        changes = overrides.pop(
            "changes",
            {"MODULE_STREAMRELAY": True},
        )

        kwargs.update(overrides)

        return service.apply_configuration(
            BUILD_ID,
            changes,
            **kwargs,
        )

    return root, backup_dir, events, context, apply


def test_apply_success(environment):
    root, backups, _, _, apply = environment

    result = apply()

    assert result["successful"] is True
    assert result["published"] is True
    assert result["workspace_modified"] is True
    assert result["backup_verified"] is True

    assert (root / "config.h").read_text() == CANDIDATE
    assert (root / "config.sh").read_text() == SCRIPT

    stored = load_config_backup(
        backups,
        result["backup"]["backup_id"],
    )

    assert stored["config_h"] == HEADER
    assert stored["config_sh"] == SCRIPT


def test_lock_order(environment):
    _, _, events, _, apply = environment

    apply()

    assert events == [
        "toolchain_enter",
        "build_enter",
        "workspace_enter",
        "workspace_exit",
        "build_exit",
        "toolchain_exit",
    ]


@pytest.mark.parametrize("field", [
    "expected_sha256",
    "expected_rules_sha256",
    "expected_recipe_sha256",
    "expected_candidate_sha256",
])
def test_stale_revision_rejected(environment, field):
    root, backups, _, _, apply = environment

    with pytest.raises(ConfigEditorError):
        apply(**{field: "f" * 64})

    assert (root / "config.h").read_text() == HEADER
    assert not backups.exists()


def test_unknown_reference_rejected(environment):
    root, backups, _, _, apply = environment

    modified = SCRIPT + "# changed\n"
    (root / "config.sh").write_text(modified)

    with pytest.raises(ConfigEditorError):
        apply(expected_rules_sha256=sha(modified))

    assert (root / "config.h").read_text() == HEADER
    assert not backups.exists()


def test_backup_failure_prevents_write(
    environment, monkeypatch
):
    root, _, _, _, apply = environment

    def fail(*args, **kwargs):
        raise OSError("Simulated backup failure")

    monkeypatch.setattr(
        service,
        "save_config_backup",
        fail,
    )

    with pytest.raises(OSError):
        apply()

    assert (root / "config.h").read_text() == HEADER


def test_backup_mismatch_prevents_write(
    environment, monkeypatch
):
    root, _, _, _, apply = environment

    monkeypatch.setattr(
        service,
        "load_config_backup",
        lambda *_: {
            "build_id": BUILD_ID,
            "config_h": "wrong",
            "config_sh": SCRIPT,
        },
    )

    with pytest.raises(ConfigEditorError):
        apply()

    assert (root / "config.h").read_text() == HEADER


def test_recipe_changed_after_backup(
    environment, monkeypatch
):
    root, backups, _, context, apply = environment

    original = service.save_config_backup

    def save(*args, **kwargs):
        result = original(*args, **kwargs)
        context["recipe_sha256"] = "f" * 64
        return result

    monkeypatch.setattr(
        service,
        "save_config_backup",
        save,
    )

    with pytest.raises(ConfigEditorError):
        apply()

    assert (root / "config.h").read_text() == HEADER
    assert len(list(backups.glob("*.json"))) == 1


def test_no_changes_no_backup(environment):
    root, backups, _, _, apply = environment

    result = apply(
        changes={},
        expected_candidate_sha256=sha(HEADER),
    )

    assert result["published"] is False
    assert result["workspace_modified"] is False
    assert not backups.exists()
    assert (root / "config.h").read_text() == HEADER


def test_writer_failure_preserves_backup(
    environment, monkeypatch
):
    root, backups, _, _, apply = environment

    def fail(*args, **kwargs):
        raise OSError("Simulated writer failure")

    monkeypatch.setattr(
        service,
        "replace_configuration_header",
        fail,
    )

    with pytest.raises(OSError):
        apply()

    assert (root / "config.h").read_text() == HEADER
    assert len(list(backups.glob("*.json"))) == 1


def test_libdvbcsa_requirement(environment):
    _, _, _, _, apply = environment

    result = apply()

    assert "USE_LIBDVBCSA" in (
        result["required_build_flags"]
    )


def test_repeated_apply_rejected(environment):
    _, backups, _, _, apply = environment

    apply()

    with pytest.raises(ConfigEditorError):
        apply()

    assert len(list(backups.glob("*.json"))) == 1


def test_invalid_compression(environment):
    root, backups, _, _, apply = environment

    with pytest.raises(ConfigEditorError):
        apply(use_compress="true")

    assert (root / "config.h").read_text() == HEADER
    assert not backups.exists()



from app.services.build_engine import (
    config_recovery_storage as recovery,
)


def test_recovery_marker_before_write(
    environment, monkeypatch
):
    root, backups, events, _, apply = environment

    original = service.replace_configuration_header
    observed = []

    def writer(*args, **kwargs):
        record = recovery.load_recovery_record(
            backups / "recovery", BUILD_ID
        )

        assert record["original_sha256"] == sha(HEADER)
        assert record["candidate_sha256"] == sha(CANDIDATE)
        assert record["rules_sha256"] == sha(SCRIPT)
        assert record["recipe_sha256"] == RECIPE

        stored = load_config_backup(
            backups, record["backup_id"]
        )

        assert stored["config_h"] == HEADER
        assert (root / "config.h").read_text() == HEADER

        assert events[-1] == "workspace_enter"

        observed.append(True)

        return original(*args, **kwargs)

    monkeypatch.setattr(
        service,
        "replace_configuration_header",
        writer,
    )

    result = apply()

    assert observed == [True]
    assert result["recovery_completed"] is True


def test_recovery_success_clears_marker(environment):
    _, backups, _, _, apply = environment

    result = apply()

    assert result["recovery_required"] is False

    assert recovery.recovery_status(
        backups / "recovery", BUILD_ID
    )["status"] == "clear"


def test_recovery_save_failure_prevents_write(
    environment, monkeypatch
):
    root, _, _, _, apply = environment

    def fail(*args, **kwargs):
        raise OSError("Simulated recovery save failure")

    monkeypatch.setattr(
        service, "save_recovery_record", fail
    )

    with pytest.raises(OSError):
        apply()

    assert (root / "config.h").read_text() == HEADER


def test_recovery_writer_failure_keeps_marker(
    environment, monkeypatch
):
    root, backups, _, _, apply = environment

    def fail(*args, **kwargs):
        raise OSError("Simulated writer failure")

    monkeypatch.setattr(
        service,
        "replace_configuration_header",
        fail,
    )

    with pytest.raises(OSError):
        apply()

    assert (root / "config.h").read_text() == HEADER

    assert recovery.recovery_status(
        backups / "recovery", BUILD_ID
    )["status"] == "pending"


def test_recovery_pending_blocks_apply(environment):
    root, backups, _, _, apply = environment

    record = recovery.make_recovery_record(
        BUILD_ID,
        backup_id="c" * 64,
        original_sha256=sha(HEADER),
        rules_sha256=sha(SCRIPT),
        recipe_sha256=RECIPE,
        candidate_sha256=sha(CANDIDATE),
    )

    recovery.save_recovery_record(
        backups / "recovery", record
    )

    with pytest.raises(
        ConfigEditorError,
        match="recovery required",
    ):
        apply()

    assert (root / "config.h").read_text() == HEADER
    assert not list(backups.glob("*.json"))


def test_recovery_corrupt_marker_blocks_apply(
    environment
):
    root, backups, _, _, apply = environment

    directory = backups / "recovery"
    directory.mkdir(parents=True)

    (directory / f"{BUILD_ID}.json").write_text(
        "corrupt"
    )

    with pytest.raises(ConfigEditorError):
        apply()

    assert (root / "config.h").read_text() == HEADER


def test_recovery_post_write_failure(
    environment, monkeypatch
):
    root, backups, _, _, apply = environment

    original = service.replace_configuration_header

    def writer(*args, **kwargs):
        original(*args, **kwargs)

        raise service.ConfigurationRecoveryRequired(
            "Simulated post-write failure"
        )

    monkeypatch.setattr(
        service,
        "replace_configuration_header",
        writer,
    )

    with pytest.raises(
        service.ConfigurationRecoveryRequired,
        match="Backup ID:",
    ):
        apply()

    assert (root / "config.h").read_text() == CANDIDATE

    assert recovery.recovery_status(
        backups / "recovery", BUILD_ID
    )["status"] == "pending"


def test_recovery_recipe_changed_after_write(
    environment, monkeypatch
):
    root, backups, _, context, apply = environment

    original = service.replace_configuration_header

    def writer(*args, **kwargs):
        result = original(*args, **kwargs)

        context["recipe_sha256"] = "f" * 64

        return result

    monkeypatch.setattr(
        service,
        "replace_configuration_header",
        writer,
    )

    with pytest.raises(
        service.ConfigurationRecoveryRequired
    ):
        apply()

    assert (root / "config.h").read_text() == CANDIDATE

    assert recovery.recovery_status(
        backups / "recovery", BUILD_ID
    )["status"] == "pending"


def test_recovery_rules_changed_after_write(
    environment, monkeypatch
):
    root, backups, _, _, apply = environment

    original = service.replace_configuration_header

    def writer(*args, **kwargs):
        result = original(*args, **kwargs)

        (root / "config.sh").write_text(
            SCRIPT + "# changed\\n"
        )

        return result

    monkeypatch.setattr(
        service,
        "replace_configuration_header",
        writer,
    )

    with pytest.raises(
        service.ConfigurationRecoveryRequired
    ):
        apply()

    assert recovery.recovery_status(
        backups / "recovery", BUILD_ID
    )["status"] == "pending"


def test_recovery_completion_failure(
    environment, monkeypatch
):
    root, backups, _, _, apply = environment

    def fail(*args, **kwargs):
        raise OSError("Simulated completion failure")

    monkeypatch.setattr(
        service, "complete_recovery_record", fail
    )

    with pytest.raises(
        service.ConfigurationRecoveryRequired
    ):
        apply()

    assert (root / "config.h").read_text() == CANDIDATE

    assert recovery.recovery_status(
        backups / "recovery", BUILD_ID
    )["status"] == "pending"


def test_recovery_invalid_writer_result(
    environment, monkeypatch
):
    root, backups, _, _, apply = environment

    monkeypatch.setattr(
        service,
        "replace_configuration_header",
        lambda *args, **kwargs: {
            "successful": True,
            "workspace_modified": False,
            "candidate_sha256": sha(CANDIDATE),
        },
    )

    with pytest.raises(
        service.ConfigurationRecoveryRequired
    ):
        apply()

    assert (root / "config.h").read_text() == HEADER

    assert recovery.recovery_status(
        backups / "recovery", BUILD_ID
    )["status"] == "pending"


def test_recovery_noop_creates_no_marker(environment):
    _, backups, _, _, apply = environment

    apply(
        changes={},
        expected_candidate_sha256=sha(HEADER),
    )

    assert not (backups / "recovery").exists()

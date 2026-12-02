from dataclasses import replace
import os

import pytest

from app.services.build_info import transaction
from app.services.patch_manager import workspace_exchange
from app.services.patch_manager.workspace_scope import (
    workspace_operation_scope,
)
from app.services.patch_manager.workspace_lock import (
    lock_workspace,
    WorkspaceBusyError,
)
from app.services.build_info.settings import (
    BrandingSettings,
    BuildInfoError,
)
from app.services.build_info.metadata import BuildMetadata
from app.services.build_info.html_branding import COMMIT_LINK
from app.services.patch_manager.integrity import snapshot_workspace


SETTINGS = BrandingSettings()

METADATA = BuildMetadata(
    toolchain="arm_7a",
    libraries=("SSL_TEST",),
)

IDENTITY = {
    "source_id": "speedy005",
    "revision": "test-revision",
}

C_SOURCE = (
    b'\tfprintf(fp, "Build Date:     %s\\n", CS_BUILD_DATE);\n'
    b'\tfprintf(fp, "Version:        %s@%s\\n", CS_VERSION, CS_GIT_COMMIT);\n'
    b'\tfprintf(fp, "Compiler:       %s\\n", CS_TARGET);\n'
)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    backups = tmp_path / "backups"
    backups.mkdir()

    html = workspace / "webif/status/status.html"
    html.parent.mkdir(parents=True)
    html.write_bytes((COMMIT_LINK + "\n").encode())

    (workspace / "oscam.c").write_bytes(C_SOURCE)
    (workspace / "other.c").write_bytes(b"untouched\n")

    def simulated_exchange(original, staged):
        temporary = original.parent / "exchange-test"

        original.rename(temporary)
        staged.rename(original)
        temporary.rename(staged)

    monkeypatch.setattr(
        workspace_exchange,
        "exchange_workspaces",
        simulated_exchange,
    )

    return workspace, backups


def execute(environment, **options):
    workspace, backups = environment

    arguments = {
        **IDENTITY,
        "settings": SETTINGS,
        "metadata": METADATA,
    }

    arguments.update(options)

    return transaction.apply_branding_transaction(
        workspace,
        backups,
        **arguments,
    )


def test_preview(environment):
    workspace, backups = environment
    before = snapshot_workspace(workspace)

    result = execute(environment)

    assert result.successful
    assert not result.published
    assert snapshot_workspace(workspace) == before
    assert not list(backups.iterdir())


def test_publish(environment):
    workspace, backups = environment

    result = execute(environment, publish=True)

    assert result.published
    assert b"OSCam-Emu-Icam" in (
        workspace / "oscam.c"
    ).read_bytes()

    assert (
        backups / (result.backup_id + ".json")
    ).is_file()


def test_state_created(environment):
    workspace, _ = environment

    result = execute(environment, publish=True)

    state = transaction.read_branding_state(workspace)

    assert state["backup_id"] == result.backup_id
    assert state["revision"] == IDENTITY["revision"]


def test_update(environment):
    workspace, _ = environment

    execute(environment, publish=True)

    result = execute(
        environment,
        publish=True,
        settings=replace(
            SETTINGS,
            camname="Updated OSCam",
        ),
    )

    assert result.published
    assert b"Updated OSCam" in (
        workspace / "oscam.c"
    ).read_bytes()


def test_restore(environment):
    workspace, _ = environment
    before = snapshot_workspace(workspace)

    execute(environment, publish=True)

    result = execute(
        environment,
        publish=True,
        settings=replace(SETTINGS, enabled=False),
    )

    assert result.published
    assert result.backup_id is None
    assert snapshot_workspace(workspace) == before


def test_idempotent(environment):
    first = execute(environment, publish=True)
    second = execute(environment, publish=True)

    assert not second.published
    assert second.changed_files == ()
    assert second.backup_id == first.backup_id


def test_permissions_preserved(environment):
    workspace, _ = environment

    os.chmod(workspace / "other.c", 0o644)
    os.chmod(workspace / "oscam.c", 0o640)
    os.chmod(workspace / "webif", 0o750)

    execute(environment, publish=True)

    assert (
        (workspace / "other.c").stat().st_mode & 0o777
    ) == 0o644

    assert (
        (workspace / "oscam.c").stat().st_mode & 0o777
    ) == 0o640

    assert (
        (workspace / "webif").stat().st_mode & 0o777
    ) == 0o750


def test_unrelated_file_preserved(environment):
    workspace, _ = environment

    execute(environment, publish=True)

    assert (
        workspace / "other.c"
    ).read_bytes() == b"untouched\n"


def test_external_change_rejected(environment):
    workspace, _ = environment

    execute(environment, publish=True)

    with (workspace / "oscam.c").open("ab") as stream:
        stream.write(b"external patch\n")

    before = snapshot_workspace(workspace)

    with pytest.raises(BuildInfoError):
        execute(environment, publish=True)

    assert snapshot_workspace(workspace) == before


def test_wrong_revision(environment):
    workspace, _ = environment

    execute(environment, publish=True)
    before = snapshot_workspace(workspace)

    with pytest.raises(BuildInfoError):
        execute(
            environment,
            publish=True,
            revision="different",
        )

    assert snapshot_workspace(workspace) == before


def test_exchange_failure(environment, monkeypatch):
    workspace, _ = environment
    before = snapshot_workspace(workspace)

    def fail(*args):
        raise OSError("Simulated exchange failure")

    monkeypatch.setattr(
        workspace_exchange,
        "exchange_workspaces",
        fail,
    )

    with pytest.raises(BuildInfoError):
        execute(environment, publish=True)

    assert snapshot_workspace(workspace) == before


def test_backup_failure(environment, monkeypatch):
    workspace, _ = environment
    before = snapshot_workspace(workspace)

    def fail(*args):
        raise BuildInfoError("Simulated backup failure")

    monkeypatch.setattr(
        transaction,
        "save_bundle",
        fail,
    )

    with pytest.raises(BuildInfoError):
        execute(environment, publish=True)

    assert snapshot_workspace(workspace) == before


def test_write_failure(environment, monkeypatch):
    workspace, _ = environment
    before = snapshot_workspace(workspace)

    original_write = transaction._write_source

    def fail_html(path, original, replacement):
        if path.name == "status.html":
            raise OSError("Simulated write failure")

        original_write(path, original, replacement)

    monkeypatch.setattr(
        transaction,
        "_write_source",
        fail_html,
    )

    with pytest.raises(BuildInfoError):
        execute(environment, publish=True)

    assert snapshot_workspace(workspace) == before


def test_corrupted_state(environment):
    workspace, _ = environment

    (workspace / transaction.STATE_FILE).write_text(
        "invalid json"
    )

    with pytest.raises(BuildInfoError):
        execute(environment, publish=True)


def test_missing_backup(environment):
    workspace, backups = environment

    result = execute(environment, publish=True)

    (backups / (result.backup_id + ".json")).unlink()

    before = snapshot_workspace(workspace)

    with pytest.raises(BuildInfoError):
        execute(environment, publish=True)

    assert snapshot_workspace(workspace) == before


def test_disabled_without_branding(environment):
    workspace, backups = environment
    before = snapshot_workspace(workspace)

    result = execute(
        environment,
        publish=True,
        settings=replace(SETTINGS, enabled=False),
    )

    assert not result.published
    assert snapshot_workspace(workspace) == before
    assert not list(backups.iterdir())


def test_c_only(environment):
    workspace, _ = environment

    html = workspace / "webif/status/status.html"
    original = html.read_bytes()

    execute(
        environment,
        publish=True,
        enable_html=False,
    )

    assert html.read_bytes() == original


def test_invalid_publish_option(environment):
    with pytest.raises(BuildInfoError):
        execute(environment, publish="yes")



def test_nested_branding_scope(environment):
    workspace, _ = environment

    with workspace_operation_scope(workspace):
        result = execute(environment, publish=True)

        assert result.successful is True
        assert result.published is True

        with workspace_operation_scope(workspace):
            pass

        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(workspace):
                pytest.fail("Unexpected lock acquisition")

    with lock_workspace(workspace):
        pass



def test_branding_failure_after_exchange(
    environment, monkeypatch
):
    workspace, backups = environment
    original = workspace_exchange.exchange_workspaces

    def fail_after(*args):
        original(*args)
        raise OSError("Simulated post-publication failure")

    monkeypatch.setattr(
        workspace_exchange,
        "exchange_workspaces",
        fail_after,
    )

    with workspace_operation_scope(workspace):
        with pytest.raises(
            BuildInfoError,
            match="Branding published, but exchange reported an error",
        ):
            execute(environment, publish=True)

        state = transaction.read_branding_state(workspace)

        assert state is not None
        assert (
            backups / (state["backup_id"] + ".json")
        ).is_file()

        assert b"OSCam-Emu-Icam" in (
            workspace / "oscam.c"
        ).read_bytes()

        with workspace_operation_scope(workspace):
            pass

"""Real offline branding transactions without Git."""

import pytest

from app.services.build_info.transaction import (
    apply_branding_transaction,
    read_branding_state,
)
from app.services.build_info.backup_storage import (
    load_bundle,
)
from app.services.build_info.settings import (
    BrandingSettings,
    BuildInfoError,
)
from app.services.build_info.metadata import BuildMetadata
from app.services.build_engine.source_fingerprint import (
    fingerprint_source_tree,
)

from tests.test_build_info_original_oscam import (
    ORIGINAL_C,
    ORIGINAL_HTML,
    C_FILE,
    HTML_FILE,
)


@pytest.fixture
def local_tree(tmp_path):
    workspace = tmp_path / "workspace"
    backups = tmp_path / "backups"

    workspace.mkdir()
    backups.mkdir()

    (workspace / HTML_FILE).parent.mkdir(
        parents=True
    )

    (workspace / C_FILE).write_bytes(ORIGINAL_C)
    (workspace / HTML_FILE).write_bytes(ORIGINAL_HTML)

    revision = (
        "sha256-" + fingerprint_source_tree(workspace)
    )

    return workspace, backups, revision


def apply(local_tree, **options):
    workspace, backups, revision = local_tree

    arguments = {
        "source_id": "local-oscam",
        "revision": revision,
        "settings": BrandingSettings(
            camname="OSCam-Emu-Icam",
            enabled=True,
        ),
        "metadata": BuildMetadata(
            build_text="by speedy005",
        ),
        "publish": True,
    }

    arguments.update(options)

    return apply_branding_transaction(
        workspace,
        backups,
        **arguments,
    )


def test_actual_local_branding(local_tree):
    workspace, backups, revision = local_tree

    result = apply(local_tree)

    assert result.successful
    assert result.published

    assert b"by speedy005" in (
        workspace / C_FILE
    ).read_bytes()

    assert (workspace / HTML_FILE).read_bytes() != (
        ORIGINAL_HTML
    )


def test_full_revision_in_state(local_tree):
    workspace, backups, revision = local_tree

    apply(local_tree)

    state = read_branding_state(workspace)

    assert state["revision"] == revision
    assert len(state["revision"]) == 71


def test_full_revision_in_backup(local_tree):
    workspace, backups, revision = local_tree

    result = apply(local_tree)

    bundle = load_bundle(
        backups,
        result.backup_id,
        source_id="local-oscam",
        revision=revision,
    )

    assert bundle.revision == revision


def test_repeated_branding_unchanged(local_tree):
    workspace, backups, revision = local_tree

    first = apply(local_tree)
    second = apply(local_tree)

    assert first.published
    assert not second.published
    assert second.changed_files == ()
    assert first.backup_id == second.backup_id


def test_updated_branding(local_tree):
    workspace, backups, revision = local_tree

    apply(local_tree)

    result = apply(
        local_tree,
        metadata=BuildMetadata(
            build_text="Updated local build",
        ),
    )

    assert result.published

    assert b"Updated local build" in (
        workspace / C_FILE
    ).read_bytes()


def test_exact_original_restoration(local_tree):
    workspace, backups, revision = local_tree

    apply(local_tree)

    result = apply(
        local_tree,
        settings=BrandingSettings(enabled=False),
    )

    assert result.published
    assert read_branding_state(workspace) is None

    assert (workspace / C_FILE).read_bytes() == ORIGINAL_C

    assert (
        workspace / HTML_FILE
    ).read_bytes() == ORIGINAL_HTML

    assert (
        "sha256-" + fingerprint_source_tree(workspace)
    ) == revision


def test_wrong_fingerprint_rejected(local_tree):
    workspace, backups, revision = local_tree

    apply(local_tree)

    before = fingerprint_source_tree(workspace)

    with pytest.raises(
        BuildInfoError,
        match="identity mismatch",
    ):
        apply(
            local_tree,
            revision="sha256-" + "0" * 64,
        )

    assert fingerprint_source_tree(workspace) == before


def test_preview_does_not_modify_workspace(local_tree):
    workspace, backups, revision = local_tree

    result = apply(local_tree, publish=False)

    assert result.successful
    assert not result.published

    assert read_branding_state(workspace) is None

    assert (
        "sha256-" + fingerprint_source_tree(workspace)
    ) == revision

    assert list(backups.iterdir()) == []

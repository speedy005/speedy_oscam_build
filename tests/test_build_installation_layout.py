from pathlib import Path

import pytest

from app.core.installation_layout import (
    INSTALLATION_NAME,
    InstallationLayout,
    default_runtime_root,
    layout_for_patch_manager,
)


@pytest.fixture
def layout(tmp_path):
    return layout_for_patch_manager(
        tmp_path / "Patch Manager",
        runtime_root=tmp_path / "Linux Runtime",
    )


def test_installation_name():
    assert INSTALLATION_NAME == "speedy_oscam_build"


def test_relative_installation_target(layout, tmp_path):
    assert layout.program_root == (
        tmp_path / "Patch Manager" / INSTALLATION_NAME
    )


def test_default_runtime_root():
    assert default_runtime_root() == (
        Path.home()
        / ".local"
        / "share"
        / "speedy-oscam-build"
    )


def test_runtime_default_used(tmp_path):
    result = layout_for_patch_manager(
        tmp_path / "Patch Manager"
    )
    assert result.runtime_root == default_runtime_root().resolve()


@pytest.mark.parametrize(
    "attribute, relative",
    [
        ("application", "app"),
        ("virtual_environment", ".venv"),
        ("python", ".venv/bin/python"),
        ("installer", "installer"),
        ("updater", "updater"),
        ("backups", "backups"),
        ("version_file", "VERSION"),
        ("changelog", "CHANGELOG.md"),
        ("launcher", "start.sh"),
        ("install_script", "install.sh"),
    ],
)
def test_program_paths(layout, attribute, relative):
    assert getattr(layout, attribute) == (
        layout.program_root / relative
    )


def test_backup_contains_both_storage_areas(layout):
    assert layout.backup_roots() == {
        "program": layout.program_root,
        "runtime": layout.runtime_root,
    }


def test_layout_does_not_create_directories(layout):
    assert not layout.program_root.exists()
    assert not layout.runtime_root.exists()


def test_existing_installation_preserved(tmp_path):
    parent = tmp_path / "manager"
    target = parent / INSTALLATION_NAME
    target.mkdir(parents=True)

    marker = target / "existing-file"
    marker.write_bytes(b"unchanged")

    result = layout_for_patch_manager(
        parent,
        runtime_root=tmp_path / "runtime",
    )

    assert result.program_root == target
    assert marker.read_bytes() == b"unchanged"


def test_symlink_target_rejected(tmp_path):
    parent = tmp_path / "manager"
    parent.mkdir()

    other = tmp_path / "other"
    other.mkdir()

    (parent / INSTALLATION_NAME).symlink_to(other)

    with pytest.raises(ValueError):
        layout_for_patch_manager(
            parent,
            runtime_root=tmp_path / "runtime",
        )


def test_file_target_rejected(tmp_path):
    parent = tmp_path / "manager"
    parent.mkdir()

    (parent / INSTALLATION_NAME).write_bytes(b"existing")

    with pytest.raises(ValueError):
        layout_for_patch_manager(
            parent,
            runtime_root=tmp_path / "runtime",
        )


@pytest.mark.parametrize(
    "parent",
    [
        Path("/"),
        Path("relative"),
        Path("/tmp/../unsafe"),
    ],
)
def test_invalid_patch_manager_path(parent):
    with pytest.raises(ValueError):
        layout_for_patch_manager(parent)


@pytest.mark.parametrize(
    "program, runtime",
    [
        ("/", "/runtime"),
        ("/program", "/"),
        ("relative", "/runtime"),
        ("/program", "relative"),
        ("/program", "/program"),
        ("/program", "/program/data"),
        ("/runtime/program", "/runtime"),
        ("/tmp/../program", "/runtime"),
    ],
)
def test_invalid_storage_layout(program, runtime):
    with pytest.raises(ValueError):
        InstallationLayout(
            Path(program),
            Path(runtime),
        )


def test_resolved_overlap_rejected(tmp_path):
    program = tmp_path / "program"
    program.mkdir()

    alias = tmp_path / "alias"
    alias.symlink_to(program)

    with pytest.raises(ValueError):
        InstallationLayout(program, alias)


def test_layout_is_immutable(layout):
    with pytest.raises(AttributeError):
        layout.program_root = Path("/other")

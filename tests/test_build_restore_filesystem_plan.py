"""Filesystem planning must remain read-only."""

from pathlib import Path

import pytest

from installer.restore_filesystem_plan import (
    prepare_restore_filesystem_plan,
    RestoreFilesystemPlanError,
)


@pytest.fixture
def roots(tmp_path):
    result = tuple(
        tmp_path / name
        for name in (
            "program",
            "runtime",
            "control",
        )
    )

    for root in result:
        root.mkdir(mode=0o700)

    return result


def test_valid_filesystem_plan(roots):
    program, runtime, control = roots

    plan = prepare_restore_filesystem_plan(
        *roots
    )

    assert plan.program.target == program
    assert plan.runtime.target == runtime
    assert plan.control == control
    assert plan.preparation_only
    assert not plan.production_authorized
    assert not plan.directories_created


def test_same_filesystem_detected(roots):
    plan = prepare_restore_filesystem_plan(
        *roots
    )

    assert plan.program.device == (
        plan.runtime.device
    )

    assert not plan.separate_filesystems


def test_staging_parent_selection(roots):
    plan = prepare_restore_filesystem_plan(
        *roots
    )

    assert plan.program.staging_parent == (
        roots[0].parent
    )

    assert plan.runtime.staging_parent == (
        roots[1].parent
    )


def test_storage_information(roots):
    plan = prepare_restore_filesystem_plan(
        *roots
    )

    assert plan.program.available_bytes >= 0
    assert plan.runtime.available_bytes >= 0


def test_planning_does_not_create_files(roots):
    parent = roots[0].parent

    before = sorted(parent.rglob("*"))

    prepare_restore_filesystem_plan(*roots)

    assert sorted(parent.rglob("*")) == before


@pytest.mark.parametrize("index", [0, 1, 2])
def test_missing_root_rejected(roots, index):
    roots[index].rmdir()

    with pytest.raises(RestoreFilesystemPlanError):
        prepare_restore_filesystem_plan(*roots)


@pytest.mark.parametrize("index", [0, 1, 2])
def test_symbolic_root_rejected(roots, index):
    original = roots[index]

    replacement = original.with_name(
        original.name + "-replacement"
    )

    original.rename(replacement)
    original.symlink_to(
        replacement,
        target_is_directory=True,
    )

    with pytest.raises(RestoreFilesystemPlanError):
        prepare_restore_filesystem_plan(*roots)


def test_overlapping_roots_rejected(roots):
    program, runtime, control = roots

    nested = program / "nested"
    nested.mkdir(mode=0o700)

    with pytest.raises(RestoreFilesystemPlanError):
        prepare_restore_filesystem_plan(
            program, nested, control
        )


def test_identical_roots_rejected(roots):
    program, runtime, control = roots

    with pytest.raises(RestoreFilesystemPlanError):
        prepare_restore_filesystem_plan(
            program, program, control
        )


def test_nonprivate_control_rejected(roots):
    roots[2].chmod(0o755)

    with pytest.raises(RestoreFilesystemPlanError):
        prepare_restore_filesystem_plan(*roots)


def test_relative_root_rejected(roots):
    with pytest.raises(RestoreFilesystemPlanError):
        prepare_restore_filesystem_plan(
            Path("program"),
            roots[1],
            roots[2],
        )


def test_filesystem_root_rejected(roots):
    with pytest.raises(RestoreFilesystemPlanError):
        prepare_restore_filesystem_plan(
            Path("/"),
            roots[1],
            roots[2],
        )


def test_regular_file_rejected(roots):
    program = roots[0]

    program.rmdir()
    program.write_text("not a directory")

    with pytest.raises(RestoreFilesystemPlanError):
        prepare_restore_filesystem_plan(*roots)

"""Offline tests for isolated patch previews."""

import hashlib

import pytest

from app.services.patch_manager.application import (
    PatchProcessResult,
)
from app.services.patch_manager.preview import (
    preview_patch_selection,
)
from app.services.patch_manager.selection import (
    PatchSelectionError,
)


FIRST = (
    b"--- a/oscam.c\n"
    b"+++ b/oscam.c\n"
    b"@@ -1 +1 @@\n"
    b"-original\n"
    b"+emu\n"
)

SECOND = (
    b"--- a/oscam.c\n"
    b"+++ b/oscam.c\n"
    b"@@ -1 +1 @@\n"
    b"-emu\n"
    b"+icam\n"
)


@pytest.fixture
def environment(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    (workspace / "oscam.c").write_bytes(
        b"original\n"
    )

    patch_dir = tmp_path / "patches"
    patch_dir.mkdir()

    selected = []

    for name, data in (
        ("oscam-emu.patch", FIRST),
        ("oscam-icam.patch", SECOND),
    ):
        (patch_dir / name).write_bytes(data)

        selected.append({
            "name": name,
            "sha256": hashlib.sha256(
                data
            ).hexdigest(),
        })

    return workspace, patch_dir, selected


def simulate_patch(plan, dry_run, timeout):
    target = plan.workspace / "oscam.c"

    if plan.name == "oscam-emu.patch":
        before = b"original\n"
        after = b"emu\n"
    else:
        before = b"emu\n"
        after = b"icam\n"

    if target.read_bytes() != before:
        return PatchProcessResult(
            1, stderr=b"Context mismatch"
        )

    if not dry_run:
        target.write_bytes(after)

    return PatchProcessResult(0)


def preview(environment, runner=simulate_patch, **options):
    workspace, patch_dir, selected = environment

    return preview_patch_selection(
        workspace,
        patch_dir,
        selected,
        runner=runner,
        **options,
    )


def test_successful_preview(environment):
    result = preview(environment)

    assert result["successful"]
    assert result["applied"] == 2
    assert result["mode"] == "preview"
    assert not result["published"]


def test_original_workspace_unchanged(environment):
    workspace, _, _ = environment

    preview(environment)

    assert (workspace / "oscam.c").read_bytes() == (
        b"original\n"
    )

    assert sorted(
        item.name for item in workspace.iterdir()
    ) == ["oscam.c"]


def test_exact_execution_order(environment):
    calls = []

    def runner(plan, dry_run, timeout):
        calls.append((plan.name, dry_run))
        return simulate_patch(
            plan, dry_run, timeout
        )

    result = preview(environment, runner)

    assert result["successful"]

    assert calls == [
        ("oscam-emu.patch", True),
        ("oscam-emu.patch", False),
        ("oscam-icam.patch", True),
        ("oscam-icam.patch", False),
    ]


def test_reverse_order_rejected(environment):
    workspace, patch_dir, selected = environment

    result = preview((
        workspace,
        patch_dir,
        list(reversed(selected)),
    ))

    assert not result["successful"]
    assert result["failed"] == 1
    assert result["skipped"] == 1
    assert not result["published"]


def test_runner_only_receives_staged_workspace(environment):
    workspace, _, _ = environment

    def runner(plan, dry_run, timeout):
        assert plan.workspace != workspace

        return simulate_patch(
            plan, dry_run, timeout
        )

    assert preview(
        environment, runner
    )["successful"]


def test_failed_second_patch_preserves_original(environment):
    workspace, _, _ = environment

    def runner(plan, dry_run, timeout):
        if plan.name == "oscam-icam.patch":
            return PatchProcessResult(
                1, stderr=b"Rejected"
            )

        return simulate_patch(
            plan, dry_run, timeout
        )

    result = preview(environment, runner)

    assert not result["successful"]
    assert result["rolled_back"]
    assert result["applied"] == 1
    assert result["failed"] == 1

    assert (workspace / "oscam.c").read_bytes() == (
        b"original\n"
    )


def test_changed_checksum_rejected(environment):
    _, patch_dir, _ = environment

    (patch_dir / "oscam-emu.patch").write_bytes(
        FIRST.replace(b"+emu", b"+changed")
    )

    def forbidden_runner(*args):
        pytest.fail("Runner must not execute")

    with pytest.raises(
        PatchSelectionError,
        match="checksum changed",
    ):
        preview(environment, forbidden_runner)


def test_patch_changed_during_sequence(environment):
    workspace, patch_dir, _ = environment

    calls = []

    def runner(plan, dry_run, timeout):
        calls.append(plan.name)

        result = simulate_patch(
            plan, dry_run, timeout
        )

        if (
            plan.name == "oscam-emu.patch"
            and not dry_run
        ):
            (patch_dir / "oscam-icam.patch").write_bytes(
                SECOND.replace(
                    b"+icam", b"+changed"
                )
            )

        return result

    result = preview(environment, runner)

    assert not result["successful"]
    assert result["failed"] == 1

    assert calls == [
        "oscam-emu.patch",
        "oscam-emu.patch",
    ]

    assert "checksum changed" in (
        result["entries"][1]["error"]
    )

    assert (workspace / "oscam.c").read_bytes() == (
        b"original\n"
    )


def test_preview_does_not_publish_marker(environment):
    workspace, _, _ = environment

    assert preview(environment)["successful"]

    assert not (
        workspace / ".speedy-patched.json"
    ).exists()


def test_timeout_forwarded(environment):
    def runner(plan, dry_run, timeout):
        assert timeout == 12.0

        return simulate_patch(
            plan, dry_run, timeout
        )

    assert preview(
        environment,
        runner,
        timeout_seconds=12.0,
    )["successful"]


def test_invalid_webif_option(environment):
    with pytest.raises(
        PatchSelectionError,
        match="WebIf",
    ):
        preview(environment, webif="yes")


def test_repeat_preview(environment):
    assert preview(environment)["successful"]
    assert preview(environment)["successful"]

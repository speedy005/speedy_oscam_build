"""Tests for S3-compatible patch discovery and preflight."""

from pathlib import Path

import pytest

from app.services.patch_manager.service import (
    PatchManagerError,
    check_patch,
    detect_strip_level,
    discover_patches,
)


def test_discovers_sorted_patches_and_skips_empty_placeholder(tmp_path):
    (tmp_path / "b.patch").write_text("GIT binary patch\n")
    (tmp_path / "a.patch").write_text("--- a/file\n+++ b/file\n")
    (tmp_path / "no.patch").touch()

    patches = discover_patches(tmp_path)

    assert [item.name for item in patches] == ["a.patch", "b.patch"]
    assert patches[0].binary is False
    assert patches[1].binary is True


def test_rejects_symlinked_patch(tmp_path):
    target = tmp_path / "target.txt"
    target.write_text("test")
    (tmp_path / "bad.patch").symlink_to(target)

    with pytest.raises(PatchManagerError):
        discover_patches(tmp_path)


def test_detects_p0_for_existing_file(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "file.txt").write_text("old\n")

    patch_dir = tmp_path / "patches"
    patch_dir.mkdir()
    (patch_dir / "test.patch").write_text(
        "--- file.txt\n+++ file.txt\n"
    )

    patch = discover_patches(patch_dir)[0]

    assert detect_strip_level(patch, workspace) == 0


def test_rejects_path_traversal(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch_dir = tmp_path / "patches"
    patch_dir.mkdir()
    (patch_dir / "bad.patch").write_text(
        "--- ../outside\n+++ ../outside\n"
    )

    patch = discover_patches(patch_dir)[0]

    with pytest.raises(PatchManagerError):
        detect_strip_level(patch, workspace)


def test_check_patch_does_not_modify_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "hello.txt"
    target.write_text("old\n")

    patch_dir = tmp_path / "patches"
    patch_dir.mkdir()
    (patch_dir / "change.patch").write_text(
        "--- hello.txt\n"
        "+++ hello.txt\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )

    patch = discover_patches(patch_dir)[0]

    assert check_patch(patch, workspace) == 0
    assert target.read_text() == "old\n"


def test_check_patch_offline_does_not_modify_workspace(
    tmp_path, monkeypatch
):
    from subprocess import CompletedProcess

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "hello.txt"
    target.write_bytes(b"old\n")

    patch_dir = tmp_path / "patches"
    patch_dir.mkdir()

    patch_data = (
        b"--- hello.txt\n"
        b"+++ hello.txt\n"
        b"@@ -1 +1 @@\n"
        b"-old\n"
        b"+new\n"
    )

    patch_path = patch_dir / "change.patch"
    patch_path.write_bytes(patch_data)

    patch = discover_patches(patch_dir)[0]
    calls = []

    def simulated_run(command, **kwargs):
        calls.append(command)

        assert command[0] == "patch"
        assert "--dry-run" in command
        assert "-p0" in command
        assert kwargs["cwd"] == workspace
        assert kwargs["input"] == patch_data
        assert kwargs["capture_output"] is True
        assert kwargs["check"] is False
        assert kwargs["timeout"] == 30.0

        return CompletedProcess(
            command, 0, b"", b""
        )

    monkeypatch.setattr(
        "app.services.patch_manager.service.subprocess.run",
        simulated_run,
    )

    assert check_patch(patch, workspace) == 0
    assert len(calls) == 1
    assert target.read_bytes() == b"old\n"
    assert patch_path.read_bytes() == patch_data
    assert list(workspace.iterdir()) == [target]


# === S3 PATCH SECURITY TESTS ===


def _security_patch(tmp_path, text):
    patch_dir = tmp_path / "patches"
    patch_dir.mkdir()
    path = patch_dir / "security.patch"
    path.write_text(text, encoding="utf-8")
    return discover_patches(patch_dir)[0]


def test_rejects_absolute_patch_target(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch = _security_patch(
        tmp_path,
        "--- /tmp/outside.txt\n"
        "+++ /tmp/outside.txt\n"
        "@@ -0,0 +1 @@\n"
        "+unsafe\n",
    )

    with pytest.raises(PatchManagerError):
        detect_strip_level(patch, workspace)


def test_rejects_traversal_after_p1(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch = _security_patch(
        tmp_path,
        "--- a/../../outside.txt\n"
        "+++ b/../../outside.txt\n"
        "@@ -0,0 +1 @@\n"
        "+unsafe\n",
    )

    with pytest.raises(PatchManagerError):
        detect_strip_level(patch, workspace)


def test_rejects_symlinked_target(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    outside = tmp_path / "outside.txt"
    outside.write_text("original\n")

    (workspace / "target.txt").symlink_to(outside)

    patch = _security_patch(
        tmp_path,
        "--- target.txt\n"
        "+++ target.txt\n"
        "@@ -1 +1 @@\n"
        "-original\n"
        "+modified\n",
    )

    with pytest.raises(PatchManagerError):
        check_patch(patch, workspace)

    assert outside.read_text() == "original\n"


def test_rejects_symlinked_parent_directory(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "target.txt").write_text("original\n")

    (workspace / "linked").symlink_to(outside)

    patch = _security_patch(
        tmp_path,
        "--- linked/target.txt\n"
        "+++ linked/target.txt\n"
        "@@ -1 +1 @@\n"
        "-original\n"
        "+modified\n",
    )

    with pytest.raises(PatchManagerError):
        check_patch(patch, workspace)

    assert (outside / "target.txt").read_text() == "original\n"


def test_rejects_git_rename_outside_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch = _security_patch(
        tmp_path,
        "diff --git a/safe.txt b/../../outside.txt\n"
        "similarity index 100%\n"
        "rename from safe.txt\n"
        "rename to ../../outside.txt\n",
    )

    with pytest.raises(PatchManagerError):
        check_patch(patch, workspace)


def test_rejects_git_symlink_creation(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch = _security_patch(
        tmp_path,
        "diff --git a/link.txt b/link.txt\n"
        "new file mode 120000\n"
        "index 0000000..1234567\n"
        "--- /dev/null\n"
        "+++ b/link.txt\n"
        "@@ -0,0 +1 @@\n"
        "+../../outside.txt\n",
    )

    with pytest.raises(PatchManagerError):
        check_patch(patch, workspace)


def test_rejects_unsafe_target_after_valid_target(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "safe.txt").write_text("original\n")

    patch = _security_patch(
        tmp_path,
        "--- safe.txt\n"
        "+++ safe.txt\n"
        "@@ -1 +1 @@\n"
        "-original\n"
        "+changed\n"
        "--- ../outside.txt\n"
        "+++ ../outside.txt\n",
    )

    with pytest.raises(PatchManagerError):
        detect_strip_level(patch, workspace)

    assert (workspace / "safe.txt").read_text() == "original\n"


@pytest.mark.parametrize("metadata", [
    "rename to ../../outside.txt",
    "copy to ../../outside.txt",
    "rename from /tmp/outside.txt",
    "copy from /tmp/outside.txt",
])
def test_rejects_unsafe_git_metadata(
    tmp_path, monkeypatch, metadata
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch = _security_patch(
        tmp_path,
        "diff --git a/safe.txt b/safe.txt\n"
        + metadata + "\n",
    )

    def forbidden_subprocess(*args, **kwargs):
        pytest.fail("External patch process must not start.")

    monkeypatch.setattr(
        "app.services.patch_manager.service.subprocess.run",
        forbidden_subprocess,
    )

    with pytest.raises(PatchManagerError):
        check_patch(patch, workspace)


def test_patch_header_with_timestamp(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "safe.txt").write_text("original\n")

    patch = _security_patch(
        tmp_path,
        "--- safe.txt\t2026-01-01 12:00:00\n"
        "+++ safe.txt\t2026-01-01 12:00:00\n",
    )

    assert detect_strip_level(patch, workspace) == 0


@pytest.mark.parametrize("target", [
    '"safe.txt"',
    "folder name/file.txt",
    "folder\\file.txt",
    "",
])
def test_rejects_ambiguous_patch_header(tmp_path, target):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch = _security_patch(
        tmp_path,
        f"--- {target}\n"
        f"+++ {target}\n",
    )

    with pytest.raises(PatchManagerError):
        detect_strip_level(patch, workspace)


@pytest.mark.parametrize("binary", [False, True])
def test_passes_validated_patch_bytes(
    tmp_path, monkeypatch, binary
):
    from subprocess import CompletedProcess

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "safe.txt").write_text("original\n")

    content = (
        "--- a/safe.txt\n"
        "+++ b/safe.txt\n"
        "@@ -1 +1 @@\n"
        "-original\n"
        "+changed\n"
    )

    if binary:
        content += _valid_binary_patch()

    patch = _security_patch(tmp_path, content)
    expected = patch.path.read_bytes()
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)

        assert kwargs["input"] == expected
        assert kwargs["cwd"] == workspace
        assert str(patch.path) not in command

        if binary:
            assert command[0:3] == [
                "git", "apply", "--check"
            ]
            assert command[-1] == "-"
        else:
            assert command[0] == "patch"
            assert "--dry-run" in command

        return CompletedProcess(
            command, 0, b"", b""
        )

    monkeypatch.setattr(
        "app.services.patch_manager.service.subprocess.run",
        fake_run,
    )

    assert check_patch(patch, workspace) == 1
    assert len(calls) == 1
    assert (workspace / "safe.txt").read_text() == "original\n"


@pytest.mark.parametrize("target", [
    "a/.git/config",
    "a/.svn/entries",
    "a/.hg/hgrc",
    "a/.GIT/config",
    "a/subdir/.git/config",
])
def test_rejects_repository_metadata(
    tmp_path, monkeypatch, target
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch = _security_patch(
        tmp_path,
        f"--- {target}\n"
        f"+++ {target}\n",
    )

    def forbidden(*args, **kwargs):
        pytest.fail("External process must not start.")

    monkeypatch.setattr(
        "app.services.patch_manager.service.subprocess.run",
        forbidden,
    )

    with pytest.raises(
        PatchManagerError,
        match="Protected repository metadata",
    ):
        check_patch(patch, workspace)


def test_rejects_hardlinked_patch_target(tmp_path):
    import os

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    outside = tmp_path / "outside.txt"
    outside.write_text("original\n")

    os.link(outside, workspace / "target.txt")

    patch = _security_patch(
        tmp_path,
        "--- target.txt\n"
        "+++ target.txt\n",
    )

    with pytest.raises(
        PatchManagerError, match="Hardlink"
    ):
        detect_strip_level(patch, workspace)

    assert outside.read_text() == "original\n"


def test_rejects_special_patch_target(tmp_path):
    import os

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    os.mkfifo(workspace / "target.txt")

    patch = _security_patch(
        tmp_path,
        "--- target.txt\n"
        "+++ target.txt\n",
    )

    with pytest.raises(
        PatchManagerError, match="Non-regular"
    ):
        detect_strip_level(patch, workspace)


@pytest.mark.parametrize("initial_binary", [False, True])
def test_uses_current_patch_type(
    tmp_path, monkeypatch, initial_binary
):
    from subprocess import CompletedProcess

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "safe.txt").write_text("old\n")

    content = (
        "--- a/safe.txt\n"
        "+++ b/safe.txt\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )

    marker = _valid_binary_patch()

    patch = _security_patch(
        tmp_path,
        content + (marker if initial_binary else ""),
    )

    assert patch.binary is initial_binary

    updated_content = content + (
        "" if initial_binary else marker
    )

    patch.path.write_text(updated_content)

    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)

        expected_tool = (
            "patch" if initial_binary else "git"
        )

        assert command[0] == expected_tool
        assert kwargs["input"] == updated_content.encode()

        return CompletedProcess(
            command, 0, b"", b""
        )

    monkeypatch.setattr(
        "app.services.patch_manager.service.subprocess.run",
        fake_run,
    )

    assert check_patch(patch, workspace) == 1
    assert len(calls) == 1
    assert (workspace / "safe.txt").read_text() == "old\n"


@pytest.mark.parametrize("binary", [False, True])
def test_prepare_patch_execution_plan(
    tmp_path, monkeypatch, binary
):
    from dataclasses import FrozenInstanceError
    from app.services.patch_manager.service import prepare_patch

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "safe.txt").write_text("old\n")

    content = (
        "--- a/safe.txt\n"
        "+++ b/safe.txt\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )

    if binary:
        content += _valid_binary_patch()

    patch = _security_patch(tmp_path, content)

    def forbidden(*args, **kwargs):
        pytest.fail("External process must not start.")

    monkeypatch.setattr(
        "app.services.patch_manager.service.subprocess.run",
        forbidden,
    )

    plan = prepare_patch(patch, workspace)

    assert plan.name == patch.name
    assert plan.workspace == workspace
    assert plan.data == content.encode()
    assert plan.strip == 1
    assert plan.binary is binary

    check_command = plan.command(dry_run=True)
    apply_command = plan.command(dry_run=False)

    if binary:
        assert check_command == [
            "git", "apply", "--check", "-p1", "-"
        ]
        assert apply_command == [
            "git", "apply", "-p1", "-"
        ]
    else:
        assert "--dry-run" in check_command
        assert "--dry-run" not in apply_command
        assert apply_command[0] == "patch"

    with pytest.raises(FrozenInstanceError):
        plan.strip = 0

    patch.path.write_text("changed patch content")

    assert plan.data == content.encode()
    assert (workspace / "safe.txt").read_text() == "old\n"


@pytest.mark.parametrize(
    "pattern, expected",
    [
        ("*", ["emu.patch", "fix-a.patch", "fix-b.patch"]),
        ("*.patch", ["emu.patch", "fix-a.patch", "fix-b.patch"]),
        ("emu", ["emu.patch"]),
        ("emu.patch", ["emu.patch"]),
        ("fix-*", ["fix-a.patch", "fix-b.patch"]),
        ("fix-?", ["fix-a.patch", "fix-b.patch"]),
        ("missing", []),
    ],
)
def test_select_patches(tmp_path, pattern, expected):
    from app.services.patch_manager.service import select_patches

    for name in ("fix-b.patch", "emu.patch", "fix-a.patch"):
        (tmp_path / name).write_text("test patch\n")

    (tmp_path / "no.patch").touch()

    patches = discover_patches(tmp_path)
    selected = select_patches(patches, pattern)

    assert [patch.name for patch in selected] == expected


@pytest.mark.parametrize("pattern", [
    "",
    "../*",
    "/tmp/*",
    "folder/*.patch",
    "folder\\*.patch",
    "bad\npattern",
])
def test_rejects_unsafe_patch_filter(pattern):
    from app.services.patch_manager.service import select_patches

    with pytest.raises(PatchManagerError):
        select_patches([], pattern)


@pytest.mark.parametrize("binary", [False, True])
def test_describe_patch_plan(
    tmp_path, monkeypatch, binary
):
    import hashlib
    import json

    from app.services.patch_manager.service import (
        prepare_patch,
        describe_patch_plan,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "safe.txt").write_text("old\n")

    content = (
        "--- a/safe.txt\n"
        "+++ b/safe.txt\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )

    if binary:
        content += _valid_binary_patch()

    patch = _security_patch(tmp_path, content)

    def forbidden(*args, **kwargs):
        pytest.fail("External process must not start.")

    monkeypatch.setattr(
        "app.services.patch_manager.service.subprocess.run",
        forbidden,
    )

    plan = prepare_patch(patch, workspace)
    report = describe_patch_plan(plan)

    assert report["name"] == patch.name
    assert report["type"] == (
        "binary" if binary else "text"
    )
    assert report["strip_level"] == 1
    assert report["size_bytes"] == len(content.encode())
    assert report["sha256"] == hashlib.sha256(
        content.encode()
    ).hexdigest()
    assert report["status"] == "prepared"

    assert json.loads(json.dumps(report)) == report

    patch.path.write_text("changed content")

    assert describe_patch_plan(plan) == report
    assert (workspace / "safe.txt").read_text() == "old\n"


def test_rejects_replaced_patch_symlink(tmp_path):
    from app.services.patch_manager.service import prepare_patch

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch = _security_patch(tmp_path, "original\n")

    outside = tmp_path / "outside.txt"
    outside.write_text("protected\n")

    patch.path.unlink()
    patch.path.symlink_to(outside)

    with pytest.raises(PatchManagerError):
        prepare_patch(patch, workspace)

    assert outside.read_text() == "protected\n"


def test_rejects_replaced_patch_fifo(tmp_path):
    import os
    from app.services.patch_manager.service import prepare_patch

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch = _security_patch(tmp_path, "original\n")

    patch.path.unlink()
    os.mkfifo(patch.path)

    with pytest.raises(
        PatchManagerError, match="regular file"
    ):
        prepare_patch(patch, workspace)


def test_rejects_oversized_patch(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.services.patch_manager.service.MAX_PATCH_BYTES",
        16,
    )

    (tmp_path / "large.patch").write_bytes(b"x" * 17)

    with pytest.raises(
        PatchManagerError, match="maximum file size"
    ):
        discover_patches(tmp_path)


def test_rejects_hardlinked_patch_file(tmp_path):
    import os

    original = tmp_path / "original.txt"
    original.write_text("protected\n")

    os.link(original, tmp_path / "linked.patch")

    with pytest.raises(
        PatchManagerError, match="Hardlinked"
    ):
        discover_patches(tmp_path)

    assert original.read_text() == "protected\n"


def test_accepts_patch_at_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.services.patch_manager.service.MAX_PATCH_BYTES",
        16,
    )

    (tmp_path / "valid.patch").write_bytes(b"x" * 16)

    patches = discover_patches(tmp_path)

    assert len(patches) == 1
    assert patches[0].name == "valid.patch"


def test_rejects_symlinked_patch_parent(tmp_path):
    actual = tmp_path / "actual"
    actual.mkdir()

    (actual / "valid.patch").write_text("patch content\n")

    linked = tmp_path / "linked"
    linked.symlink_to(actual, target_is_directory=True)

    with pytest.raises(PatchManagerError):
        discover_patches(linked)


def test_rejects_nested_symlinked_patch_parent(tmp_path):
    actual = tmp_path / "actual"
    actual.mkdir()

    nested = actual / "patches"
    nested.mkdir()

    (nested / "valid.patch").write_text("patch content\n")

    linked = tmp_path / "linked"
    linked.symlink_to(actual, target_is_directory=True)

    with pytest.raises(
        PatchManagerError, match="Cannot safely read patch"
    ):
        discover_patches(linked / "patches")


def test_rejects_replaced_patch_parent(tmp_path):
    from app.services.patch_manager.service import prepare_patch

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch = _security_patch(tmp_path, "original\n")

    parent = patch.path.parent
    moved = tmp_path / "moved-patches"

    parent.rename(moved)
    parent.symlink_to(moved, target_is_directory=True)

    with pytest.raises(PatchManagerError):
        prepare_patch(patch, workspace)


def test_accepts_regular_nested_patch_directory(tmp_path):
    nested = tmp_path / "first" / "second" / "patches"
    nested.mkdir(parents=True)

    (nested / "valid.patch").write_text("patch content\n")

    patches = discover_patches(nested)

    assert len(patches) == 1
    assert patches[0].name == "valid.patch"


def test_rejects_patch_parent_traversal(tmp_path):
    from app.services.patch_manager.service import _read_patch_bytes

    nested = tmp_path / "nested"
    nested.mkdir()

    (tmp_path / "valid.patch").write_text("patch content\n")

    with pytest.raises(
        PatchManagerError, match="Unsafe patch file path"
    ):
        _read_patch_bytes(
            nested / ".." / "valid.patch"
        )


def test_header_like_hunk_content(tmp_path, monkeypatch):
    from app.services.patch_manager.service import prepare_patch

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    target = workspace / "safe.txt"
    target.write_text("-- ordinary content\n")

    patch = _security_patch(
        tmp_path,
        "--- a/safe.txt\n"
        "+++ b/safe.txt\n"
        "@@ -1 +1 @@\n"
        "--- ordinary content\n"
        "+++ ordinary content\n",
    )

    def forbidden(*args, **kwargs):
        pytest.fail("External process must not start.")

    monkeypatch.setattr(
        "app.services.patch_manager.service.subprocess.run",
        forbidden,
    )

    plan = prepare_patch(patch, workspace)

    assert plan.strip == 1
    assert plan.binary is False
    assert target.read_text() == "-- ordinary content\n"


def test_binary_marker_inside_hunk(tmp_path):
    from app.services.patch_manager.service import prepare_patch

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "safe.txt").write_text("old\n")

    patch = _security_patch(
        tmp_path,
        "--- a/safe.txt\n"
        "+++ b/safe.txt\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+GIT binary patch\n",
    )

    plan = prepare_patch(patch, workspace)

    assert plan.binary is False
    assert plan.command()[0] == "patch"


@pytest.mark.parametrize("content", [
    "--- a/safe.txt\n+++ b/safe.txt\n@@ invalid @@\n",
    "--- a/safe.txt\n+++ b/safe.txt\n@@ -1 +1 @@\n-old\n",
    "--- a/safe.txt\n+++ b/safe.txt\n@@ -1 +1 @@\ninvalid\n",
    "--- a/safe.txt\n+++ b/safe.txt\n\x00",
])
def test_rejects_malformed_hunk_before_execution(
    tmp_path, monkeypatch, content
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "safe.txt").write_text("old\n")

    patch = _security_patch(tmp_path, content)

    def forbidden(*args, **kwargs):
        pytest.fail("External process must not start.")

    monkeypatch.setattr(
        "app.services.patch_manager.service.subprocess.run",
        forbidden,
    )

    with pytest.raises(PatchManagerError):
        check_patch(patch, workspace)

    assert (workspace / "safe.txt").read_text() == "old\n"


@pytest.mark.parametrize("mode", [
    "100644",
    "100755",
])
def test_accepts_regular_git_modes(mode):
    from app.services.patch_manager.service import (
        _validate_git_modes,
    )

    _validate_git_modes((
        f"new file mode {mode}",
        f"deleted file mode {mode}",
        f"old mode {mode}",
        f"new mode {mode}",
        f"index abc1234..def5678 {mode}",
    ))


@pytest.mark.parametrize("mode", [
    "120000",
    "160000",
    "040000",
    "100600",
    "100777",
    "invalid",
])
@pytest.mark.parametrize("prefix", [
    "new file mode ",
    "deleted file mode ",
    "old mode ",
    "new mode ",
])
def test_rejects_unsupported_git_modes(mode, prefix):
    from app.services.patch_manager.service import (
        _validate_git_modes,
    )

    with pytest.raises(
        PatchManagerError,
        match="Unsupported Git file mode",
    ):
        _validate_git_modes((prefix + mode,))


@pytest.mark.parametrize("mode", [
    "120000",
    "160000",
    "040000",
])
def test_rejects_unsafe_git_index_modes(
    tmp_path, monkeypatch, mode
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "safe.txt").write_text("old\n")

    patch = _security_patch(
        tmp_path,
        "diff --git a/safe.txt b/safe.txt\n"
        f"index abc1234..def5678 {mode}\n"
        "--- a/safe.txt\n"
        "+++ b/safe.txt\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n",
    )

    def forbidden(*args, **kwargs):
        pytest.fail("External process must not start.")

    monkeypatch.setattr(
        "app.services.patch_manager.service.subprocess.run",
        forbidden,
    )

    with pytest.raises(
        PatchManagerError,
        match="Unsupported Git file mode",
    ):
        check_patch(patch, workspace)


@pytest.mark.parametrize("line", [
    "index invalid",
    "index abc1234..def5678 invalid",
    "index abc1234..def5678 100644 extra",
])
def test_rejects_malformed_git_index_metadata(line):
    from app.services.patch_manager.service import (
        _validate_git_modes,
    )

    with pytest.raises(
        PatchManagerError,
        match="Invalid Git index metadata",
    ):
        _validate_git_modes((line,))


def test_prepare_normalized_patch(tmp_path):
    import hashlib
    from app.services.patch_manager.service import (
        prepare_patch, describe_patch_plan,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "safe.txt").write_text("old\n\n")

    patch = _security_patch(
        tmp_path,
        "--- a/safe.txt\n"
        "+++ b/safe.txt\n"
        "@@ -1,2 +1,2 @@\n"
        "-old\n"
        "+new\n"
        "\n",
    )

    original = patch.path.read_bytes()
    plan = prepare_patch(patch, workspace)
    report = describe_patch_plan(plan)

    assert plan.normalized_lines == (6,)
    assert plan.data == original[:-1] + b" \n"
    assert plan.original_sha256 == hashlib.sha256(
        original
    ).hexdigest()
    assert report["original_sha256"] != report["execution_sha256"]
    assert report["execution_sha256"] == hashlib.sha256(
        plan.data
    ).hexdigest()
    assert report["normalized"] is True
    assert report["normalized_lines"] == [6]
    assert report["normalization_count"] == 1
    assert report["sha256"] == report["execution_sha256"]
    assert patch.path.read_bytes() == original


def test_regular_patch_hashes_are_identical(tmp_path):
    from app.services.patch_manager.service import (
        prepare_patch, describe_patch_plan,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "safe.txt").write_text("old\n")

    patch = _security_patch(
        tmp_path,
        "--- a/safe.txt\n"
        "+++ b/safe.txt\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n",
    )

    plan = prepare_patch(patch, workspace)
    report = describe_patch_plan(plan)

    assert report["original_sha256"] == report["execution_sha256"]
    assert report["normalized"] is False
    assert report["normalized_lines"] == []
    assert report["normalization_count"] == 0


def test_check_uses_normalized_patch_bytes(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    target = workspace / "safe.txt"
    target.write_text("old\n\n")

    patch = _security_patch(
        tmp_path,
        "--- a/safe.txt\n"
        "+++ b/safe.txt\n"
        "@@ -1,2 +1,2 @@\n"
        "-old\n"
        "+new\n"
        "\n",
    )

    original = patch.path.read_bytes()
    calls = []

    def simulated_run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(
            returncode=0,
            stdout=b"",
            stderr=b"",
        )

    monkeypatch.setattr(
        "app.services.patch_manager.service.subprocess.run",
        simulated_run,
    )

    assert check_patch(patch, workspace) == 1
    assert len(calls) == 1

    command, kwargs = calls[0]

    assert "--dry-run" in command
    assert kwargs["input"] == original[:-1] + b" \n"
    assert kwargs["input"] != original
    assert patch.path.read_bytes() == original
    assert target.read_text() == "old\n\n"


def _valid_binary_patch():
    """Create synthetic Git binary patch test data."""
    import base64
    import zlib

    def block(data):
        compressed = zlib.compress(data)
        lines = [f"literal {len(data)}"]

        for offset in range(0, len(compressed), 52):
            chunk = compressed[offset:offset + 52]
            size = len(chunk)

            if size <= 26:
                prefix = chr(ord("A") + size - 1)
            else:
                prefix = chr(ord("a") + size - 27)

            lines.append(
                prefix
                + base64.b85encode(
                    chunk, pad=True
                ).decode("ascii")
            )

        return "\n".join(lines) + "\n\n"

    return (
        "diff --git a/test.bin b/test.bin\n"
        "new file mode 100644\n"
        "GIT binary patch\n"
        + block(b"binary test data")
        + block(b"")
    )


def test_service_binary_section_report(tmp_path):
    import hashlib
    import json

    from app.services.patch_manager.service import (
        prepare_patch,
        describe_patch_plan,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch = _security_patch(
        tmp_path,
        _valid_binary_patch(),
    )

    plan = prepare_patch(patch, workspace)
    report = describe_patch_plan(plan)

    assert plan.binary is True
    assert len(plan.binary_sections) == 1

    assert report["binary_section_count"] == 1
    assert report["binary_block_count"] == 2

    section = report["binary_sections"][0]

    assert section["forward"]["kind"] == "literal"
    assert section["forward"]["target_size"] == 16

    assert section["forward"]["sha256"] == (
        hashlib.sha256(b"binary test data").hexdigest()
    )

    assert section["reverse"]["target_size"] == 0
    assert json.loads(json.dumps(report)) == report

    assert list(workspace.iterdir()) == []


def test_service_text_patch_has_no_binary_sections(tmp_path):
    from app.services.patch_manager.service import (
        prepare_patch,
        describe_patch_plan,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "safe.txt").write_text("old\n")

    patch = _security_patch(
        tmp_path,
        "--- a/safe.txt\n"
        "+++ b/safe.txt\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n",
    )

    plan = prepare_patch(patch, workspace)
    report = describe_patch_plan(plan)

    assert plan.binary is False
    assert plan.binary_sections == ()
    assert report["binary_section_count"] == 0
    assert report["binary_block_count"] == 0
    assert report["binary_sections"] == []


@pytest.mark.parametrize(
    "payload",
    [
        "GIT binary patch\n",
        "GIT binary patch\nliteral 3\n\n",
        "GIT binary patch\nliteral 3\nA~~~~~\n\n",
        "GIT binary patch\nliteral 999999999\nA00000\n\n",
    ],
)
def test_service_rejects_invalid_binary_data(
    tmp_path, monkeypatch, payload
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    patch = _security_patch(
        tmp_path,
        "diff --git a/test.bin b/test.bin\n"
        + payload,
    )

    def forbidden(*args, **kwargs):
        pytest.fail("External process must not start.")

    monkeypatch.setattr(
        "app.services.patch_manager.service.subprocess.run",
        forbidden,
    )

    with pytest.raises(
        PatchManagerError,
        match="Invalid binary patch",
    ):
        check_patch(patch, workspace)

    assert list(workspace.iterdir()) == []

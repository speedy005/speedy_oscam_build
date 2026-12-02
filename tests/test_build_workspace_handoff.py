"""Offline checks for Build Center workspace handoff."""

from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1] / "app/frontend/js"

BUILD = (ROOT / "build-center.js").read_text()
PATCH = (ROOT / "patch-center.js").read_text()


def test_workspace_handoff_exported():
    assert "return { initialize, refresh, selectWorkspace };" in PATCH


def test_build_passes_selected_workspace():
    assert "window.patchCenter.selectWorkspace(active.build_id)" in BUILD


def test_workspace_handoff_before_navigation():
    start = BUILD.index("window.patchCenter.selectWorkspace(active.build_id)")
    end = BUILD.index('navigate("patches");', start)
    assert start < end


@pytest.mark.parametrize("guard", [
    "busy ||",
    'typeof buildId !== "string"',
    "!/^[0-9a-f]{32}$/.test(buildId)",
])
def test_handoff_guards(guard):
    function = PATCH.split("function selectWorkspace(buildId)", 1)[1]
    function = function.split("function initialize()", 1)[0]
    assert guard in function


def test_pending_workspace():
    assert "requestedWorkspaceId = buildId;" in PATCH


def test_previous_workspace_cleared():
    assert 'requestedWorkspaceId = buildId;\n        workspaceId = "";' in PATCH


def test_pending_workspace_consumed():
    assert "workspaceId = requestedWorkspaceId;" in PATCH
    assert "requestedWorkspaceId = null;" in PATCH


def test_unavailable_workspace_cleared():
    assert 'if (!activeWorkspace()) workspaceId = "";' in PATCH


def test_running_workspace_required():
    assert 'item.status === "running"' in PATCH


def test_prepared_workspace_required():
    assert "item.workspace_prepared === true" in PATCH


def test_no_automatic_patch_execution():
    function = PATCH.split("function selectWorkspace(buildId)", 1)[1]
    function = function.split("function initialize()", 1)[0]

    assert "request(" not in function
    assert "workspaceOperation(" not in function
    assert "fetch(" not in function

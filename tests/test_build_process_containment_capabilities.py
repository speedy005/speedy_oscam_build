"""Offline tests for passive containment diagnostics."""

import os

import pytest

from app.core import process_containment_capabilities as module


@pytest.fixture
def environment(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    root = tmp_path / "cgroup"
    current = root / "non-systemd"

    (proc / "self").mkdir(parents=True)
    current.mkdir(parents=True)

    membership = proc / "self/cgroup"
    membership.write_text("0::/non-systemd\n")

    (root / "cgroup.controllers").write_text(
        "cpu memory pids"
    )

    for name in (
        "cgroup.procs",
        "cgroup.kill",
        "cgroup.events",
    ):
        (current / name).write_text("")

    monkeypatch.setattr(
        module.os, "access", lambda path, mode: True
    )

    def inspect():
        return module.inspect_containment_capabilities(
            proc_root=proc,
            cgroup_root=root,
        )

    return inspect, membership, root, current


def test_candidate_never_proves_containment(environment):
    inspect, _, _, _ = environment
    result = inspect()

    assert result.status == "candidate"
    assert result.containment_verified is False


@pytest.mark.parametrize("name", [
    "non-systemd",
    "cgroup.procs",
    "cgroup.kill",
    "cgroup.events",
])
def test_missing_permission(
    environment, monkeypatch, name
):
    inspect, _, _, _ = environment

    monkeypatch.setattr(
        module.os,
        "access",
        lambda path, mode: path.name != name,
    )

    result = inspect()

    assert result.status == "insufficient_permissions"
    assert result.containment_verified is False


@pytest.mark.parametrize("content,status", [
    ("1:cpu:/legacy\n", "unified_membership_unavailable"),
    ("0::relative\n", "invalid_membership"),
    ("0::/../outside\n", "invalid_membership"),
    ("0::/one\n0::/two\n", "invalid_membership"),
])
def test_invalid_membership(
    environment, content, status
):
    inspect, membership, _, _ = environment
    membership.write_text(content)

    assert inspect().status == status


def test_missing_v2_controller_file(environment):
    inspect, _, root, _ = environment
    (root / "cgroup.controllers").unlink()

    assert inspect().status == "cgroup_v2_unavailable"


def test_missing_membership_file(environment):
    inspect, membership, _, _ = environment
    membership.unlink()

    assert inspect().status == "inspection_unavailable"


def test_diagnostics_preserve_all_files(environment):
    inspect, _, root, _ = environment

    def snapshot():
        return {
            str(path.relative_to(root)): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }

    before = snapshot()

    inspect()

    assert snapshot() == before

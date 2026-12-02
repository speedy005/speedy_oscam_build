"""Fail-closed installation plan contract regression."""

from types import SimpleNamespace

import pytest

from app.core.update_guard import UPDATE_PENDING

from installer import installation_startup_guard as guard


@pytest.fixture
def plan_fixture(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)

    program = tmp_path / "speedy_oscam_build"
    control = tmp_path / "control"

    plan = SimpleNamespace(
        layout=SimpleNamespace(
            program_root=program,
            runtime_root=runtime,
        ),
        control_root=control,
        version="1.0.0",
        status="not_installed",
    )

    monkeypatch.setattr(
        guard,
        "plan_installation",
        lambda *args, **kwargs: plan,
    )

    return tmp_path, runtime, plan


@pytest.mark.parametrize(
    "damage",
    [
        "missing_runtime",
        "missing_layout",
        "null_layout",
        "null_runtime",
        "string_runtime",
        "integer_runtime",
        "relative_runtime",
        "root_runtime",
    ],
)
def test_invalid_plan_blocks(plan_fixture, damage):
    root, runtime, plan = plan_fixture

    if damage == "missing_runtime":
        del plan.layout.runtime_root

    elif damage == "missing_layout":
        del plan.layout

    elif damage == "null_layout":
        plan.layout = None

    elif damage == "null_runtime":
        plan.layout.runtime_root = None

    elif damage == "string_runtime":
        plan.layout.runtime_root = str(runtime)

    elif damage == "integer_runtime":
        plan.layout.runtime_root = 1

    elif damage == "relative_runtime":
        plan.layout.runtime_root = type(root)("relative")

    elif damage == "root_runtime":
        plan.layout.runtime_root = type(root)("/")

    decision = guard.inspect_startup_permission(root)

    assert decision.status == "blocked"
    assert decision.reason == (
        "update_recovery_state_unavailable"
    )
    assert decision.startup_authorized is False
    assert decision.production_authorized is False

    with pytest.raises(
        guard.InstallationStartupRefused,
        match="update_recovery_state_unavailable",
    ):
        guard.require_installation_startup(root)

    assert not plan.control_root.exists()
    assert not list(runtime.iterdir())


def test_valid_plan_without_marker(plan_fixture):
    root, runtime, plan = plan_fixture

    decision = guard.inspect_startup_permission(root)

    assert decision.status == "not_installed"
    assert decision.reason == "installation_required"
    assert decision.startup_authorized is False
    assert decision.production_authorized is False

    assert not plan.control_root.exists()
    assert not list(runtime.iterdir())


def test_valid_plan_with_marker(plan_fixture):
    root, runtime, plan = plan_fixture

    marker = runtime / UPDATE_PENDING
    marker.write_bytes(b"pending update")

    before = marker.lstat()

    decision = guard.inspect_startup_permission(root)

    assert decision.status == "blocked"
    assert decision.reason == "update_recovery_required"
    assert decision.startup_authorized is False
    assert decision.production_authorized is False

    with pytest.raises(
        guard.InstallationStartupRefused,
        match="update_recovery_required",
    ):
        guard.require_installation_startup(root)

    after = marker.lstat()

    assert marker.read_bytes() == b"pending update"
    assert before.st_ino == after.st_ino
    assert before.st_mtime_ns == after.st_mtime_ns
    assert before.st_ctime_ns == after.st_ctime_ns

    assert not plan.control_root.exists()

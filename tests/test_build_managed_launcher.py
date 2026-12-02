"""Managed launcher status and startup protection regression."""

import json

import pytest

from installer import managed_launcher as launcher

from installer.installation_startup_guard import (
    StartupDecision,
)


@pytest.mark.parametrize(
    "status,reason,action,exit_code",
    [
        (
            "not_installed",
            "installation_required",
            "install",
            10,
        ),
        (
            "verification_required",
            "production_receipt_required",
            "verify",
            11,
        ),
        (
            "verification_required",
            "receipt_not_production_authorized",
            "verify",
            11,
        ),
        (
            "repair_required",
            "installation_failed",
            "repair",
            12,
        ),
        (
            "repair_required",
            "installation_interrupted",
            "repair",
            12,
        ),
        (
            "repair_required",
            "receipt_version_mismatch",
            "repair",
            12,
        ),
        (
            "blocked",
            "invalid_installation_receipt",
            "blocked",
            13,
        ),
        (
            "blocked",
            "simulation_not_authorized",
            "blocked",
            13,
        ),
    ],
)
def test_managed_status(
    tmp_path,
    monkeypatch,
    capsys,
    status,
    reason,
    action,
    exit_code,
):
    decision = StartupDecision(
        status=status,
        reason=reason,
        version="1.0.0",
    )

    monkeypatch.setattr(
        launcher,
        "inspect_startup_permission",
        lambda *args, **kwargs: decision,
    )

    result = launcher.main([
        "--patch-manager-root",
        str(tmp_path),
        "--status",
    ])

    assert result == exit_code

    document = json.loads(
        capsys.readouterr().out
    )

    assert document["schema"] == 1
    assert document["status"] == status
    assert document["reason"] == reason
    assert document["action"] == action
    assert document["version"] == "1.0.0"

    for field in (
        "startup_authorized",
        "production_authorized",
        "startup_performed",
        "installation_performed",
        "network_performed",
    ):
        assert document[field] is False


@pytest.mark.parametrize(
    "decision",
    [
        None,
        {},
        StartupDecision(
            status="unknown",
            reason="unknown",
        ),
        StartupDecision(
            status="verification_required",
            reason="unexpected",
            startup_authorized=True,
        ),
        StartupDecision(
            status="verification_required",
            reason="unexpected",
            production_authorized=True,
        ),
    ],
)
def test_unsupported_decision(
    tmp_path, monkeypatch, decision
):
    monkeypatch.setattr(
        launcher,
        "inspect_startup_permission",
        lambda *args, **kwargs: decision,
    )

    result = launcher.inspect_managed_launcher(
        tmp_path
    )

    assert result.status == "blocked"
    assert result.action == "blocked"
    assert result.reason == (
        "unsupported_startup_decision"
    )

    assert not result.startup_authorized
    assert not result.production_authorized


def test_real_missing_installation(tmp_path):
    parent = tmp_path / "patch-manager"
    parent.mkdir()

    home = tmp_path / "home"
    home.mkdir()

    runtime = tmp_path / "runtime"

    result = launcher.inspect_managed_launcher(
        parent,
        runtime_root=runtime,
        home=home,
    )

    assert result.status == "not_installed"
    assert result.action == "install"

    assert not tuple(parent.iterdir())
    assert not tuple(home.iterdir())
    assert not runtime.exists()


def test_real_missing_installation_start_refused(
    tmp_path, monkeypatch
):
    from app.core import installation_layout

    parent = tmp_path / "patch-manager"
    parent.mkdir()

    home = tmp_path / "home"
    home.mkdir()

    runtime = tmp_path / "runtime"

    monkeypatch.setattr(
        installation_layout,
        "_trusted_production_home",
        lambda: home,
    )

    with pytest.raises(
        launcher.ManagedLauncherError,
        match="Managed production startup blocked:",
    ) as blocked:
        launcher.require_managed_startup(
            parent,
            runtime_root=runtime,
            home=home,
        )

    assert isinstance(
        blocked.value.__cause__, FileNotFoundError
    )

    assert not tuple(parent.iterdir())
    assert not tuple(home.iterdir())
    assert not runtime.exists()


def test_unexpected_guard_success_still_blocked(
    tmp_path, monkeypatch
):
    from app.core import installation_layout, update_guard
    from app.core.instance_lock import LOCK_FILENAME

    parent = tmp_path / "patch-manager"
    parent.mkdir(mode=0o700)

    home = tmp_path / "home"
    home.mkdir(mode=0o700)

    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)

    (runtime / LOCK_FILENAME).touch(mode=0o600)

    monkeypatch.setattr(
        installation_layout,
        "_trusted_production_home",
        lambda: home,
    )

    calls = []

    def simulated_update_guard(runtime_root):
        assert runtime_root == runtime
        calls.append("update_guard")

    def simulated_startup_guard(
        root, *, runtime_root, home
    ):
        assert root == parent
        assert runtime_root == runtime
        assert home == tmp_path / "home"
        calls.append("startup_guard")

        return StartupDecision(
            status="ready",
            reason="unexpected",
            startup_authorized=True,
            production_authorized=True,
        )

    monkeypatch.setattr(
        update_guard,
        "_require_production_runtime_clear",
        simulated_update_guard,
    )

    monkeypatch.setattr(
        launcher,
        "inspect_startup_permission",
        simulated_startup_guard,
    )

    def forbidden_local_startup(layout):
        pytest.fail(
            "Unexpected startup decision reached local verification"
        )

    monkeypatch.setattr(
        update_guard,
        "require_verified_local_startup",
        forbidden_local_startup,
    )

    with pytest.raises(
        launcher.ManagedLauncherError,
        match="^Verified local installation required[.]$",
    ):
        launcher.require_managed_startup(
            parent,
            runtime_root=runtime,
            home=home,
        )

    assert calls == ["update_guard", "startup_guard"]
    assert not tuple(parent.iterdir())
    assert not tuple(home.iterdir())
    assert set(runtime.iterdir()) == {
        runtime / LOCK_FILENAME
    }


def test_launcher_path_forwarding(
    tmp_path, monkeypatch
):
    parent = tmp_path / "patch-manager"
    runtime = tmp_path / "runtime"
    home = tmp_path / "home"

    def inspect(root, *, runtime_root, home):
        assert root == parent
        assert runtime_root == runtime
        assert home == tmp_path / "home"

        return StartupDecision(
            status="not_installed",
            reason="installation_required",
        )

    monkeypatch.setattr(
        launcher,
        "inspect_startup_permission",
        inspect,
    )

    result = launcher.inspect_managed_launcher(
        parent,
        runtime_root=runtime,
        home=home,
    )

    assert result.action == "install"


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--status"],
        ["--patch-manager-root", "/test"],
    ],
)
def test_required_cli_arguments(arguments):
    with pytest.raises(SystemExit) as error:
        launcher.main(arguments)

    assert error.value.code == 2


def test_verified_local_startup_guard_sequence(
    tmp_path, monkeypatch
):
    from app.core import installation_layout, update_guard
    from app.core.instance_lock import LOCK_FILENAME

    parent = tmp_path / "patch-manager"
    runtime = tmp_path / "runtime"
    home = tmp_path / "home"

    for path in (parent, runtime, home):
        path.mkdir(mode=0o700)

    (runtime / LOCK_FILENAME).touch(mode=0o600)

    monkeypatch.setattr(
        installation_layout,
        "_trusted_production_home",
        lambda: home,
    )

    calls = []

    real_runtime_guard = (
        update_guard._require_production_runtime_clear
    )

    def runtime_guard(root):
        assert root == runtime
        calls.append("runtime_guard")
        return real_runtime_guard(root)

    def inspect(root, *, runtime_root, home):
        assert root == parent
        assert runtime_root == runtime
        assert home == tmp_path / "home"

        calls.append("startup_inspection")

        return StartupDecision(
            status="verification_required",
            reason="local_installation_integrity_verified",
            version="1.0.0",
        )

    def local_guard(layout):
        assert layout.runtime_root == runtime
        calls.append("local_integrity_guard")

    def forbidden_legacy_guard(*args, **kwargs):
        pytest.fail("Legacy production guard invoked")

    monkeypatch.setattr(
        update_guard,
        "_require_production_runtime_clear",
        runtime_guard,
    )

    monkeypatch.setattr(
        launcher,
        "inspect_startup_permission",
        inspect,
    )

    monkeypatch.setattr(
        update_guard,
        "require_verified_local_startup",
        local_guard,
    )

    monkeypatch.setattr(
        update_guard,
        "require_production_update_clear",
        forbidden_legacy_guard,
    )

    result = launcher.require_managed_startup(
        parent,
        runtime_root=runtime,
        home=home,
    )

    assert result.runtime_root == runtime

    assert calls == [
        "runtime_guard",
        "startup_inspection",
        "local_integrity_guard",
    ]

    assert not tuple(parent.iterdir())
    assert not tuple(home.iterdir())

    assert set(runtime.iterdir()) == {
        runtime / LOCK_FILENAME
    }

    print("Local startup guard sequence: OK")
    print("Legacy production guard not invoked: OK")
    print("Simulated interface test only: OK")

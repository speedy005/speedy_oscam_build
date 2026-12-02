"""Offline tests for the protected standalone launcher."""

from types import SimpleNamespace
from unittest.mock import Mock
from app.core import build_runtime
from app.api.routes import builds

import pytest

from app import launcher
from app.core.instance_lock import (
    runtime_instance_lock,
    InstanceBusyError,
)


@pytest.fixture
def environment(monkeypatch, tmp_path):
    root = tmp_path / "runtime"
    root.mkdir()

    monkeypatch.setattr(
        launcher.config, "DATA_DIR", root
    )

    from app.core.runtime_layout import WRITABLE_DIRECTORIES

    for name in WRITABLE_DIRECTORIES:
        monkeypatch.setattr(
            launcher.config,
            name,
            root / name.lower(),
        )

    ensure = Mock()
    monkeypatch.setattr(
        launcher.config, "ensure_runtime_dirs", ensure
    )

    server = Mock()
    application = object()

    monitor = Mock()
    runner = Mock()
    runner.shutdown.return_value = 0

    coordinator = Mock()
    coordinator.runner = runner

    monkeypatch.setattr(
        build_runtime, "BuildLogMonitor",
        Mock(return_value=monitor),
    )
    monkeypatch.setattr(
        build_runtime, "BuildCoordinator",
        Mock(return_value=coordinator),
    )

    monkeypatch.setattr(builds, "_bound_runtime", None)
    monkeypatch.setattr(builds, "monitor", None)
    monkeypatch.setattr(builds, "coordinator", None)
    monkeypatch.setattr(builds, "runner", None)
    monkeypatch.setattr(builds, "_task_registry", None)

    def load(name):
        if name == "uvicorn":
            return SimpleNamespace(run=server)

        if name == "app.main":
            return SimpleNamespace(
                app=application,
                build_routes=builds,
            )

        raise AssertionError(name)

    importer = Mock(side_effect=load)

    monkeypatch.setattr(
        launcher,
        "importlib",
        SimpleNamespace(import_module=importer),
    )

    return SimpleNamespace(
        root=root,
        ensure=ensure,
        server=server,
        application=application,
        importer=importer,
        load=load,
    )


def assert_locked(root):
    with pytest.raises(InstanceBusyError):
        with runtime_instance_lock(root):
            pass


def test_lock_precedes_runtime_initialization(environment):
    environment.ensure.side_effect = (
        lambda: assert_locked(environment.root)
    )

    launcher.run_server()

    environment.ensure.assert_called_once()


def test_lock_precedes_application_import(environment):
    def load(name):
        assert_locked(environment.root)
        return environment.load(name)

    environment.importer.side_effect = load

    launcher.run_server()

    assert environment.importer.call_count == 2


def test_lock_held_during_server_lifetime(environment):
    def serve(*args, **kwargs):
        assert_locked(environment.root)

    environment.server.side_effect = serve

    launcher.run_server()

    environment.server.assert_called_once()


def test_duplicate_start_never_imports_application(environment):
    with runtime_instance_lock(environment.root):
        with pytest.raises(InstanceBusyError):
            launcher.run_server()

    environment.ensure.assert_not_called()
    environment.importer.assert_not_called()
    environment.server.assert_not_called()


def test_server_configuration(environment):
    launcher.run_server()

    environment.server.assert_called_once_with(
        environment.application,
        host="127.0.0.1",
        port=8765,
        workers=1,
        reload=False,
        lifespan="on",
    )


def test_release_after_server_shutdown(environment):
    launcher.run_server()

    with runtime_instance_lock(environment.root):
        pass


def test_release_after_server_exception(environment):
    environment.server.side_effect = RuntimeError(
        "Simulated server failure"
    )

    with pytest.raises(RuntimeError):
        launcher.run_server()

    with runtime_instance_lock(environment.root):
        pass


def test_release_after_import_exception(environment):
    environment.importer.side_effect = ImportError(
        "Simulated import failure"
    )

    with pytest.raises(ImportError):
        launcher.run_server()

    environment.server.assert_not_called()

    with runtime_instance_lock(environment.root):
        pass


def test_controlled_busy_exit(environment, capsys):
    with runtime_instance_lock(environment.root):
        assert launcher.main() == 1

    assert "startup refused" in capsys.readouterr().err
    environment.importer.assert_not_called()


def test_successful_exit_status(environment):
    assert launcher.main() == 0
    environment.server.assert_called_once()


def test_external_log_directory_blocks_startup(
    environment, monkeypatch, tmp_path
):
    from app.core.instance_lock import InstanceLockError

    monkeypatch.setattr(
        launcher.config,
        "LOG_DIR",
        tmp_path / "external-logs",
    )

    with pytest.raises(InstanceLockError, match="LOG_DIR"):
        launcher.run_server()

    environment.ensure.assert_not_called()
    environment.importer.assert_not_called()
    environment.server.assert_not_called()



# Protected runtime completion integration tests.

from app.core.runtime_state import (
    STATE_FILE,
    ACTIVE,
    CLEAN,
    RuntimeRecoveryRequired,
)


def test_binding_release_under_instance_lock(
    environment, monkeypatch
):
    original = builds.unbind_runtime
    observations = []

    def unbind(runtime):
        assert_locked(environment.root)

        assert builds.get_bound_runtime() is runtime
        assert not runtime.tasks.snapshot().accepting
        assert runtime.tasks.snapshot().remaining == 0

        runtime.runner.shutdown.assert_called_once()

        assert (
            environment.root / STATE_FILE
        ).read_bytes() == ACTIVE

        observations.append(runtime)
        original(runtime)

    monkeypatch.setattr(builds, "unbind_runtime", unbind)

    launcher.run_server()

    assert len(observations) == 1
    assert builds.get_bound_runtime() is None
    assert builds.monitor is None
    assert builds.coordinator is None
    assert builds.runner is None
    assert builds._task_registry is None

    assert (
        environment.root / STATE_FILE
    ).read_bytes() == CLEAN


def test_binding_released_before_clean_state(
    environment, monkeypatch
):
    original = build_runtime.complete_runtime
    observations = []

    def complete(root):
        assert_locked(root)
        assert builds.get_bound_runtime() is None
        assert builds.runner is None
        assert builds._task_registry is None

        observations.append(root)
        original(root)

    monkeypatch.setattr(
        build_runtime, "complete_runtime", complete
    )

    launcher.run_server()

    assert observations == [environment.root]


def test_failed_runner_shutdown_preserves_binding(
    environment, monkeypatch
):
    unbind = Mock()
    monkeypatch.setattr(builds, "unbind_runtime", unbind)

    def serve(*args, **kwargs):
        runtime = builds.get_bound_runtime()
        runtime.runner.shutdown.return_value = 1

    environment.server.side_effect = serve

    with pytest.raises(RuntimeError, match="shutdown incomplete"):
        launcher.run_server()

    runtime = builds.get_bound_runtime()

    assert runtime is not None
    assert not runtime.tasks.snapshot().accepting
    assert runtime.runner.shutdown.call_count == 3

    unbind.assert_not_called()

    assert (
        environment.root / STATE_FILE
    ).read_bytes() == ACTIVE


def test_shutdown_exception_preserves_binding(
    environment, monkeypatch
):
    unbind = Mock()
    monkeypatch.setattr(builds, "unbind_runtime", unbind)

    def serve(*args, **kwargs):
        runtime = builds.get_bound_runtime()
        runtime.runner.shutdown.side_effect = OSError(
            "Simulated runner shutdown failure"
        )

    environment.server.side_effect = serve

    with pytest.raises(OSError, match="runner shutdown failure"):
        launcher.run_server()

    runtime = builds.get_bound_runtime()

    assert runtime is not None
    assert not runtime.tasks.snapshot().accepting

    unbind.assert_not_called()

    assert (
        environment.root / STATE_FILE
    ).read_bytes() == ACTIVE


def test_journal_release_failure_preserves_binding(
    environment, monkeypatch
):
    unbind = Mock()
    monkeypatch.setattr(builds, "unbind_runtime", unbind)

    def fail(root):
        assert_locked(root)
        raise RuntimeRecoveryRequired(
            "Simulated journal release failure"
        )

    monkeypatch.setattr(
        build_runtime, "release_runtime_processes", fail
    )

    with pytest.raises(
        RuntimeRecoveryRequired,
        match="journal release failure",
    ):
        launcher.run_server()

    runtime = builds.get_bound_runtime()

    assert runtime is not None
    assert not runtime.tasks.snapshot().accepting

    unbind.assert_not_called()

    assert (
        environment.root / STATE_FILE
    ).read_bytes() == ACTIVE


def test_unbind_failure_blocks_clean_completion(
    environment, monkeypatch
):
    def fail(runtime):
        assert_locked(environment.root)
        raise RuntimeError("Simulated unbind failure")

    monkeypatch.setattr(builds, "unbind_runtime", fail)

    with pytest.raises(RuntimeError, match="unbind failure"):
        launcher.run_server()

    runtime = builds.get_bound_runtime()

    assert runtime is not None
    assert not runtime.tasks.snapshot().accepting

    assert (
        environment.root / STATE_FILE
    ).read_bytes() == ACTIVE

    with pytest.raises(RuntimeRecoveryRequired):
        launcher.run_server()


def test_server_exception_still_releases_binding(
    environment
):
    environment.server.side_effect = RuntimeError(
        "Simulated server failure"
    )

    with pytest.raises(RuntimeError, match="server failure"):
        launcher.run_server()

    assert builds.get_bound_runtime() is None

    assert (
        environment.root / STATE_FILE
    ).read_bytes() == CLEAN


@pytest.mark.productive_runtime_access
def test_failed_shutdown_blocks_api_access(environment):
    from app import main
    from fastapi.testclient import TestClient

    def serve(*args, **kwargs):
        runtime = builds.get_bound_runtime()
        runtime.runner.shutdown.return_value = 1

    environment.server.side_effect = serve

    with pytest.raises(RuntimeError, match="shutdown incomplete"):
        launcher.run_server()

    assert builds.get_bound_runtime() is not None
    assert main.runtime_access_provider() is None

    response = TestClient(main.app).get("/api/health")

    assert response.status_code == 503
    assert response.json()["code"] == "runtime_not_bound"

# Explicit offline API service initialization.
# Never initialize production runtime data during test imports.

import pytest


@pytest.fixture(autouse=True)
def isolated_api_services(request, monkeypatch, tmp_path_factory):
    import sys

    builds = sys.modules.get("app.api.routes.builds")

    if builds is None:
        yield
        return

    from app.services.build_engine.monitor import BuildLogMonitor
    from app.services.build_engine.coordinator import BuildCoordinator

    monitor = BuildLogMonitor(
        log_dir=tmp_path_factory.mktemp("isolated-api-logs")
    )
    coordinator = BuildCoordinator(monitor)

    monkeypatch.setattr(builds, "monitor", monitor)
    monkeypatch.setattr(builds, "coordinator", coordinator)
    monkeypatch.setattr(builds, "runner", coordinator.runner)

    monkeypatch.setattr(builds, "_pending_starts", set())
    monkeypatch.setattr(
        builds, "_pending_patch_operations", set()
    )
    monkeypatch.setattr(builds, "_task_tokens", {})
    monkeypatch.setattr(
        builds, "_active_registry_tasks", set()
    )
    monkeypatch.setattr(builds, "_task_registry", None)

    yield



@pytest.fixture(autouse=True)
def isolated_runtime_access(request, monkeypatch):
    """Permit legacy isolated API tests without production runtime."""
    import sys

    if request.node.get_closest_marker("productive_runtime_access"):
        return

    main = sys.modules.get("app.main")

    if main is not None:
        monkeypatch.setattr(
            main,
            "runtime_access_provider",
            lambda: object(),
        )


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "productive_runtime_access: use the real runtime access guard",
    )

"""Offline coordinator library packaging integration."""

from types import SimpleNamespace
from unittest.mock import Mock
from pathlib import Path
import inspect
import os
from contextlib import contextmanager

import pytest

from app.services.build_engine import coordinator
from app.services.build_engine import library_packaging


BUILD_ID = "b" * 32
BINARY_NAME = "oscam-test"


@pytest.fixture
def environment(monkeypatch, tmp_path):
    events = []

    session = {
        "build_id": BUILD_ID,
        "toolchain": "native",
        "status": "running",
        "publication_status": "pending",
        "published_binary": None,
    }

    def get_session(build_id):
        assert build_id == BUILD_ID
        return dict(session)

    def publication_status(
        build_id, status, **kwargs
    ):
        assert build_id == BUILD_ID

        events.append(
            "publication:" + status
        )

        session["publication_status"] = status
        session.update(kwargs)

        return dict(session)

    def finish(
        build_id, *, success, message
    ):
        session["status"] = (
            "success" if success else "failed"
        )

        return dict(session)

    monitor = SimpleNamespace(
        get_session=get_session,
        set_publication_status=publication_status,
        finish=finish,
        log_dir=tmp_path,
    )

    binary = tmp_path / BINARY_NAME
    binary.write_bytes(b"synthetic test binary")

    def execute(*args, **kwargs):
        events.append("execute")
        session["status"] = "success"
        return dict(session)

    def publish(*args, **kwargs):
        events.append("publish")
        return binary

    def package(*args, **kwargs):
        events.append("package")

        return {
            "status": "completed",
            "archive": {
                "filename": "libraries.zip",
            },
        }

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "config.h").write_text(
        "/* Synthetic OSCam test configuration */\n",
        encoding="utf-8",
    )
    session["workspace_path"] = str(workspace)

    @contextmanager
    def open_workspace(build_id):
        assert build_id == BUILD_ID
        fd = os.open(
            workspace,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
        )
        try:
            yield fd
        finally:
            os.close(fd)

    instance = SimpleNamespace(
        monitor=monitor,
        workspaces=SimpleNamespace(
            open_workspace=open_workspace,
        ),
        preflight=Mock(
            return_value=SimpleNamespace(
                ready=True,
                errors=[],
            )
        ),
        execute=Mock(side_effect=execute),
    )

    publisher = Mock(side_effect=publish)
    packager = Mock(side_effect=package)

    monkeypatch.setattr(
        coordinator,
        "create_build_recipe",
        lambda *args, **kwargs: [
            "synthetic-command"
        ],
    )

    monkeypatch.setattr(
        coordinator,
        "publish_successful_build",
        publisher,
    )

    monkeypatch.setattr(
        library_packaging,
        "package_published_build",
        packager,
    )

    # Exercise the coordinator method itself.
    # Toolchain locking has separate tests.
    method = inspect.unwrap(
        coordinator.BuildCoordinator
        .execute_and_publish
    )

    return SimpleNamespace(
        instance=instance,
        method=method,
        monitor=monitor,
        session=session,
        binary=binary,
        publisher=publisher,
        packager=packager,
        events=events,
    )


def run(environment):
    return environment.method(
        environment.instance,
        BUILD_ID,
        BINARY_NAME,
    )


def test_automatic_packaging(environment):
    result = run(environment)

    environment.packager.assert_called_once_with(
        environment.monitor,
        BUILD_ID,
        environment.binary,
    )

    assert result["library_packaging"][
        "status"
    ] == "completed"


def test_correct_execution_order(environment):
    run(environment)

    assert environment.events == [
        "publication:pending",
        "execute",
        "publish",
        "package",
        "publication:published",
    ]


def test_successful_publication(environment):
    result = run(environment)

    assert result["status"] == "success"

    assert (
        result["publication_status"]
        == "published"
    )

    assert (
        result["published_binary"]
        == BINARY_NAME
    )


def test_failed_build_skips_packaging(environment):
    def fail(*args, **kwargs):
        environment.session["status"] = "failed"
        return dict(environment.session)

    environment.instance.execute.side_effect = fail

    result = run(environment)

    assert result["status"] == "failed"

    environment.publisher.assert_not_called()
    environment.packager.assert_not_called()


def test_preflight_failure(environment):
    environment.instance.preflight.return_value = (
        SimpleNamespace(
            ready=False,
            errors=["Synthetic preflight failure"],
        )
    )

    with pytest.raises(ValueError):
        run(environment)

    environment.instance.execute.assert_not_called()
    environment.publisher.assert_not_called()
    environment.packager.assert_not_called()


def test_execution_exception(environment):
    environment.instance.execute.side_effect = (
        RuntimeError("Synthetic execution failure")
    )

    with pytest.raises(RuntimeError):
        run(environment)

    assert environment.session["status"] == "failed"

    environment.publisher.assert_not_called()
    environment.packager.assert_not_called()


def test_publication_failure(environment):
    environment.publisher.side_effect = (
        OSError("Synthetic publication failure")
    )

    with pytest.raises(OSError):
        run(environment)

    assert (
        environment.session["publication_status"]
        == "failed"
    )

    environment.packager.assert_not_called()


def test_packaging_exception(environment):
    environment.packager.side_effect = (
        OSError("Synthetic packaging failure")
    )

    result = run(environment)

    assert result["status"] == "success"

    assert (
        result["publication_status"]
        == "published"
    )

    assert result["library_packaging"][
        "status"
    ] == "failed"

    assert "Synthetic packaging failure" in (
        result["library_packaging"]["error"]
    )

    assert environment.binary.read_bytes() == (
        b"synthetic test binary"
    )


@pytest.mark.parametrize(
    "status",
    [
        "completed",
        "review_required",
        "failed",
    ],
)
def test_packaging_status_forwarded(
    environment, status
):
    environment.packager.side_effect = None

    environment.packager.return_value = {
        "status": status,
    }

    result = run(environment)

    assert (
        result["library_packaging"]["status"]
        == status
    )

    assert (
        result["publication_status"]
        == "published"
    )


def test_archive_metadata_forwarded(environment):
    result = run(environment)

    assert result["library_packaging"][
        "archive"
    ]["filename"] == "libraries.zip"

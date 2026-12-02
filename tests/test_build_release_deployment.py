"""Isolated release deployment regression."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

import installer.release_deployment as deployment

from installer.release_verification import VerifiedRelease


@pytest.fixture
def sandbox():
    with TemporaryDirectory(
        prefix="speedy-install-integration-"
    ) as temporary:
        yield Path(temporary).resolve()


@pytest.fixture
def release(sandbox, monkeypatch):
    root = sandbox / "release"
    root.mkdir(mode=0o700)

    files = {
        "VERSION": b"1.0.0\n",
        "start.sh": b"#!/bin/sh\n",
        "app/__init__.py": b"",
    }

    for name, content in files.items():
        path = root / name
        path.parent.mkdir(
            parents=True, exist_ok=True
        )
        path.write_bytes(content)

    (root / "start.sh").chmod(0o755)

    manifest = SimpleNamespace(
        version="1.0.0",
        files=tuple(
            SimpleNamespace(path=name)
            for name in files
        ),
    )

    # This fixture isolates deployment mechanics.
    # Real manifest verification has its own regression.
    def verify(path, expected):
        assert expected == manifest

        actual = {
            str(file.relative_to(path)): file.read_bytes()
            for file in path.rglob("*")
            if file.is_file()
        }

        if actual != files:
            raise ValueError("Fixture manifest mismatch.")

        return manifest

    monkeypatch.setattr(
        deployment, "verify_manifest", verify
    )

    return VerifiedRelease(
        root=root,
        manifest=manifest,
        archive=None,
        expectation=SimpleNamespace(
            version="1.0.0"
        ),
    )


def deploy(release, sandbox, **kwargs):
    return deployment.deploy_isolated_release(
        release,
        sandbox,
        confirmed=True,
        **kwargs,
    )


def test_release_deployment(release, sandbox):
    result = deploy(release, sandbox)

    assert result.version == "1.0.0"
    assert result.file_count == 3
    assert result.files_verified

    assert not result.environment_created
    assert not result.installation_complete
    assert not result.production_authorized

    assert (
        result.program_root / "VERSION"
    ).read_text() == "1.0.0\n"

    assert (
        result.program_root / "start.sh"
    ).stat().st_mode & 0o100

    assert not (
        result.program_root / ".venv"
    ).exists()

    assert not list(
        sandbox.glob(".install-pending-*")
    )


def test_existing_target_preserved(release, sandbox):
    target = sandbox / "speedy_oscam_build"
    target.mkdir()

    marker = target / "existing"
    marker.write_text("unchanged")

    with pytest.raises(ValueError):
        deploy(release, sandbox)

    assert marker.read_text() == "unchanged"


def test_target_symlink_refused(release, sandbox):
    target = sandbox / "speedy_oscam_build"
    target.symlink_to(release.root)

    with pytest.raises(ValueError):
        deploy(release, sandbox)

    assert target.is_symlink()


def test_damaged_release_refused(release, sandbox):
    (release.root / "VERSION").write_text("changed")

    with pytest.raises(ValueError):
        deploy(release, sandbox)

    assert not (
        sandbox / "speedy_oscam_build"
    ).exists()


def test_confirmation_required(release, sandbox):
    with pytest.raises(ValueError):
        deployment.deploy_isolated_release(
            release, sandbox
        )


def test_invalid_release_refused(sandbox):
    with pytest.raises(ValueError):
        deploy(None, sandbox)


def test_invalid_sandbox_refused(release, tmp_path):
    with pytest.raises(ValueError):
        deploy(release, tmp_path)


def test_interrupted_copy(release, sandbox):
    def progress(phase, completed, total):
        raise RuntimeError("Simulated interruption")

    with pytest.raises(RuntimeError):
        deploy(
            release, sandbox,
            progress=progress,
        )

    assert not (
        sandbox / "speedy_oscam_build"
    ).exists()

    assert not list(
        sandbox.glob(".install-pending-*")
    )


def test_progress_reporting(release, sandbox):
    events = []

    deploy(
        release,
        sandbox,
        progress=lambda *args: events.append(args),
    )

    assert events == [
        ("release_deployment", 1, 3),
        ("release_deployment", 2, 3),
        ("release_deployment", 3, 3),
    ]

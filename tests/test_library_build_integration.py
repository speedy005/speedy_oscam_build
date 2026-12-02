"""Offline build library integration tests."""

from types import SimpleNamespace
import json
import zipfile

import pytest

from app.services.build_engine import (
    library_packaging as service,
)

from tests.test_library_snapshot_resolver import (
    synthetic_elf,
)


BUILD_ID = "a" * 32


@pytest.fixture
def environment(tmp_path, monkeypatch):
    toolchains = tmp_path / "toolchains"
    libraries = tmp_path / "libraries"
    artifacts = tmp_path / "artifacts"
    logs = tmp_path / "logs"

    for directory in (
        toolchains,
        libraries,
        artifacts,
        logs,
    ):
        directory.mkdir()

    toolchain = "test-arm"
    root = toolchains / toolchain / "sysroot"

    (root / "lib").mkdir(parents=True)

    binary = artifacts / "oscam-test"

    binary.write_bytes(
        synthetic_elf(
            needed=("libssl.so.3",)
        )
    )

    (root / "lib/libssl.so.3").write_bytes(
        synthetic_elf(
            soname="libssl.so.3"
        )
    )

    session = {
        "status": "success",
        "toolchain": toolchain,
    }

    monitor = SimpleNamespace(
        log_dir=logs,
        get_session=lambda build_id: session,
    )

    monkeypatch.setattr(
        service.config,
        "TOOLCHAIN_DIR",
        toolchains,
    )

    monkeypatch.setattr(
        service.config,
        "LIBRARY_DIR",
        libraries,
    )

    return SimpleNamespace(
        monitor=monitor,
        session=session,
        root=root,
        binary=binary,
        libraries=libraries,
        archive=(
            artifacts
            / f"oscam-{BUILD_ID}-libraries.zip"
        ),
        report=(
            logs
            / "library_packaging"
            / f"{BUILD_ID}.json"
        ),
    )


def package(environment):
    return service.package_published_build(
        environment.monitor,
        BUILD_ID,
        environment.binary,
    )


def test_automatic_archive(environment):
    result = package(environment)

    assert environment.archive.is_file()
    assert result["status"] == "review_required"
    assert result["archive"]["library_count"] == 0


def test_persistent_report(environment):
    result = package(environment)

    saved = json.loads(
        environment.report.read_text()
    )

    assert saved["status"] == result["status"]
    assert saved["build_id"] == BUILD_ID


def test_binary_preserved(environment):
    original = environment.binary.read_bytes()

    package(environment)

    assert (
        environment.binary.read_bytes()
        == original
    )


def test_missing_dependency(environment):
    (
        environment.root / "lib/libssl.so.3"
    ).unlink()

    result = package(environment)

    assert result["status"] == "failed"
    assert result["error"]
    assert environment.binary.exists()
    assert not environment.archive.exists()


def test_missing_sysroot(environment):
    environment.session["toolchain"] = "missing"

    result = package(environment)

    assert result["status"] == "failed"
    assert not environment.archive.exists()


def test_native_explicit_status(environment):
    environment.session["toolchain"] = "native"

    result = package(environment)

    assert result["status"] == "failed"
    assert "Native" in result["error"]


def test_invalid_toolchain(environment):
    environment.session["toolchain"] = "../outside"

    result = package(environment)

    assert result["status"] == "failed"
    assert not environment.archive.exists()


def test_unsuccessful_build(environment):
    environment.session["status"] = "failed"

    with pytest.raises(ValueError):
        package(environment)

    assert not environment.archive.exists()


def test_invalid_build_id(environment):
    with pytest.raises(ValueError):
        service.package_published_build(
            environment.monitor,
            "../invalid",
            environment.binary,
        )


def test_no_archive_overwrite(environment):
    environment.archive.write_bytes(b"existing")

    result = package(environment)

    assert result["status"] == "failed"
    assert (
        environment.archive.read_bytes()
        == b"existing"
    )


def test_no_dynamic_dependencies(environment):
    environment.binary.write_bytes(
        synthetic_elf()
    )

    result = package(environment)

    assert result["status"] == "completed"

    with zipfile.ZipFile(
        environment.archive
    ) as archive:
        assert set(archive.namelist()) == {
            "manifest.json",
            "SHA256SUMS",
        }


def test_packaging_failure(
    environment, monkeypatch
):
    def fail(*args, **kwargs):
        raise OSError(
            "Simulated packaging failure"
        )

    monkeypatch.setattr(
        service,
        "package_runtime_libraries",
        fail,
    )

    result = package(environment)

    assert result["status"] == "failed"
    assert environment.binary.exists()
    assert not environment.archive.exists()

    saved = json.loads(
        environment.report.read_text()
    )

    assert saved["status"] == "failed"

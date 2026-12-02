"""Offline dependency-free build packaging tests."""

import json
import shutil
import zipfile

import pytest

from tests.test_library_build_integration import (
    environment,
    package,
)

from tests.test_library_snapshot_resolver import (
    synthetic_elf,
)

from app.services.build_engine import (
    library_packaging as service,
)


@pytest.fixture
def independent(environment):
    environment.binary.write_bytes(
        synthetic_elf()
    )

    return environment


def test_native_without_dependencies(independent):
    independent.session["toolchain"] = "native"

    result = package(independent)

    assert result["status"] == "completed"
    assert result["dependency_free"] is True
    assert independent.archive.exists()


def test_missing_sysroot_not_required(independent):
    shutil.rmtree(independent.root)

    result = package(independent)

    assert result["status"] == "completed"
    assert result["sysroot_detection"] == (
        "not_required"
    )


def test_no_toolchain_directory(independent):
    shutil.rmtree(independent.root.parent)

    result = package(independent)

    assert result["status"] == "completed"


def test_manifest_only_archive(independent):
    package(independent)

    with zipfile.ZipFile(
        independent.archive
    ) as archive:
        assert set(archive.namelist()) == {
            "manifest.json",
            "SHA256SUMS",
        }

        manifest = json.loads(
            archive.read("manifest.json")
        )

    assert manifest["libraries"] == []
    assert manifest["included_count"] == 0
    assert manifest["interpreter"] is None
    assert manifest["all_dependencies_included"]


def test_no_sysroot_discovery(
    independent, monkeypatch
):
    def forbidden(*args, **kwargs):
        pytest.fail(
            "Unexpected sysroot discovery"
        )

    monkeypatch.setattr(
        service,
        "discover_sysroot",
        forbidden,
    )

    assert package(independent)[
        "status"
    ] == "completed"


def test_no_host_library_fallback(
    independent, monkeypatch
):
    original = service.package_runtime_libraries

    def checked(binary, sysroot, *args, **kwargs):
        assert sysroot.is_dir()
        assert list(sysroot.iterdir()) == []
        assert kwargs["default_paths"] == ()

        return original(
            binary, sysroot, *args, **kwargs
        )

    monkeypatch.setattr(
        service,
        "package_runtime_libraries",
        checked,
    )

    assert package(independent)[
        "status"
    ] == "completed"


def test_dynamic_build_requires_sysroot(environment):
    shutil.rmtree(environment.root)

    result = package(environment)

    assert result["status"] == "failed"
    assert result["dependency_free"] is False
    assert not environment.archive.exists()


def test_native_dynamic_build(environment):
    environment.session["toolchain"] = "native"

    result = package(environment)

    assert result["status"] == "failed"
    assert result["dependency_free"] is False


def test_interpreter_requires_sysroot(environment):
    environment.binary.write_bytes(
        synthetic_elf(interpreter=True)
    )

    shutil.rmtree(environment.root)

    result = package(environment)

    assert result["status"] == "failed"
    assert result["dependency_free"] is False


def test_invalid_binary(environment):
    environment.binary.write_bytes(
        b"not an ELF binary"
    )

    result = package(environment)

    assert result["status"] == "failed"
    assert not environment.archive.exists()


def test_persistent_static_report(independent):
    package(independent)

    report = json.loads(
        independent.report.read_text()
    )

    assert report["dependency_free"] is True
    assert report["sysroot_detection"] == (
        "not_required"
    )


def test_binary_unchanged(independent):
    original = independent.binary.read_bytes()

    package(independent)

    assert independent.binary.read_bytes() == original

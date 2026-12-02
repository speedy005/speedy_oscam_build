"""Offline native dynamic packaging tests."""

import json

import pytest

from tests.test_library_build_integration import (
    environment,
    package,
)

from app.services.build_engine import (
    library_packaging as service,
)


@pytest.fixture
def native(environment, monkeypatch):
    environment.session["toolchain"] = "native"

    monkeypatch.setattr(
        service.config,
        "NATIVE_LIBRARY_SYSROOT",
        str(environment.root),
    )

    return environment


def test_native_dynamic_archive(native):
    result = package(native)

    assert result["status"] == "review_required"
    assert native.archive.exists()
    assert result["dependency_free"] is False


def test_native_sysroot_detection(native):
    result = package(native)

    assert result["sysroot_detection"] == (
        "configured"
    )


def test_native_report_persisted(native):
    package(native)

    report = json.loads(
        native.report.read_text()
    )

    assert report["toolchain_id"] == "native"
    assert report["status"] == "review_required"


@pytest.mark.parametrize(
    "configured",
    [
        "",
        " ",
        "relative/sysroot",
        "/",
        "/usr",
        "/usr/lib",
        "/lib",
        "/lib64",
        "/proc",
        "/sys",
        "/dev",
        "/etc",
        "/run",
    ],
)
def test_unsafe_native_sysroot(
    native, monkeypatch, configured
):
    monkeypatch.setattr(
        service.config,
        "NATIVE_LIBRARY_SYSROOT",
        configured,
    )

    result = package(native)

    assert result["status"] == "failed"
    assert not native.archive.exists()
    assert native.binary.exists()


def test_missing_native_sysroot(
    native, monkeypatch
):
    monkeypatch.setattr(
        service.config,
        "NATIVE_LIBRARY_SYSROOT",
        str(native.root / "missing"),
    )

    assert package(native)["status"] == "failed"


def test_native_symlink_rejected(
    native, monkeypatch, tmp_path
):
    link = tmp_path / "linked-sysroot"

    link.symlink_to(
        native.root,
        target_is_directory=True,
    )

    monkeypatch.setattr(
        service.config,
        "NATIVE_LIBRARY_SYSROOT",
        str(link),
    )

    assert package(native)["status"] == "failed"
    assert not native.archive.exists()


def test_missing_native_dependency(native):
    (
        native.root / "lib/libssl.so.3"
    ).unlink()

    result = package(native)

    assert result["status"] == "failed"
    assert not native.archive.exists()


def test_native_binary_preserved(native):
    original = native.binary.read_bytes()

    package(native)

    assert native.binary.read_bytes() == original


def test_cross_build_ignores_native_setting(
    environment, monkeypatch
):
    monkeypatch.setattr(
        service.config,
        "NATIVE_LIBRARY_SYSROOT",
        "/",
    )

    result = package(environment)

    assert result["status"] == "review_required"
    assert environment.archive.exists()

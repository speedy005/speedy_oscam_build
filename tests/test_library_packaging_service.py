"""Offline end-to-end library packaging tests."""

from dataclasses import replace
import hashlib
import json
import zipfile

import pytest

from tests.test_library_snapshot_resolver import (
    synthetic_elf,
)

from app.services.library_manager.library_policy import (
    LibraryApproval,
)
from app.services.library_manager.approval_storage import (
    save_approvals,
)
from app.services.library_manager import (
    packaging_service as service,
)


@pytest.fixture
def environment(tmp_path):
    root = tmp_path / "sysroot"
    directory = root / "lib"
    directory.mkdir(parents=True)

    binary = tmp_path / "oscam"

    names = (
        "libssl.so.3",
        "libcrypto.so.3",
        "libc.so.6",
        "libgcc_s.so.1",
    )

    binary.write_bytes(
        synthetic_elf(needed=names)
    )

    approvals = []

    for name in names:
        data = synthetic_elf(soname=name)

        (directory / name).write_bytes(data)

        approvals.append(
            LibraryApproval(
                name=name,
                sha256=hashlib.sha256(
                    data
                ).hexdigest(),
                license_expression="TEST-LICENSE",
                evidence="Synthetic test approval.",
            )
        )

    approval_file = (
        tmp_path / "library_approvals.json"
    )

    destination = (
        tmp_path / "oscam-libraries.zip"
    )

    save_approvals(
        approval_file,
        tuple(approvals),
    )

    return (
        binary,
        root,
        destination,
        approval_file,
        tuple(approvals),
    )


def package(environment, **kwargs):
    return service.package_runtime_libraries(
        *environment[:4],
        **kwargs,
    )


def test_complete_pipeline(environment):
    result = package(environment)

    assert result.successful
    assert result.verification.valid
    assert result.dependency_count == 4
    assert result.archive.library_count == 2
    assert result.review_required == ()


def test_automatic_system_exclusion(environment):
    result = package(environment)

    assert result.policy.approved_libraries == (
        "libcrypto.so.3",
        "libssl.so.3",
    )


def test_archive_contents(environment):
    package(environment)

    with zipfile.ZipFile(
        environment[2]
    ) as archive:
        assert set(archive.namelist()) == {
            "libraries/libssl.so.3",
            "libraries/libcrypto.so.3",
            "manifest.json",
            "SHA256SUMS",
        }


def test_include_system(environment):
    result = package(
        environment,
        include_system=True,
    )

    assert result.archive.library_count == 3


def test_include_compiler_runtime(environment):
    result = package(
        environment,
        include_compiler_runtime=True,
    )

    assert result.archive.library_count == 3


def test_include_all_approved(environment):
    result = package(
        environment,
        include_system=True,
        include_compiler_runtime=True,
    )

    assert result.archive.library_count == 4


def test_missing_approval_file(environment):
    environment[3].unlink()

    result = package(environment)

    assert result.archive.library_count == 0
    assert len(result.review_required) == 2


def test_partial_approval(environment):
    save_approvals(
        environment[3],
        (environment[4][0],),
    )

    result = package(environment)

    assert result.archive.library_count == 1

    assert result.review_required == (
        "libcrypto.so.3",
    )


def test_stale_approval(environment):
    approvals = list(environment[4])

    approvals[0] = replace(
        approvals[0],
        sha256="0" * 64,
    )

    save_approvals(
        environment[3],
        approvals,
    )

    result = package(environment)

    assert result.archive.library_count == 1
    assert "libssl.so.3" in result.review_required


def test_strict_approval_success(environment):
    result = package(
        environment,
        require_approved=True,
    )

    assert result.successful


def test_strict_approval_failure(environment):
    save_approvals(environment[3], ())

    with pytest.raises(
        service.LibraryPackagingError,
        match="Library review required",
    ):
        package(
            environment,
            require_approved=True,
        )

    assert not environment[2].exists()


def test_missing_dependency(environment):
    path = (
        environment[1]
        / "lib/libssl.so.3"
    )

    path.unlink()

    with pytest.raises(ValueError):
        package(environment)

    assert not environment[2].exists()


def test_invalid_approval_storage(environment):
    environment[3].write_bytes(b"invalid")

    with pytest.raises(ValueError):
        package(environment)

    assert not environment[2].exists()


def test_no_overwrite(environment):
    environment[2].write_bytes(b"existing")

    with pytest.raises(FileExistsError):
        package(environment)

    assert environment[2].read_bytes() == b"existing"


def test_verification_failure(
    environment, monkeypatch
):
    def fail(*args, **kwargs):
        raise ValueError("Simulated verification failure")

    monkeypatch.setattr(
        service,
        "verify_library_archive",
        fail,
    )

    with pytest.raises(ValueError):
        package(environment)

    assert not environment[2].exists()

    assert not list(
        environment[2].parent.glob(
            ".library-package-*"
        )
    )


def test_verification_mismatch(
    environment, monkeypatch
):
    original = service.verify_library_archive

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)

        return replace(
            result,
            library_count=999,
        )

    monkeypatch.setattr(
        service,
        "verify_library_archive",
        changed,
    )

    with pytest.raises(
        service.LibraryPackagingError,
        match="verification mismatch",
    ):
        package(environment)

    assert not environment[2].exists()


def test_publication_failure(
    environment, monkeypatch
):
    original = service.os.link

    def fail(source, destination, *args, **kwargs):
        if kwargs.get("dst_dir_fd") is not None:
            raise OSError(
                "Simulated publication failure"
            )

        return original(
            source, destination, *args, **kwargs
        )

    monkeypatch.setattr(
        service.os, "link", fail
    )

    with pytest.raises(OSError):
        package(environment)

    assert not environment[2].exists()

    assert not list(
        environment[2].parent.glob(
            ".library-package-*"
        )
    )


def test_temporary_cleanup(environment):
    package(environment)

    assert not list(
        environment[2].parent.glob(
            ".library-package-*"
        )
    )


def test_archive_sha256(environment):
    result = package(environment)

    assert result.archive.sha256 == (
        hashlib.sha256(
            environment[2].read_bytes()
        ).hexdigest()
    )


def test_interpreter_not_packaged(environment):
    binary, root, _, _, _ = environment

    binary.write_bytes(
        synthetic_elf(
            needed=("libssl.so.3",),
            interpreter=True,
        )
    )

    (root / "lib/ld-linux.so.3").write_bytes(
        synthetic_elf()
    )

    result = package(environment)

    assert result.interpreter_required

    with zipfile.ZipFile(
        environment[2]
    ) as archive:
        manifest = json.loads(
            archive.read("manifest.json")
        )

        assert not manifest["interpreter_included"]
        assert manifest["interpreter"] is not None


@pytest.mark.parametrize(
    "value", [None, 0, 1, "true"]
)
def test_invalid_option(environment, value):
    with pytest.raises(
        service.LibraryPackagingError
    ):
        package(
            environment,
            require_approved=value,
        )


@pytest.mark.parametrize(
    "value", [0, -1, True, None, "100"]
)
def test_invalid_limit(environment, value):
    with pytest.raises(
        service.LibraryPackagingError
    ):
        package(
            environment,
            max_total_bytes=value,
        )


def test_serialization(environment):
    result = package(environment).to_dict()

    assert result["successful"] is True
    assert result["verification"]["valid"]
    assert result["archive"]["library_count"] == 2
    assert result["dependency_count"] == 4

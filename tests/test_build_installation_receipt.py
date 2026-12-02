"""Persistent installation receipt regression."""

from dataclasses import replace
import hashlib
import json
import os

import pytest

from installer.installation_receipt import (
    RECEIPT_NAME,
    InstallationReceipt,
    InstallationReceiptError,
    encode_installation_receipt,
    decode_installation_receipt,
    publish_installation_receipt,
    read_installation_receipt,
)


@pytest.fixture
def receipt(tmp_path):
    return InstallationReceipt(
        version="1.0.0",
        program_root=str(
            tmp_path / "speedy_oscam_build"
        ),
        release_manifest_sha256="a" * 64,
        dependency_lock_sha256="b" * 64,
        verified_files=20,
        verified_bytes=4096,
    )


@pytest.fixture
def control(tmp_path):
    root = tmp_path / "control"
    root.mkdir(mode=0o700)
    return root


def test_receipt_roundtrip(receipt):
    raw = encode_installation_receipt(receipt)

    assert decode_installation_receipt(raw) == receipt
    assert encode_installation_receipt(receipt) == raw

    assert not receipt.installation_complete
    assert not receipt.startup_authorized
    assert not receipt.production_authorized


def test_missing_receipt(control):
    assert read_installation_receipt(control) is None


def test_persistent_receipt(control, receipt):
    assert publish_installation_receipt(
        control, receipt
    ) == receipt

    assert read_installation_receipt(control) == receipt

    path = control / RECEIPT_NAME

    assert path.stat().st_mode & 0o777 == 0o600
    assert path.stat().st_nlink == 1

    assert not tuple(
        control.glob(".receipt-pending-*")
    )


def test_existing_receipt_preserved(control, receipt):
    publish_installation_receipt(control, receipt)

    with pytest.raises(
        InstallationReceiptError,
        match="already exists",
    ):
        publish_installation_receipt(
            control,
            replace(receipt, version="2.0.0"),
        )

    assert read_installation_receipt(control) == receipt


def test_modified_receipt_checksum(receipt):
    document = json.loads(
        encode_installation_receipt(receipt)
    )

    document["receipt"]["version"] = "2.0.0"

    with pytest.raises(
        InstallationReceiptError,
        match="checksum mismatch",
    ):
        decode_installation_receipt(
            json.dumps(document).encode("ascii")
        )


def test_noncanonical_receipt(receipt):
    raw = encode_installation_receipt(receipt)

    with pytest.raises(InstallationReceiptError):
        decode_installation_receipt(raw + b"\n")


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"invalid",
        b"{}",
        b"[]",
        b"\xff",
        b"x" * 16385,
    ],
)
def test_invalid_document(raw):
    with pytest.raises(InstallationReceiptError):
        decode_installation_receipt(raw)


@pytest.mark.parametrize(
    "field,value",
    [
        ("version", ""),
        ("version", "../1.0"),
        ("program_root", "relative/path"),
        ("program_root", "/"),
        ("release_manifest_sha256", "invalid"),
        ("dependency_lock_sha256", "0" * 63),
        ("verified_files", 0),
        ("verified_files", True),
        ("verified_bytes", -1),
        ("schema", 2),
        ("schema", True),
        ("evidence_only", False),
        ("installation_complete", True),
        ("startup_authorized", True),
        ("production_authorized", True),
    ],
)
def test_invalid_receipt_fields(receipt, field, value):
    with pytest.raises(InstallationReceiptError):
        encode_installation_receipt(
            replace(receipt, **{field: value})
        )


def test_recomputed_checksum_cannot_authorize(receipt):
    document = json.loads(
        encode_installation_receipt(receipt)
    )

    document["receipt"]["startup_authorized"] = True

    payload = (
        json.dumps(
            document["receipt"],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("ascii")
        + b"\n"
    )

    document["sha256"] = hashlib.sha256(
        payload
    ).hexdigest()

    raw = (
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("ascii")
        + b"\n"
    )

    with pytest.raises(InstallationReceiptError):
        decode_installation_receipt(raw)


def test_receipt_symlink(control, receipt, tmp_path):
    external = tmp_path / "external.json"

    external.write_bytes(
        encode_installation_receipt(receipt)
    )

    external.chmod(0o600)

    (control / RECEIPT_NAME).symlink_to(external)

    with pytest.raises(InstallationReceiptError):
        read_installation_receipt(control)


def test_receipt_hardlink(control, receipt, tmp_path):
    publish_installation_receipt(control, receipt)

    os.link(
        control / RECEIPT_NAME,
        tmp_path / "external.json",
    )

    with pytest.raises(InstallationReceiptError):
        read_installation_receipt(control)


def test_receipt_permissions(control, receipt):
    publish_installation_receipt(control, receipt)

    (control / RECEIPT_NAME).chmod(0o644)

    with pytest.raises(InstallationReceiptError):
        read_installation_receipt(control)


def test_control_permissions(control, receipt):
    control.chmod(0o755)

    with pytest.raises(InstallationReceiptError):
        publish_installation_receipt(control, receipt)


def test_control_symlink(control, receipt, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(
        control,
        target_is_directory=True,
    )

    with pytest.raises(InstallationReceiptError):
        publish_installation_receipt(alias, receipt)


@pytest.fixture
def postcheck(tmp_path):
    from installer.installation_postcheck import (
        InstallationPostcheck,
    )

    from installer.installed_packages import (
        compare_installed_packages,
    )

    from installer.installed_file_integrity import (
        InstalledFileVerification,
    )

    root = tmp_path / "speedy_oscam_build"
    root.mkdir()

    environment = root / ".venv"
    environment.mkdir()

    packages = compare_installed_packages(
        (("pip", "1.0"), ("example", "2.0")),
        (("pip", "1.0"), ("example", "2.0")),
    )

    return InstallationPostcheck(
        program_root=root,
        environment_root=environment,
        dependency_lock_sha256="b" * 64,
        packages=packages,
        files=InstalledFileVerification(
            verified_files=20,
            verified_bytes=4096,
        ),
    )


def _derive_receipt(postcheck):
    from installer.installation_receipt import (
        receipt_from_postcheck,
    )

    return receipt_from_postcheck(
        postcheck,
        version="1.0.0",
        release_manifest_sha256="a" * 64,
    )


def test_receipt_postcheck_binding(postcheck):
    receipt = _derive_receipt(postcheck)

    assert receipt.version == "1.0.0"

    assert receipt.program_root == str(
        postcheck.program_root
    )

    assert receipt.release_manifest_sha256 == "a" * 64

    assert receipt.dependency_lock_sha256 == (
        postcheck.dependency_lock_sha256
    )

    assert receipt.verified_files == (
        postcheck.files.verified_files
    )

    assert receipt.verified_bytes == (
        postcheck.files.verified_bytes
    )

    assert receipt.evidence_only
    assert not receipt.installation_complete
    assert not receipt.startup_authorized
    assert not receipt.production_authorized


def test_publish_postcheck_binding(control, postcheck):
    from installer.installation_receipt import (
        publish_postcheck_receipt,
    )

    receipt = publish_postcheck_receipt(
        control,
        postcheck,
        version="1.0.0",
        release_manifest_sha256="a" * 64,
        confirmed=True,
    )

    assert receipt == _derive_receipt(postcheck)

    assert read_installation_receipt(
        control
    ) == receipt


@pytest.mark.parametrize(
    "value",
    [None, {}, (), "invalid"],
)
def test_invalid_postcheck_binding(value):
    with pytest.raises(InstallationReceiptError):
        _derive_receipt(value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("package_inventory_verified", False),
        ("unchanged_wheel_files_verified", False),
        ("site_packages_paths_verified", False),
        ("installation_complete", True),
        ("startup_authorized", True),
        ("production_authorized", True),
        ("dependency_lock_sha256", "invalid"),
        ("packages", None),
        ("files", None),
    ],
)
def test_incomplete_postcheck_binding(
    postcheck, field, value
):
    with pytest.raises(InstallationReceiptError):
        _derive_receipt(
            replace(postcheck, **{field: value})
        )


def test_postcheck_environment_mismatch(
    postcheck, tmp_path
):
    with pytest.raises(InstallationReceiptError):
        _derive_receipt(
            replace(
                postcheck,
                environment_root=tmp_path,
            )
        )


def test_postcheck_missing_environment(postcheck):
    postcheck.environment_root.rmdir()

    with pytest.raises(InstallationReceiptError):
        _derive_receipt(postcheck)


def test_postcheck_package_mismatch(postcheck):
    from installer.installed_packages import (
        compare_installed_packages,
    )

    packages = compare_installed_packages(
        (("pip", "1.0"),),
        (("pip", "2.0"),),
    )

    with pytest.raises(InstallationReceiptError):
        _derive_receipt(
            replace(postcheck, packages=packages)
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("expected_files_verified", False),
        ("verified_files", 0),
        ("verified_bytes", -1),
        ("startup_authorized", True),
    ],
)
def test_postcheck_file_mismatch(
    postcheck, field, value
):
    files = replace(
        postcheck.files,
        **{field: value},
    )

    with pytest.raises(InstallationReceiptError):
        _derive_receipt(
            replace(postcheck, files=files)
        )


@pytest.mark.parametrize(
    "confirmation",
    [False, None, 1, "yes"],
)
def test_postcheck_publication_confirmation(
    control, postcheck, confirmation
):
    from installer.installation_receipt import (
        publish_postcheck_receipt,
    )

    with pytest.raises(
        InstallationReceiptError,
        match="confirmation",
    ):
        publish_postcheck_receipt(
            control,
            postcheck,
            version="1.0.0",
            release_manifest_sha256="a" * 64,
            confirmed=confirmation,
        )

    assert read_installation_receipt(control) is None


def test_failed_postcheck_not_published(
    control, postcheck
):
    from installer.installation_receipt import (
        publish_postcheck_receipt,
    )

    damaged = replace(
        postcheck,
        package_inventory_verified=False,
    )

    with pytest.raises(InstallationReceiptError):
        publish_postcheck_receipt(
            control,
            damaged,
            version="1.0.0",
            release_manifest_sha256="a" * 64,
            confirmed=True,
        )

    assert read_installation_receipt(control) is None

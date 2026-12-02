import json
import pytest

from app.services.build_info.settings import BuildInfoError
from app.services.build_info.backup import (
    BrandingBackup,
    create_branding_backup,
    restore_branding_backup,
    update_branding_backup,
)


ORIGINAL = b"original source\n"
BRANDED = b"branded source\n"
UPDATED = b"updated branding\n"


@pytest.fixture
def backup():
    return create_branding_backup(
        "oscam.c", ORIGINAL, BRANDED
    )


def test_create_backup(backup):
    assert backup.original == ORIGINAL
    assert backup.filename == "oscam.c"
    assert len(backup.original_sha256) == 64


def test_restore(backup):
    assert restore_branding_backup(
        backup, BRANDED
    ) == ORIGINAL


def test_modified_source_rejected(backup):
    with pytest.raises(BuildInfoError):
        restore_branding_backup(
            backup, b"external changes\n"
        )


def test_update_backup(backup):
    updated = update_branding_backup(
        backup, BRANDED, UPDATED
    )

    assert updated.original == ORIGINAL
    assert updated.original_sha256 == backup.original_sha256
    assert updated.branded_sha256 != backup.branded_sha256


def test_restore_after_update(backup):
    updated = update_branding_backup(
        backup, BRANDED, UPDATED
    )

    assert restore_branding_backup(
        updated, UPDATED
    ) == ORIGINAL


def test_update_modified_source_rejected(backup):
    with pytest.raises(BuildInfoError):
        update_branding_backup(
            backup, b"changed", UPDATED
        )


def test_serialization(backup):
    restored = BrandingBackup.from_dict(
        backup.to_dict()
    )

    assert restored == backup


def test_json_roundtrip(backup):
    data = json.loads(
        json.dumps(backup.to_dict())
    )

    assert BrandingBackup.from_dict(data) == backup


def test_html_backup():
    backup = create_branding_backup(
        "webif/status/status.html",
        ORIGINAL,
        BRANDED,
    )

    assert restore_branding_backup(
        backup, BRANDED
    ) == ORIGINAL


def test_crlf_preserved():
    original = b"line1\r\nline2\r\n"

    backup = create_branding_backup(
        "oscam.c", original, BRANDED
    )

    assert restore_branding_backup(
        backup, BRANDED
    ) == original


def test_unicode_preserved():
    original = "Grüße".encode("utf-8")

    backup = create_branding_backup(
        "oscam.c", original, BRANDED
    )

    assert restore_branding_backup(
        backup, BRANDED
    ) == original


@pytest.mark.parametrize("filename", [
    "../oscam.c",
    "/oscam.c",
    "config.h",
    "other.html",
    "",
    None,
])
def test_invalid_filename(filename):
    with pytest.raises(BuildInfoError):
        create_branding_backup(
            filename, ORIGINAL, BRANDED
        )


@pytest.mark.parametrize("content", [
    None, "", b"", 123,
])
def test_invalid_original(content):
    with pytest.raises(BuildInfoError):
        create_branding_backup(
            "oscam.c", content, BRANDED
        )


def test_invalid_branded():
    with pytest.raises(BuildInfoError):
        create_branding_backup(
            "oscam.c", ORIGINAL, b""
        )


def test_corrupted_original(backup):
    data = backup.to_dict()
    data["original"] = "Y29ycnVwdGVk"

    with pytest.raises(BuildInfoError):
        BrandingBackup.from_dict(data)


def test_invalid_encoding(backup):
    data = backup.to_dict()
    data["original"] = "!!!"

    with pytest.raises(BuildInfoError):
        BrandingBackup.from_dict(data)


@pytest.mark.parametrize("version", [
    0, 2, True, "1", None,
])
def test_invalid_version(backup, version):
    data = backup.to_dict()
    data["version"] = version

    with pytest.raises(BuildInfoError):
        BrandingBackup.from_dict(data)


def test_missing_field(backup):
    data = backup.to_dict()
    del data["original"]

    with pytest.raises(BuildInfoError):
        BrandingBackup.from_dict(data)


def test_unknown_field(backup):
    data = backup.to_dict()
    data["unknown"] = True

    with pytest.raises(BuildInfoError):
        BrandingBackup.from_dict(data)


def test_invalid_checksum(backup):
    data = backup.to_dict()
    data["branded_sha256"] = "invalid"

    with pytest.raises(BuildInfoError):
        BrandingBackup.from_dict(data)


def test_invalid_backup():
    with pytest.raises(BuildInfoError):
        restore_branding_backup(None, BRANDED)


def test_multiple_updates(backup):
    current = BRANDED

    for number in range(10):
        replacement = f"branding {number}".encode()

        backup = update_branding_backup(
            backup, current, replacement
        )

        current = replacement

    assert restore_branding_backup(
        backup, current
    ) == ORIGINAL

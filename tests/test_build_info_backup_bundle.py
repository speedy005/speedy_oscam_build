import json
import pytest

from app.services.build_info.settings import BuildInfoError
from app.services.build_info.backup import create_branding_backup
from app.services.build_info.backup_bundle import (
    BrandingBackupBundle,
    restore_bundle,
    update_bundle,
)


C_FILE = "oscam.c"
HTML_FILE = "webif/status/status.html"

ORIGINAL = {
    C_FILE: b"original C\n",
    HTML_FILE: b"original HTML\n",
}

BRANDED = {
    C_FILE: b"branded C\n",
    HTML_FILE: b"branded HTML\n",
}

UPDATED = {
    C_FILE: b"updated C\n",
    HTML_FILE: b"updated HTML\n",
}

IDENTITY = {
    "source_id": "speedy005",
    "revision": "test-revision",
}


@pytest.fixture
def bundle():
    return BrandingBackupBundle(
        **IDENTITY,
        backups=tuple(
            create_branding_backup(
                name,
                ORIGINAL[name],
                BRANDED[name],
            )
            for name in ORIGINAL
        ),
    )


def test_create_bundle(bundle):
    assert len(bundle.backups) == 2


def test_restore_both_files(bundle):
    assert restore_bundle(
        bundle, BRANDED, **IDENTITY
    ) == ORIGINAL


def test_json_roundtrip(bundle):
    data = json.loads(
        json.dumps(bundle.to_dict())
    )

    assert BrandingBackupBundle.from_dict(data) == bundle


def test_update_both_files(bundle):
    updated = update_bundle(
        bundle, BRANDED, UPDATED, **IDENTITY
    )

    assert restore_bundle(
        updated, UPDATED, **IDENTITY
    ) == ORIGINAL


def test_original_checksums_preserved(bundle):
    updated = update_bundle(
        bundle, BRANDED, UPDATED, **IDENTITY
    )

    assert [
        item.original_sha256
        for item in updated.backups
    ] == [
        item.original_sha256
        for item in bundle.backups
    ]


@pytest.mark.parametrize("filename", [
    C_FILE, HTML_FILE,
])
def test_external_changes_rejected(bundle, filename):
    current = dict(BRANDED)
    current[filename] = b"external changes"

    with pytest.raises(BuildInfoError):
        restore_bundle(
            bundle, current, **IDENTITY
        )


def test_wrong_source(bundle):
    with pytest.raises(BuildInfoError):
        restore_bundle(
            bundle,
            BRANDED,
            source_id="other-source",
            revision=IDENTITY["revision"],
        )


def test_wrong_revision(bundle):
    with pytest.raises(BuildInfoError):
        restore_bundle(
            bundle,
            BRANDED,
            source_id=IDENTITY["source_id"],
            revision="other-revision",
        )


def test_missing_file(bundle):
    with pytest.raises(BuildInfoError):
        restore_bundle(
            bundle,
            {C_FILE: BRANDED[C_FILE]},
            **IDENTITY,
        )


def test_extra_file(bundle):
    current = dict(BRANDED)
    current["other.c"] = b"other"

    with pytest.raises(BuildInfoError):
        restore_bundle(
            bundle, current, **IDENTITY
        )


def test_duplicate_backup(bundle):
    with pytest.raises(BuildInfoError):
        BrandingBackupBundle(
            **IDENTITY,
            backups=(
                bundle.backups[0],
                bundle.backups[0],
            ),
        )


def test_empty_bundle():
    with pytest.raises(BuildInfoError):
        BrandingBackupBundle(
            **IDENTITY,
            backups=(),
        )


def test_single_file_bundle(bundle):
    single = BrandingBackupBundle(
        **IDENTITY,
        backups=(bundle.backups[0],),
    )

    assert restore_bundle(
        single,
        {C_FILE: BRANDED[C_FILE]},
        **IDENTITY,
    ) == {C_FILE: ORIGINAL[C_FILE]}


@pytest.mark.parametrize("value", [
    None, "", " ", 123, "test\n", "x" * 257,
])
def test_invalid_source_id(bundle, value):
    with pytest.raises(BuildInfoError):
        BrandingBackupBundle(
            source_id=value,
            revision=IDENTITY["revision"],
            backups=bundle.backups,
        )


@pytest.mark.parametrize("value", [
    None, "", " ", 123, "test\n", "x" * 257,
])
def test_invalid_revision(bundle, value):
    with pytest.raises(BuildInfoError):
        BrandingBackupBundle(
            source_id=IDENTITY["source_id"],
            revision=value,
            backups=bundle.backups,
        )


@pytest.mark.parametrize("version", [
    0, 2, True, "1", None,
])
def test_invalid_version(bundle, version):
    data = bundle.to_dict()
    data["version"] = version

    with pytest.raises(BuildInfoError):
        BrandingBackupBundle.from_dict(data)


def test_missing_field(bundle):
    data = bundle.to_dict()
    del data["revision"]

    with pytest.raises(BuildInfoError):
        BrandingBackupBundle.from_dict(data)


def test_unknown_field(bundle):
    data = bundle.to_dict()
    data["unknown"] = True

    with pytest.raises(BuildInfoError):
        BrandingBackupBundle.from_dict(data)


def test_missing_replacement(bundle):
    with pytest.raises(BuildInfoError):
        update_bundle(
            bundle,
            BRANDED,
            {C_FILE: UPDATED[C_FILE]},
            **IDENTITY,
        )


def test_update_external_changes(bundle):
    current = dict(BRANDED)
    current[HTML_FILE] = b"external changes"

    with pytest.raises(BuildInfoError):
        update_bundle(
            bundle,
            current,
            UPDATED,
            **IDENTITY,
        )


def test_invalid_backup_entry():
    with pytest.raises(BuildInfoError):
        BrandingBackupBundle(
            **IDENTITY,
            backups=(None,),
        )


def test_multiple_updates(bundle):
    current = dict(BRANDED)

    for number in range(10):
        replacements = {
            name: f"branding {number} {name}".encode()
            for name in current
        }

        bundle = update_bundle(
            bundle,
            current,
            replacements,
            **IDENTITY,
        )

        current = replacements

    assert restore_bundle(
        bundle, current, **IDENTITY
    ) == ORIGINAL


def test_input_unchanged(bundle):
    current = dict(BRANDED)

    restore_bundle(
        bundle, current, **IDENTITY
    )

    assert current == BRANDED

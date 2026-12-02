from dataclasses import replace

import pytest

from app.services.build_info.settings import (
    BrandingSettings,
    BuildInfoError,
)
from app.services.build_info.metadata import BuildMetadata
from app.services.build_info.service import (
    prepare_branding,
    C_FILE,
    HTML_FILE,
)
from app.services.build_info.html_branding import COMMIT_LINK
from app.services.build_info.backup_bundle import restore_bundle


ORIGINAL = {
    C_FILE: (
        b'\tfprintf(fp, "Build Date:     %s\\n", CS_BUILD_DATE);\n'
        b'\tfprintf(fp, "Version:        %s@%s\\n", CS_VERSION, CS_GIT_COMMIT);\n'
        b'\tfprintf(fp, "Compiler:       %s\\n", CS_TARGET);\n'
        b'#ifdef WEBIF\n'
        b'\tfprintf(fp, "WebifPort: %d\\n", cfg.http_port);\n'
        b'#endif\n'
    ),
    HTML_FILE: (COMMIT_LINK + "\n").encode(),
}

IDENTITY = {
    "source_id": "speedy005",
    "revision": "test-revision",
}

SETTINGS = BrandingSettings()

METADATA = BuildMetadata(
    toolchain="arm_7a",
    libraries=("SSL_3.5.0",),
    patches=("oscam-emu.patch",),
)


def prepare(files=None, **options):
    arguments = {
        **IDENTITY,
        "settings": SETTINGS,
        "metadata": METADATA,
    }

    arguments.update(options)

    return prepare_branding(
        ORIGINAL if files is None else files,
        **arguments,
    )


def test_combined_branding():
    result = prepare()

    assert b"OSCam-Emu-Icam" in result.files[C_FILE]
    assert b"arm_7a" in result.files[C_FILE]
    assert b"SSL_3.5.0" in result.files[C_FILE]
    assert b"oscam-emu.patch" in result.files[C_FILE]
    assert b"by speedy005" in result.files[HTML_FILE]


def test_changed_files():
    result = prepare()

    assert set(result.changed_files) == {
        C_FILE, HTML_FILE,
    }


def test_backup_created():
    result = prepare()

    assert result.backup is not None
    assert len(result.backup.backups) == 2


def test_original_restorable():
    result = prepare()

    assert restore_bundle(
        result.backup,
        result.files,
        **IDENTITY,
    ) == ORIGINAL


def test_update_branding():
    first = prepare()

    second = prepare(
        first.files,
        backup=first.backup,
        settings=replace(
            SETTINGS,
            camname="My OSCam",
        ),
    )

    assert b"My OSCam" in second.files[C_FILE]
    assert b"OSCam-Emu-Icam" not in second.files[C_FILE]


def test_update_preserves_original():
    first = prepare()

    second = prepare(
        first.files,
        backup=first.backup,
        metadata=BuildMetadata(toolchain="NEW"),
    )

    assert restore_bundle(
        second.backup,
        second.files,
        **IDENTITY,
    ) == ORIGINAL


def test_idempotent_update():
    first = prepare()

    second = prepare(
        first.files,
        backup=first.backup,
    )

    assert second.files == first.files
    assert second.changed_files == ()
    assert second.backup == first.backup


def test_disable_branding():
    first = prepare()

    restored = prepare(
        first.files,
        backup=first.backup,
        settings=replace(SETTINGS, enabled=False),
    )

    assert restored.files == ORIGINAL
    assert restored.backup is None


def test_disabled_original():
    result = prepare(
        settings=replace(SETTINGS, enabled=False),
    )

    assert result.files == ORIGINAL
    assert result.changed_files == ()
    assert result.backup is None


def test_c_only():
    result = prepare(enable_html=False)

    assert result.files[C_FILE] != ORIGINAL[C_FILE]
    assert result.files[HTML_FILE] == ORIGINAL[HTML_FILE]


def test_html_only():
    result = prepare(enable_c=False)

    assert result.files[C_FILE] == ORIGINAL[C_FILE]
    assert result.files[HTML_FILE] != ORIGINAL[HTML_FILE]


def test_both_disabled():
    result = prepare(
        enable_c=False,
        enable_html=False,
    )

    assert result.files == ORIGINAL
    assert result.backup is None


def test_switch_to_html_only():
    first = prepare()

    second = prepare(
        first.files,
        backup=first.backup,
        enable_c=False,
    )

    assert second.files[C_FILE] == ORIGINAL[C_FILE]
    assert second.files[HTML_FILE] == first.files[HTML_FILE]


def test_custom_color():
    result = prepare(color="#ff0000")

    assert b"#ff0000" in result.files[HTML_FILE]


def test_commit_disabled():
    result = prepare(include_commit=False)

    assert b"CS_GIT_COMMIT" not in result.files[C_FILE]


def test_custom_date_prefix():
    result = prepare(date_prefix="gebaut am ")

    assert b"gebaut am " in result.files[C_FILE]


def test_external_changes_rejected():
    first = prepare()

    current = dict(first.files)
    current[C_FILE] += b"external change\n"

    with pytest.raises(BuildInfoError):
        prepare(current, backup=first.backup)


def test_wrong_revision():
    first = prepare()

    with pytest.raises(BuildInfoError):
        prepare(
            first.files,
            backup=first.backup,
            revision="different",
        )


def test_missing_c():
    with pytest.raises(BuildInfoError):
        prepare({
            HTML_FILE: ORIGINAL[HTML_FILE],
        })


def test_missing_html():
    with pytest.raises(BuildInfoError):
        prepare({
            C_FILE: ORIGINAL[C_FILE],
        })


def test_single_c_file():
    result = prepare(
        {C_FILE: ORIGINAL[C_FILE]},
        enable_html=False,
    )

    assert len(result.backup.backups) == 1


def test_single_html_file():
    result = prepare(
        {HTML_FILE: ORIGINAL[HTML_FILE]},
        enable_c=False,
    )

    assert len(result.backup.backups) == 1


def test_invalid_settings():
    with pytest.raises(BuildInfoError):
        prepare(settings=None)


def test_invalid_metadata():
    with pytest.raises(BuildInfoError):
        prepare(metadata=None)


@pytest.mark.parametrize("option", [
    "enable_c",
    "enable_html",
    "include_commit",
])
def test_invalid_option(option):
    with pytest.raises(BuildInfoError):
        prepare(**{option: "yes"})


def test_unknown_file():
    with pytest.raises(BuildInfoError):
        prepare({"unknown.c": b"test"})


def test_invalid_content():
    with pytest.raises(BuildInfoError):
        prepare({C_FILE: b""})


def test_input_unchanged():
    files = dict(ORIGINAL)

    prepare(files)

    assert files == ORIGINAL


def test_existing_webif_preserved():
    result = prepare()

    assert b"#ifdef WEBIF" in result.files[C_FILE]
    assert b"cfg.http_port" in result.files[C_FILE]


def test_no_duplicate_markers():
    first = prepare()

    second = prepare(
        first.files,
        backup=first.backup,
    )

    assert second.files[C_FILE].count(
        b"/* SPEEDY005_INFO_START */"
    ) == 1

    assert second.files[HTML_FILE].count(
        b"<!-- SPEEDY005_BUILD_START -->"
    ) == 1


def test_legacy_migration():
    files = dict(ORIGINAL)

    files[C_FILE] = files[C_FILE].replace(
        b'\tfprintf(fp, "Version:        %s@%s\\n", CS_VERSION, CS_GIT_COMMIT);\n',
        b'\tfprintf(fp, "Version:              Oscam-emu-icam-%s-build by speedy@%s\\n",\n'
        b'\t        CS_VERSION, CS_GIT_COMMIT);\n',
    )

    result = prepare(files)

    assert result.variant == "speedy005-old"

    assert restore_bundle(
        result.backup,
        result.files,
        **IDENTITY,
    ) == files

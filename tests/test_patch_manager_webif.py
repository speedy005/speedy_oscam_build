"""Offline tests for S3 WebIf integration."""

import pytest

from app.services.patch_manager.marker import (
    AppliedPatch,
    PatchMarker,
)

from app.services.patch_manager.webif import (
    PatchWebIfError,
    prepare_webif_patch,
)


CONFIG = (
    b"#ifndef OSCAM_CONFIG_H_\n"
    b"#define OSCAM_CONFIG_H_\n"
    b"\n"
    b"#endif //OSCAM_CONFIG_H_\n"
)

OSCAM = (
    b"#ifdef WEBIF\n"
    b'\tfprintf(fp, "WebifPort:      %d\\n", cfg.http_port);\n'
    b"#endif\n"
)


@pytest.fixture
def marker():
    return PatchMarker((
        AppliedPatch("oscam-emu.patch", "a" * 64),
        AppliedPatch("custom.patch", "b" * 64),
    ))


def test_webif_integration(marker):
    result = prepare_webif_patch(
        CONFIG, OSCAM, marker
    )

    assert result.changed

    assert (
        rb'#define NITROPATCHED "yes\n\t\toscam-emu.patch\n\t\tcustom.patch"'
        in result.config_data
    )

    assert (
        rb'fprintf(fp, "Patched:\t%s\n", NITROPATCHED);'
        in result.oscam_data
    )


def test_definition_position(marker):
    result = prepare_webif_patch(
        CONFIG, OSCAM, marker
    )

    assert result.config_data.index(
        b"#define NITROPATCHED"
    ) < result.config_data.index(
        b"#endif //OSCAM_CONFIG_H_"
    )


def test_webif_position(marker):
    result = prepare_webif_patch(
        CONFIG, OSCAM, marker
    )

    assert result.oscam_data.index(
        b"WebifPort:"
    ) < result.oscam_data.index(
        b"#ifdef NITROPATCHED"
    )


def test_original_source_preserved(marker):
    result = prepare_webif_patch(
        CONFIG, OSCAM, marker
    )

    lines = result.config_data.splitlines(
        keepends=True
    )

    restored = b"".join(
        line for line in lines
        if not line.startswith(b"#define NITROPATCHED")
    )

    assert restored == CONFIG


def test_idempotent(marker):
    first = prepare_webif_patch(
        CONFIG, OSCAM, marker
    )

    second = prepare_webif_patch(
        first.config_data,
        first.oscam_data,
        marker,
    )

    assert not second.changed
    assert second.config_data == first.config_data
    assert second.oscam_data == first.oscam_data


@pytest.mark.parametrize("indent", [
    b"",
    b" ",
    b"\t",
    b"    ",
    b"\t\t",
])
def test_indentation(marker, indent):
    source = OSCAM.replace(
        b"\tfprintf", indent + b"fprintf"
    )

    result = prepare_webif_patch(
        CONFIG, source, marker
    )

    assert (
        indent + b'fprintf(fp, "Patched:'
        in result.oscam_data
    )


@pytest.mark.parametrize("spaces", [
    1, 3, 6, 15, 24,
])
def test_webif_spacing(marker, spaces):
    source = OSCAM.replace(
        b"WebifPort:      ",
        b"WebifPort:" + b" " * spaces,
    )

    assert prepare_webif_patch(
        CONFIG, source, marker
    ).changed


def test_crlf(marker):
    config = CONFIG.replace(b"\n", b"\r\n")
    oscam = OSCAM.replace(b"\n", b"\r\n")

    result = prepare_webif_patch(
        config, oscam, marker
    )

    for data in (
        result.config_data,
        result.oscam_data,
    ):
        assert b"\n" not in data.replace(
            b"\r\n", b""
        )

    assert not prepare_webif_patch(
        result.config_data,
        result.oscam_data,
        marker,
    ).changed


def test_missing_config_anchor(marker):
    with pytest.raises(PatchWebIfError):
        prepare_webif_patch(
            b"#endif\n", OSCAM, marker
        )


def test_missing_webif_anchor(marker):
    with pytest.raises(PatchWebIfError):
        prepare_webif_patch(
            CONFIG, b"int main(void);\n", marker
        )


def test_duplicate_config_anchor(marker):
    with pytest.raises(PatchWebIfError):
        prepare_webif_patch(
            CONFIG + CONFIG, OSCAM, marker
        )


def test_duplicate_webif_anchor(marker):
    with pytest.raises(PatchWebIfError):
        prepare_webif_patch(
            CONFIG, OSCAM + OSCAM, marker
        )


def test_existing_definition_conflict(marker):
    with pytest.raises(PatchWebIfError):
        prepare_webif_patch(
            b'#define S3PATCHED "old.patch"\n'
            + CONFIG,
            OSCAM,
            marker,
        )


def test_existing_oscam_conflict(marker):
    with pytest.raises(PatchWebIfError):
        prepare_webif_patch(
            CONFIG,
            OSCAM + b"#ifdef S3PATCHED\n",
            marker,
        )


def test_changed_patch_list(marker):
    first = prepare_webif_patch(
        CONFIG, OSCAM, marker
    )

    changed = PatchMarker((
        AppliedPatch("different.patch", "c" * 64),
    ))

    with pytest.raises(PatchWebIfError):
        prepare_webif_patch(
            first.config_data,
            first.oscam_data,
            changed,
        )


@pytest.mark.parametrize("data", [
    b"",
    b"\x00",
    None,
    "not bytes",
])
def test_invalid_source(marker, data):
    with pytest.raises(PatchWebIfError):
        prepare_webif_patch(
            data, OSCAM, marker
        )


def test_invalid_marker():
    with pytest.raises(PatchWebIfError):
        prepare_webif_patch(
            CONFIG, OSCAM, None
        )


def test_mixed_line_endings(marker):
    with pytest.raises(PatchWebIfError):
        prepare_webif_patch(
            CONFIG.replace(
                b"\n", b"\r\n", 1
            ),
            OSCAM,
            marker,
        )


def test_nitro_original_yes_prefix(marker):
    result = prepare_webif_patch(
        CONFIG, OSCAM, marker
    )

    assert (
        rb'#define NITROPATCHED "yes\n\t\t'
        rb'oscam-emu.patch\n\t\tcustom.patch"'
    ) in result.config_data


def test_nitro_outside_webif_condition(marker):
    result = prepare_webif_patch(
        CONFIG, OSCAM, marker
    )

    assert (
        result.oscam_data.index(b"#ifdef WEBIF")
        < result.oscam_data.index(b"WebifPort:")
        < result.oscam_data.index(b"#endif")
        < result.oscam_data.index(b"#ifdef NITROPATCHED")
    )


def test_nitro_original_webif_block_preserved(marker):
    result = prepare_webif_patch(
        CONFIG, OSCAM, marker
    )

    assert OSCAM in result.oscam_data


@pytest.mark.parametrize("data", [
    OSCAM.replace(b"#ifdef WEBIF\n", b""),
    OSCAM.replace(b"#ifdef WEBIF", b"#ifdef OTHER"),
    OSCAM.replace(b"#endif\n", b""),
    OSCAM.replace(b"#endif\n", b"#else\n#endif\n"),
])
def test_nitro_invalid_webif_condition(marker, data):
    with pytest.raises(PatchWebIfError):
        prepare_webif_patch(CONFIG, data, marker)


def test_nitro_following_condition_preserved(marker):
    following = (
        b"\n#ifdef WITH_SIGNING\n"
        b"    signing_enabled();\n"
        b"#endif\n"
    )

    result = prepare_webif_patch(
        CONFIG,
        OSCAM + following,
        marker,
    )

    assert result.oscam_data.endswith(following)

    assert (
        result.oscam_data.index(b"#ifdef NITROPATCHED")
        < result.oscam_data.index(b"#ifdef WITH_SIGNING")
    )


def test_nitro_crlf_condition_position(marker):
    result = prepare_webif_patch(
        CONFIG.replace(b"\n", b"\r\n"),
        OSCAM.replace(b"\n", b"\r\n"),
        marker,
    )

    assert (
        b"#endif\r\n#ifdef NITROPATCHED\r\n"
        in result.oscam_data
    )

    assert b"\n" not in result.oscam_data.replace(
        b"\r\n", b""
    )


def test_nitro_corrected_integration_idempotent(marker):
    first = prepare_webif_patch(
        CONFIG, OSCAM, marker
    )

    second = prepare_webif_patch(
        first.config_data,
        first.oscam_data,
        marker,
    )

    assert first.changed
    assert not second.changed
    assert first.config_data == second.config_data
    assert first.oscam_data == second.oscam_data

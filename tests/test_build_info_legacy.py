import pytest

from app.services.build_info.settings import BuildInfoError
from app.services.build_info.legacy import migrate_legacy_branding
from app.services.build_info.version_branding import prepare_version_branding
from app.services.build_info.c_branding import prepare_c_branding
from app.services.build_info.metadata import BuildMetadata


DATE = (
    b'\tfprintf(fp, "Build Date:     %s\\n", CS_BUILD_DATE);\n'
)

VERSION = (
    b'\tfprintf(fp, "Version:        %s@%s\\n", CS_VERSION, CS_GIT_COMMIT);\n'
)

COMPILER = (
    b'\tfprintf(fp, "Compiler:       %s\\n", CS_TARGET);\n'
)

SUFFIX = (
    COMPILER
    + b'#ifdef S3PATCHED\n'
    + b'\tfprintf(fp, "Patched: %s\\n", S3PATCHED);\n'
    + b'#endif\n'
    + b'#ifdef WITH_SIGNING\n'
    + b'\tfprintf(fp, "Signature: %s\\n", signature);\n'
    + b'#endif\n'
)

ORIGINAL = DATE + VERSION + SUFFIX

OLD = (
    DATE
    + b'\tfprintf(fp, "Version:              Oscam-emu-icam-%s-build by speedy@%s\\n",\n'
    + b'\t        CS_VERSION, CS_GIT_COMMIT);\n'
    + SUFFIX
)

ROWS = [
    ("S3 mit", "-ggdb -pipe"),
    ("compiler_option", "-O2"),
    ("compress", "nein"),
    ("Toolchain", "arm_7a"),
    ("Bibliothek", "SSL_3.5.0"),
    ("Bibliothek", "LIB_USBB_1.0.29"),
    ("Bibliothek", "LIB_PCSC_2.3.3"),
    ("Bibliothek", "LIB_Curl_8.14.1"),
    ("Bibliothek", "CCID_1.6.2"),
    ("Bibliothek", "LIB_ZLIB_1.3.1"),
    ("Bibliothek", "libdvbcsa_1.1.0"),
    ("Patch", ""),
    ("Patch", ""),
    ("Patch", ""),
    ("Neon", "ja / 128"),
]

CURRENT = (
    b'\tfprintf(fp, "Build Date:           am%s\\n", CS_BUILD_DATE);\n'
    b'\tfprintf(fp, "Version:              OSCam-Emu-Icam %s\\n",\n'
    b'\t\tCS_VERSION);\n'
    + b"".join(
        f'\tfprintf(fp, "{label}  {value}\\n");\n'.encode()
        for label, value in ROWS
    )
    + SUFFIX
)


def test_original_unchanged():
    result = migrate_legacy_branding(ORIGINAL)

    assert result.variant == "original"
    assert not result.changed
    assert result.content == ORIGINAL


def test_old_migration():
    result = migrate_legacy_branding(OLD)

    assert result.variant == "speedy005-old"
    assert result.changed
    assert result.content == ORIGINAL


def test_current_migration():
    result = migrate_legacy_branding(CURRENT)

    assert result.variant == "speedy005-current"
    assert result.changed
    assert result.content == ORIGINAL


def test_imported_rows():
    result = migrate_legacy_branding(CURRENT)

    assert result.imported_rows == tuple(ROWS)


def test_imported_libraries():
    result = migrate_legacy_branding(CURRENT)

    assert sum(
        label == "Bibliothek"
        for label, value in result.imported_rows
    ) == 7


def test_original_block_saved():
    result = migrate_legacy_branding(CURRENT)

    assert result.original_block == CURRENT[:-len(SUFFIX)]


def test_signing_preserved():
    result = migrate_legacy_branding(CURRENT)

    assert result.content.endswith(SUFFIX)


def test_commit_restored():
    result = migrate_legacy_branding(CURRENT)

    assert b"CS_VERSION, CS_GIT_COMMIT" in result.content


def test_idempotent_migration():
    first = migrate_legacy_branding(CURRENT)
    second = migrate_legacy_branding(first.content)

    assert not second.changed
    assert second.content == first.content


def test_new_version_branding():
    migrated = migrate_legacy_branding(CURRENT)

    result = prepare_version_branding(
        migrated.content,
        camname="My OSCam",
    )

    assert b"My OSCam" in result.content


def test_combined_branding():
    migrated = migrate_legacy_branding(CURRENT)

    version = prepare_version_branding(migrated.content)

    result = prepare_c_branding(
        version.content,
        BuildMetadata(toolchain="NEW TOOLCHAIN"),
    )

    assert b"NEW TOOLCHAIN" in result.content
    assert b"SSL_3.5.0" not in result.content
    assert result.content.endswith(SUFFIX)


def test_crlf():
    result = migrate_legacy_branding(
        CURRENT.replace(b"\n", b"\r\n")
    )

    assert result.content == ORIGINAL.replace(
        b"\n", b"\r\n"
    )


def test_unknown_statement_rejected():
    source = CURRENT.replace(
        COMPILER,
        b'\tunknown_function();\n' + COMPILER,
    )

    with pytest.raises(BuildInfoError):
        migrate_legacy_branding(source)


def test_unknown_label_rejected():
    source = CURRENT.replace(
        b"Bibliothek", b"Unknown", 1
    )

    with pytest.raises(BuildInfoError):
        migrate_legacy_branding(source)


def test_missing_library_rejected():
    source = CURRENT.replace(
        b'\tfprintf(fp, "Bibliothek  SSL_3.5.0\\n");\n',
        b"",
    )

    with pytest.raises(BuildInfoError):
        migrate_legacy_branding(source)


def test_unknown_version_rejected():
    source = OLD.replace(
        b"Oscam-emu-icam-", b"Unknown-"
    )

    with pytest.raises(BuildInfoError):
        migrate_legacy_branding(source)


def test_duplicate_source_rejected():
    with pytest.raises(BuildInfoError):
        migrate_legacy_branding(CURRENT + CURRENT)


def test_missing_compiler_rejected():
    with pytest.raises(BuildInfoError):
        migrate_legacy_branding(
            CURRENT.replace(COMPILER, b"")
        )


@pytest.mark.parametrize("source", [
    None,
    b"",
    b"\x00",
    b"one\r\ntwo\n",
])
def test_invalid_source(source):
    with pytest.raises(BuildInfoError):
        migrate_legacy_branding(source)


def test_source_unchanged():
    original = bytes(CURRENT)

    migrate_legacy_branding(CURRENT)

    assert CURRENT == original

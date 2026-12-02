import json

import pytest

from app.services.toolchain_manager.download_catalog import (
    DownloadCatalogError,
    validate_entry,
    parse_download_catalog,
    load_download_catalog,
    find_download,
)


def sample_entry():
    return {
        "toolchain_id": "vuplus4k_armv7a",
        "version": "1.0.0",
        "provider": "Speedy",
        "url": "https://example.invalid/toolchain.tar.xz",
        "filename": "toolchain.tar.xz",
        "sha256": "a" * 64,
        "size_bytes": 1024,
    }


def catalog(entries):
    return json.dumps({
        "schema_version": 1,
        "toolchains": entries,
    })


def test_valid_entry():
    entry = validate_entry(sample_entry())

    assert entry.toolchain_id == "vuplus4k_armv7a"
    assert entry.version == "1.0.0"
    assert entry.size_bytes == 1024


def test_empty_catalog():
    assert parse_download_catalog(catalog([])) == ()


def test_valid_catalog():
    entries = parse_download_catalog(
        catalog([sample_entry()])
    )

    assert len(entries) == 1


def test_find_existing_download():
    entries = parse_download_catalog(
        catalog([sample_entry()])
    )

    assert find_download(
        "vuplus4k_armv7a", entries
    ) == entries[0]


def test_find_missing_download():
    assert find_download("unknown", ()) is None


def test_duplicate_toolchain():
    with pytest.raises(DownloadCatalogError):
        parse_download_catalog(
            catalog([sample_entry(), sample_entry()])
        )


def test_duplicate_case_insensitive():
    first = sample_entry()
    second = sample_entry()
    second["toolchain_id"] = "VUPLUS4K_ARMV7A"

    with pytest.raises(DownloadCatalogError):
        parse_download_catalog(
            catalog([first, second])
        )


def test_sha256_normalization():
    entry = sample_entry()
    entry["sha256"] = "A" * 64

    assert validate_entry(entry).sha256 == "a" * 64


@pytest.mark.parametrize("field,value", [
    ("toolchain_id", ""),
    ("toolchain_id", "../test"),
    ("toolchain_id", "/absolute"),
    ("toolchain_id", "invalid name"),
    ("version", ""),
    ("version", "1.0\n2.0"),
    ("provider", ""),
    ("provider", " Speedy"),
    ("sha256", "abc"),
    ("sha256", "g" * 64),
    ("sha256", "a" * 63),
    ("sha256", "a" * 65),
    ("filename", "../toolchain.tar.xz"),
    ("filename", "/toolchain.tar.xz"),
    ("filename", "toolchain.exe"),
    ("filename", "toolchain..tar.xz"),
    ("filename", ""),
    ("size_bytes", 0),
    ("size_bytes", -1),
    ("size_bytes", True),
    ("size_bytes", 1.5),
    ("size_bytes", "1024"),
    ("size_bytes", 9 * 1024**3),
    ("url", "http://example.invalid/toolchain.tar.xz"),
    ("url", "file:///toolchain.tar.xz"),
    ("url", "https:///toolchain.tar.xz"),
    ("url", "https://user@example.invalid/toolchain.tar.xz"),
    ("url", "https://example.invalid:8080/toolchain.tar.xz"),
    ("url", "https://example.invalid/toolchain.tar.xz#test"),
    ("url", "https://example.invalid/../toolchain.tar.xz"),
    ("url", "https://example.invalid/%2e%2e/toolchain.tar.xz"),
    ("url", "https://example.invalid/other.tar.xz"),
    ("url", "https://example.invalid/a b/toolchain.tar.xz"),
    ("url", "https://example.invalid/%00/toolchain.tar.xz"),
])
def test_invalid_entry(field, value):
    entry = sample_entry()
    entry[field] = value

    with pytest.raises(DownloadCatalogError):
        validate_entry(entry)


@pytest.mark.parametrize("field", list(sample_entry()))
def test_missing_field(field):
    entry = sample_entry()
    del entry[field]

    with pytest.raises(DownloadCatalogError):
        validate_entry(entry)


def test_unknown_field():
    entry = sample_entry()
    entry["unknown"] = "value"

    with pytest.raises(DownloadCatalogError):
        validate_entry(entry)


@pytest.mark.parametrize("text", [
    "",
    "{",
    "null",
    "[]",
    "{}",
    '{"schema_version": 2, "toolchains": []}',
    '{"schema_version": true, "toolchains": []}',
    '{"schema_version": 1, "toolchains": {}}',
    '{"schema_version": 1, "schema_version": 1, "toolchains": []}',
])
def test_invalid_catalog(text):
    with pytest.raises(DownloadCatalogError):
        parse_download_catalog(text)


def test_load_catalog(tmp_path):
    path = tmp_path / "downloads.json"
    path.write_text(
        catalog([sample_entry()]),
        encoding="utf-8",
    )

    assert len(load_download_catalog(path)) == 1


def test_invalid_encoding(tmp_path):
    path = tmp_path / "downloads.json"
    path.write_bytes(bytes([255, 254]))

    with pytest.raises(DownloadCatalogError):
        load_download_catalog(path)


def test_oversized_catalog():
    with pytest.raises(DownloadCatalogError):
        parse_download_catalog(" " * (4 * 1024**2 + 1))

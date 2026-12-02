import base64

import pytest

from app.services.toolchain_catalog import list_toolchains
from app.services.toolchain_manager_metadata import parse_toolchain_metadata


def make_config(url, checksum=None):
    encoded = base64.b64encode(url.encode()).decode()
    return {
        "_toolchainfilename": encoded,
        "_md5sum": checksum or ("a" * 32 + "  archive.tar.xz"),
    }


def test_all_original_toolchains_are_valid():
    items = list_toolchains()
    assert len(items) == 101

    for item in items:
        metadata = parse_toolchain_metadata(item["config"])
        assert metadata["url"].startswith("https://")
        assert metadata["url_filename"] == metadata["expected_filename"]


def test_valid_url_is_accepted():
    config = make_config(
        "https://toolchains.bootlin.com/archive.tar.xz",
        "a" * 32 + "  archive.tar.xz",
    )
    result = parse_toolchain_metadata(config)
    assert result["host"] == "toolchains.bootlin.com"


@pytest.mark.parametrize(
    "url",
    [
        "http://toolchains.bootlin.com/archive.tar.xz",
        "https://example.com/archive.tar.xz",
        "https://user:pass@toolchains.bootlin.com/archive.tar.xz",
        "https://toolchains.bootlin.com:8443/archive.tar.xz",
    ],
)
def test_unsafe_urls_are_rejected(url):
    with pytest.raises(ValueError):
        parse_toolchain_metadata(make_config(url))


def test_invalid_md5_is_rejected():
    config = make_config(
        "https://toolchains.bootlin.com/archive.tar.xz",
        "invalid  archive.tar.xz",
    )
    with pytest.raises(ValueError):
        parse_toolchain_metadata(config)


def test_filename_mismatch_is_rejected():
    config = make_config(
        "https://toolchains.bootlin.com/other.tar.xz",
        "a" * 32 + "  archive.tar.xz",
    )
    with pytest.raises(ValueError, match="Archivname"):
        parse_toolchain_metadata(config)


def test_invalid_base64_is_rejected():
    config = {
        "_toolchainfilename": "not-valid-base64!",
        "_md5sum": "a" * 32 + "  archive.tar.xz",
    }
    with pytest.raises(ValueError):
        parse_toolchain_metadata(config)

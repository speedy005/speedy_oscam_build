import hashlib

import httpx
import pytest

from app.services import toolchain_manager_download as downloader


def metadata(payload: bytes) -> dict:
    return {
        "url": "https://simplebuild.dedyn.io/archive.tar.xz",
        "expected_filename": "archive.tar.xz",
        "expected_md5": hashlib.md5(payload).hexdigest(),
    }


def mock_client(monkeypatch, handler):
    original_client = httpx.Client
    transport = httpx.MockTransport(handler)

    def factory(**kwargs):
        return original_client(transport=transport, **kwargs)

    monkeypatch.setattr(downloader.httpx, "Client", factory)


def test_successful_download_is_verified_and_stored(tmp_path, monkeypatch):
    payload = b"offline test archive"

    mock_client(
        monkeypatch,
        lambda request: httpx.Response(200, content=payload),
    )

    result = downloader.download_toolchain(
        metadata(payload),
        tmp_path,
    )

    target = tmp_path / "archive.tar.xz"

    assert target.read_bytes() == payload
    assert result["verified"] is True
    assert result["size_bytes"] == len(payload)
    assert result["md5"] == hashlib.md5(payload).hexdigest()
    assert result["sha256"] == hashlib.sha256(payload).hexdigest()
    assert result["redirects"] == 0


def test_wrong_md5_does_not_store_archive(tmp_path, monkeypatch):
    payload = b"wrong checksum"

    mock_client(
        monkeypatch,
        lambda request: httpx.Response(200, content=payload),
    )

    invalid_metadata = metadata(payload)
    invalid_metadata["expected_md5"] = "0" * 32

    with pytest.raises(ValueError, match="MD5-Prüfung"):
        downloader.download_toolchain(invalid_metadata, tmp_path)

    assert not (tmp_path / "archive.tar.xz").exists()
    assert not list(tmp_path.glob("*.part"))


def test_download_size_limit_is_enforced(tmp_path, monkeypatch):
    payload = b"this is too large"

    mock_client(
        monkeypatch,
        lambda request: httpx.Response(200, content=payload),
    )

    with pytest.raises(ValueError, match="Größenlimit"):
        downloader.download_toolchain(
            metadata(payload),
            tmp_path,
            max_bytes=4,
        )

    assert not (tmp_path / "archive.tar.xz").exists()


def test_untrusted_redirect_is_rejected(tmp_path, monkeypatch):
    mock_client(
        monkeypatch,
        lambda request: httpx.Response(
            302,
            headers={"Location": "https://example.com/archive.tar.xz"},
        ),
    )

    with pytest.raises(ValueError, match="Nicht freigegebener"):
        downloader.download_toolchain(
            metadata(b"unused"),
            tmp_path,
        )

    assert not (tmp_path / "archive.tar.xz").exists()


def test_existing_archive_is_not_overwritten(tmp_path):
    target = tmp_path / "archive.tar.xz"
    target.write_bytes(b"keep this file")

    with pytest.raises(FileExistsError):
        downloader.download_toolchain(
            metadata(b"new content"),
            tmp_path,
        )

    assert target.read_bytes() == b"keep this file"


@pytest.mark.parametrize(
    "url",
    [
        "http://simplebuild.dedyn.io/archive.tar.xz",
        "https://example.com/archive.tar.xz",
        "https://user:password@simplebuild.dedyn.io/archive.tar.xz",
        "https://simplebuild.dedyn.io:8443/archive.tar.xz",
        "https://simplebuild.dedyn.io/a/../archive.tar.xz",
    ],
)
def test_unsafe_download_urls_are_rejected(url):
    with pytest.raises(ValueError):
        downloader.validate_download_url(url)

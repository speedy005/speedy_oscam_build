from dataclasses import replace
from email.message import Message
import hashlib
import io

import pytest

from installer import github_download as module
from installer.github_download import (
    DownloadError,
    download_latest_release,
    download_release_asset,
    validate_redirect,
)
from installer.github_release import (
    GITHUB_API_URL,
    MANIFEST_NAME,
    ReleaseAsset,
    _asset_url,
)


class FakeResponse(io.BytesIO):
    def __init__(
        self,
        content,
        *,
        url=GITHUB_API_URL,
        status=200,
        headers=(),
    ):
        super().__init__(content)
        self.url = url
        self.status = status
        self.headers = Message()

        for key, value in headers:
            self.headers[key] = value

    def getcode(self):
        return self.status

    def geturl(self):
        return self.url


class FakeOpener:
    def __init__(self, response):
        self.response = response
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        return self.response


@pytest.fixture(autouse=True)
def prohibit_real_network(monkeypatch):
    def forbidden():
        pytest.fail("Real network access prohibited.")

    monkeypatch.setattr(
        module, "_create_opener", forbidden
    )


@pytest.fixture
def asset():
    return ReleaseAsset(
        name=MANIFEST_NAME,
        url=_asset_url("v1.0.0", MANIFEST_NAME),
        size=4,
    )


def test_api_download():
    opener = FakeOpener(
        FakeResponse(b"test")
    )

    result = download_latest_release(opener=opener)

    assert result.content == b"test"
    assert result.size == 4
    assert result.checksum_verified is False

    request, timeout = opener.requests[0]

    assert request.full_url == GITHUB_API_URL
    assert request.get_method() == "GET"
    assert timeout == module.CONNECT_TIMEOUT


def test_verified_asset(asset):
    expected = hashlib.sha256(b"test").hexdigest()

    opener = FakeOpener(
        FakeResponse(b"test", url=asset.url)
    )

    result = download_release_asset(
        asset,
        "1.0.0",
        expected_sha256=expected,
        opener=opener,
    )

    assert result.content == b"test"
    assert result.sha256 == expected
    assert result.checksum_verified is True


def test_checksum_mismatch(asset):
    opener = FakeOpener(
        FakeResponse(b"test", url=asset.url)
    )

    with pytest.raises(
        DownloadError, match="SHA256 mismatch"
    ):
        download_release_asset(
            asset,
            "1.0.0",
            expected_sha256="0" * 64,
            opener=opener,
        )


def test_progress(asset, monkeypatch):
    monkeypatch.setattr(module, "CHUNK_SIZE", 2)

    events = []

    download_release_asset(
        asset,
        "1.0.0",
        progress=lambda done, total: events.append(
            (done, total)
        ),
        opener=FakeOpener(
            FakeResponse(b"test", url=asset.url)
        ),
    )

    assert events == [(0, 4), (2, 4), (4, 4)]


@pytest.mark.parametrize(
    "host",
    [
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
    ],
)
def test_allowed_redirect(asset, host):
    target = "https://" + host + "/asset?token=test"

    assert validate_redirect(asset.url, target) == target

    result = download_release_asset(
        asset,
        "1.0.0",
        opener=FakeOpener(
            FakeResponse(b"test", url=target)
        ),
    )

    assert result.content == b"test"


@pytest.mark.parametrize(
    "target",
    [
        "http://release-assets.githubusercontent.com/file",
        "https://example.com/file",
        "https://localhost/file",
        "https://127.0.0.1/file",
        "https://169.254.169.254/file",
        "https://github.com.evil.example/file",
        "https://github.com@evil.example/file",
        "https://user@objects.githubusercontent.com/file",
        "https://objects.githubusercontent.com:444/file",
        "https://objects.githubusercontent.com/file#fragment",
        "https://objects.githubusercontent.com/",
    ],
)
def test_rejected_redirect(asset, target):
    with pytest.raises(DownloadError):
        validate_redirect(asset.url, target)


def test_api_redirect_rejected():
    with pytest.raises(DownloadError):
        validate_redirect(
            GITHUB_API_URL,
            "https://objects.githubusercontent.com/file",
        )


def test_unapproved_final_url(asset):
    with pytest.raises(DownloadError):
        download_release_asset(
            asset,
            "1.0.0",
            opener=FakeOpener(
                FakeResponse(
                    b"test",
                    url="https://example.com/file",
                )
            ),
        )


@pytest.mark.parametrize(
    "status", [201, 206, 301, 404, 429, 500]
)
def test_invalid_http_status(status):
    with pytest.raises(DownloadError):
        download_latest_release(
            opener=FakeOpener(
                FakeResponse(b"test", status=status)
            )
        )


@pytest.mark.parametrize(
    "value",
    ["0", "-1", "invalid", "9999999999999", "1.5"],
)
def test_invalid_content_length(value):
    with pytest.raises(DownloadError):
        download_latest_release(
            opener=FakeOpener(
                FakeResponse(
                    b"test",
                    headers=[("Content-Length", value)],
                )
            )
        )


def test_duplicate_content_length():
    with pytest.raises(DownloadError):
        download_latest_release(
            opener=FakeOpener(
                FakeResponse(
                    b"test",
                    headers=[
                        ("Content-Length", "4"),
                        ("Content-Length", "4"),
                    ],
                )
            )
        )


def test_declared_size_mismatch(asset):
    with pytest.raises(DownloadError):
        download_release_asset(
            asset,
            "1.0.0",
            opener=FakeOpener(
                FakeResponse(
                    b"test",
                    url=asset.url,
                    headers=[("Content-Length", "5")],
                )
            ),
        )


@pytest.mark.parametrize(
    "content", [b"", b"abc", b"abcde"]
)
def test_incorrect_asset_size(asset, content):
    with pytest.raises(DownloadError):
        download_release_asset(
            asset,
            "1.0.0",
            opener=FakeOpener(
                FakeResponse(content, url=asset.url)
            ),
        )


def test_api_size_limit(monkeypatch):
    monkeypatch.setattr(module, "MAX_API_BYTES", 3)

    with pytest.raises(DownloadError):
        download_latest_release(
            opener=FakeOpener(
                FakeResponse(b"test")
            )
        )


def test_compressed_response_rejected():
    with pytest.raises(DownloadError):
        download_latest_release(
            opener=FakeOpener(
                FakeResponse(
                    b"test",
                    headers=[("Content-Encoding", "gzip")],
                )
            )
        )


def test_wrong_repository_asset(asset):
    invalid = replace(
        asset,
        url="https://github.com/other/repo/file",
    )

    with pytest.raises(DownloadError):
        download_release_asset(
            invalid,
            "1.0.0",
            opener=FakeOpener(
                FakeResponse(b"test")
            ),
        )


def test_wrong_version_asset(asset):
    with pytest.raises(DownloadError):
        download_release_asset(
            asset,
            "2.0.0",
            opener=FakeOpener(
                FakeResponse(b"test")
            ),
        )


def test_unsupported_asset(asset):
    invalid = replace(asset, name="unknown.zip")

    with pytest.raises(DownloadError):
        download_release_asset(
            invalid,
            "1.0.0",
            opener=FakeOpener(
                FakeResponse(b"test")
            ),
        )


def test_network_failure():
    class BrokenOpener:
        def open(self, *args, **kwargs):
            raise OSError("Simulated network failure")

    with pytest.raises(DownloadError):
        download_latest_release(opener=BrokenOpener())


def test_total_timeout(monkeypatch):
    values = iter([0, module.TOTAL_TIMEOUT + 1])

    monkeypatch.setattr(
        module.time,
        "monotonic",
        lambda: next(values),
    )

    with pytest.raises(
        DownloadError, match="time limit"
    ):
        download_latest_release(
            opener=FakeOpener(
                FakeResponse(b"test")
            )
        )


def test_response_closed_after_failure(asset):
    response = FakeResponse(
        b"wrong size",
        url=asset.url,
    )

    with pytest.raises(DownloadError):
        download_release_asset(
            asset,
            "1.0.0",
            opener=FakeOpener(response),
        )

    assert response.closed


def test_invalid_checksum_before_request(asset):
    opener = FakeOpener(
        FakeResponse(b"test", url=asset.url)
    )

    with pytest.raises(DownloadError):
        download_release_asset(
            asset,
            "1.0.0",
            expected_sha256="invalid",
            opener=opener,
        )

    assert opener.requests == []


def test_invalid_progress_before_request(asset):
    opener = FakeOpener(
        FakeResponse(b"test", url=asset.url)
    )

    with pytest.raises(DownloadError):
        download_release_asset(
            asset,
            "1.0.0",
            progress="invalid",
            opener=opener,
        )

    assert opener.requests == []

import hashlib
import socket

from dataclasses import replace
from unittest.mock import Mock

import pytest

from app.services.toolchain_manager.download_catalog import (
    ToolchainDownload,
)

from app.services.toolchain_manager.verified_downloader import (
    ToolchainDownloadError,
    ToolchainDownloadUnavailable,
    select_download,
    download_toolchain_archive,
)

from app.services.download_engine.response import (
    DownloadResponse,
)

from app.services.download_engine.control import (
    DownloadControl,
    DownloadCancelled,
)

from app.services.download_engine.streaming import (
    StreamIntegrityError,
)


from app.services.download_engine.providers import (
    ProviderPolicy,
)


TEST_PROVIDER_POLICY = ProviderPolicy(
    provider="speedy005",
    initial_hosts=("downloads.example.org",),
    redirect_hosts=("downloads.example.org",),
)


DATA = b"synthetic toolchain archive"
SHA = hashlib.sha256(DATA).hexdigest()

ENTRY = ToolchainDownload(
    toolchain_id="vuplus4k_armv7a",
    version="1.0.0",
    provider="speedy005",
    url="https://downloads.example.org/toolchain.tar.xz",
    filename="toolchain.tar.xz",
    sha256=SHA,
    size_bytes=len(DATA),
)


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real network access forbidden.")

    for name in (
        "socket",
        "getaddrinfo",
        "create_connection",
    ):
        monkeypatch.setattr(socket, name, forbidden)


def resolver(*args):
    return ["93.184.216.34"]


def reply(data=DATA):
    return DownloadResponse(
        status=200,
        headers={
            "Content-Length": str(len(data)),
        },
        chunks=[data],
        close=Mock(),
    )


def download(directory, **options):
    settings = {
        "catalog": [ENTRY],
        "provider_policies": [TEST_PROVIDER_POLICY],
        "resolver": resolver,
        "transport": lambda target: reply(),
    }

    settings.update(options)

    return download_toolchain_archive(
        ENTRY.toolchain_id,
        directory,
        **settings,
    )


def test_select_download():
    assert select_download(
        ENTRY.toolchain_id,
        [ENTRY],
    ) == ENTRY


def test_empty_catalog():
    with pytest.raises(
        ToolchainDownloadUnavailable
    ):
        select_download(
            ENTRY.toolchain_id,
            [],
        )


def test_unknown_toolchain():
    with pytest.raises(
        ToolchainDownloadUnavailable
    ):
        select_download(
            "unknown",
            [ENTRY],
        )


def test_duplicate_toolchain():
    with pytest.raises(
        ToolchainDownloadError,
        match="Ambiguous",
    ):
        select_download(
            ENTRY.toolchain_id,
            [ENTRY, ENTRY],
        )


@pytest.mark.parametrize("value", [
    "",
    None,
    True,
    "../toolchain",
    "/tmp/toolchain",
    "a/b",
    "a\\b",
    "a..b",
    "a b",
    "a\nb",
    "a" * 129,
])
def test_invalid_toolchain_id(value):
    with pytest.raises(
        ToolchainDownloadError
    ):
        select_download(
            value,
            [ENTRY],
        )


@pytest.mark.parametrize("entry", [
    None,
    {},
    "invalid",
    123,
])
def test_invalid_catalog_entry(entry):
    with pytest.raises(
        ToolchainDownloadError
    ):
        select_download(
            ENTRY.toolchain_id,
            [entry],
        )


def test_successful_download(tmp_path):
    response = reply()

    result = download(
        tmp_path,
        transport=lambda target: response,
    )

    assert result.toolchain_id == ENTRY.toolchain_id
    assert result.version == ENTRY.version
    assert result.provider == ENTRY.provider

    assert (
        result.download.archive.path.read_bytes()
        == DATA
    )

    assert result.download.archive.sha256 == SHA

    response.close.assert_called_once()


def test_no_fallback_download(tmp_path):
    transport = Mock()
    dns = Mock()

    with pytest.raises(
        ToolchainDownloadUnavailable
    ):
        download(
            tmp_path,
            catalog=[],
            transport=transport,
            resolver=dns,
        )

    transport.assert_not_called()
    dns.assert_not_called()

    assert list(tmp_path.iterdir()) == []


def test_catalog_url_used(tmp_path):
    transport = Mock(return_value=reply())

    download(
        tmp_path,
        transport=transport,
    )

    target = transport.call_args.args[0]

    assert target.url == ENTRY.url


def test_wrong_checksum(tmp_path):
    invalid = replace(
        ENTRY,
        sha256="0" * 64,
    )

    with pytest.raises(StreamIntegrityError):
        download(
            tmp_path,
            catalog=[invalid],
        )

    assert list(tmp_path.iterdir()) == []


def test_progress_forwarded(tmp_path):
    snapshots = []

    download(
        tmp_path,
        on_progress=snapshots.append,
    )

    assert snapshots[-1].percent == 100
    assert snapshots[-1].transfer_complete


def test_cancelled_download(tmp_path):
    control = DownloadControl()
    control.cancel()

    transport = Mock()

    with pytest.raises(DownloadCancelled):
        download(
            tmp_path,
            control=control,
            transport=transport,
        )

    transport.assert_not_called()

    assert list(tmp_path.iterdir()) == []


def test_multiple_catalog_entries(tmp_path):
    other = replace(
        ENTRY,
        toolchain_id="other_toolchain",
        version="2.0.0",
    )

    result = download(
        tmp_path,
        catalog=[other, ENTRY],
    )

    assert result.version == ENTRY.version
    assert result.toolchain_id == ENTRY.toolchain_id

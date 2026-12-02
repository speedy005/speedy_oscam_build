import hashlib
import socket

from unittest.mock import Mock

import pytest

from app.services.download_engine.service import (
    download_verified_archive,
)

from app.services.download_engine.response import (
    DownloadResponse,
    DownloadTransportError,
)

from app.services.download_engine.streaming import (
    StreamIntegrityError,
)

from app.services.download_engine.control import (
    DownloadControl,
    DownloadCancelled,
    DownloadDeadlineExceeded,
)

from app.services.download_engine.network import (
    DownloadSecurityError,
)


DATA = b"synthetic toolchain archive"
SHA = hashlib.sha256(DATA).hexdigest()
NAME = "toolchain.tar.xz"
URL = "https://downloads.example.org/" + NAME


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


def reply(chunks=None, headers=None, status=200):
    return DownloadResponse(
        status=status,
        headers=headers if headers is not None else {
            "Content-Length": str(len(DATA)),
        },
        chunks=[DATA] if chunks is None else chunks,
        close=Mock(),
    )


def download(directory, transport, **options):
    settings = {
        "expected_size": len(DATA),
        "expected_sha256": SHA,
        "resolver": resolver,
        "transport": transport,
    }

    settings.update(options)

    return download_verified_archive(
        URL,
        directory,
        NAME,
        **settings,
    )


def test_successful_download(tmp_path):
    response = reply()

    result = download(
        tmp_path,
        lambda target: response,
    )

    assert result.archive.path.read_bytes() == DATA
    assert result.archive.sha256 == SHA
    assert result.archive.size_bytes == len(DATA)
    assert result.original_url == URL
    assert result.final_url == URL
    assert result.redirect_count == 0

    response.close.assert_called_once()


def test_multiple_chunks_and_progress(tmp_path):
    snapshots = []

    response = reply(
        chunks=[DATA[:5], DATA[5:]]
    )

    result = download(
        tmp_path,
        lambda target: response,
        on_progress=snapshots.append,
    )

    assert result.archive.chunks_written == 2

    assert [
        item.downloaded_bytes
        for item in snapshots
    ] == [5, len(DATA)]

    assert snapshots[-1].percent == 100
    assert snapshots[-1].transfer_complete


def test_download_with_redirect(tmp_path):
    first = reply(
        status=302,
        headers={
            "Location":
                "https://cdn.example.org/" + NAME
        },
    )

    second = reply()

    result = download(
        tmp_path,
        Mock(side_effect=[first, second]),
    )

    assert result.redirect_count == 1
    assert result.final_url == (
        "https://cdn.example.org/" + NAME
    )

    first.close.assert_called_once()
    second.close.assert_called_once()


def test_missing_content_length(tmp_path):
    result = download(
        tmp_path,
        lambda target: reply(headers={}),
    )

    assert result.archive.path.read_bytes() == DATA


@pytest.mark.parametrize("length", [
    "0", "-1", "abc", "1.5", " 26",
    "99999999999", "999999",
])
def test_invalid_content_length(tmp_path, length):
    response = reply(headers={
        "Content-Length": length,
    })

    with pytest.raises(DownloadTransportError):
        download(
            tmp_path,
            lambda target: response,
        )

    assert list(tmp_path.iterdir()) == []
    response.close.assert_called_once()


def test_wrong_checksum(tmp_path):
    response = reply()

    with pytest.raises(StreamIntegrityError):
        download(
            tmp_path,
            lambda target: response,
            expected_sha256="0" * 64,
        )

    assert list(tmp_path.iterdir()) == []
    response.close.assert_called_once()


def test_truncated_download(tmp_path):
    response = reply(chunks=[DATA[:-1]])

    with pytest.raises(StreamIntegrityError):
        download(
            tmp_path,
            lambda target: response,
        )

    assert list(tmp_path.iterdir()) == []


def test_oversized_download(tmp_path):
    response = reply(chunks=[DATA, b"x"])

    with pytest.raises(DownloadTransportError):
        download(
            tmp_path,
            lambda target: response,
        )

    assert list(tmp_path.iterdir()) == []


def test_cancel_before_connection(tmp_path):
    control = DownloadControl()
    control.cancel()

    transport = Mock()

    with pytest.raises(DownloadCancelled):
        download(
            tmp_path,
            transport,
            control=control,
        )

    transport.assert_not_called()
    assert list(tmp_path.iterdir()) == []


def test_cancel_during_download(tmp_path):
    control = DownloadControl()

    def chunks():
        yield DATA[:5]
        control.cancel()
        yield DATA[5:]

    response = reply(chunks=chunks())

    with pytest.raises(DownloadCancelled):
        download(
            tmp_path,
            lambda target: response,
            control=control,
        )

    assert list(tmp_path.iterdir()) == []
    response.close.assert_called_once()


def test_cancel_from_progress_callback(tmp_path):
    control = DownloadControl()

    def callback(snapshot):
        control.cancel()

    response = reply(
        chunks=[DATA[:5], DATA[5:]]
    )

    with pytest.raises(DownloadCancelled):
        download(
            tmp_path,
            lambda target: response,
            control=control,
            on_progress=callback,
        )

    assert list(tmp_path.iterdir()) == []


def test_deadline_during_download(tmp_path):
    now = [100.0]

    control = DownloadControl(
        10,
        clock=lambda: now[0],
    )

    def chunks():
        yield DATA[:5]
        now[0] += 11
        yield DATA[5:]

    response = reply(chunks=chunks())

    with pytest.raises(DownloadDeadlineExceeded):
        download(
            tmp_path,
            lambda target: response,
            control=control,
        )

    assert list(tmp_path.iterdir()) == []
    response.close.assert_called_once()


def test_private_dns_rejected(tmp_path):
    transport = Mock()

    with pytest.raises(DownloadSecurityError):
        download(
            tmp_path,
            transport,
            resolver=lambda *args: ["192.168.1.1"],
        )

    transport.assert_not_called()


def test_callback_failure_cleanup(tmp_path):
    def callback(snapshot):
        raise RuntimeError("Simulated callback failure")

    response = reply()

    with pytest.raises(RuntimeError):
        download(
            tmp_path,
            lambda target: response,
            on_progress=callback,
        )

    assert list(tmp_path.iterdir()) == []
    response.close.assert_called_once()


def test_invalid_checksum_before_connection(tmp_path):
    transport = Mock()

    with pytest.raises(DownloadTransportError):
        download(
            tmp_path,
            transport,
            expected_sha256="invalid",
        )

    transport.assert_not_called()


def test_invalid_size_before_connection(tmp_path):
    transport = Mock()

    with pytest.raises(DownloadTransportError):
        download(
            tmp_path,
            transport,
            expected_size=0,
        )

    transport.assert_not_called()


def test_cancel_after_connection(tmp_path):
    control = DownloadControl()
    response = reply()

    def transport(target):
        control.cancel()
        return response

    with pytest.raises(DownloadCancelled):
        download(
            tmp_path,
            transport,
            control=control,
        )

    response.close.assert_called_once()
    assert list(tmp_path.iterdir()) == []

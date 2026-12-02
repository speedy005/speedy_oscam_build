"""Offline tests for patch download orchestration."""

import hashlib
import pytest

from app.services.patch_manager.download_security import (
    DownloadSecurityError,
)

from app.services.patch_manager.download_transport import (
    DownloadResponse,
    PatchDownloadError,
    download_patch,
)


URL = "https://example.org/test.patch"


def resolver(hostname, port):
    return ["93.184.216.34"]


def run_download(response, **kwargs):
    return download_patch(
        URL,
        resolver=resolver,
        transport=lambda target: response,
        **kwargs,
    )


def test_download_result():
    response = DownloadResponse(
        200,
        {"Content-Length": "6"},
        [b"abc", b"def"],
    )

    result = run_download(response)

    assert result.data == b"abcdef"
    assert result.size_bytes == 6
    assert result.original_url == URL
    assert result.final_url == URL
    assert result.redirect_count == 0

    assert result.sha256 == hashlib.sha256(
        b"abcdef"
    ).hexdigest()


def test_download_without_content_length():
    result = run_download(
        DownloadResponse(200, {}, [b"abc"])
    )

    assert result.data == b"abc"


def test_empty_placeholder_download():
    result = run_download(
        DownloadResponse(
            200, {"Content-Length": "0"}, []
        )
    )

    assert result.data == b""
    assert result.size_bytes == 0


def test_download_at_size_limit():
    result = run_download(
        DownloadResponse(200, {}, [b"abc"]),
        max_bytes=3,
    )

    assert result.size_bytes == 3


@pytest.mark.parametrize("headers,chunks", [
    ({"Content-Length": "4"}, [b"abcd"]),
    ({}, [b"ab", b"cd"]),
    ({}, [b"abcd"]),
])
def test_download_exceeds_limit(headers, chunks):
    with pytest.raises(PatchDownloadError):
        run_download(
            DownloadResponse(200, headers, chunks),
            max_bytes=3,
        )


@pytest.mark.parametrize("length", [
    "-1", "abc", "1.5", "", "+3",
    "99999999999999999999",
])
def test_invalid_content_length(length):
    with pytest.raises(PatchDownloadError):
        run_download(
            DownloadResponse(
                200,
                {"Content-Length": length},
                [b"abc"],
            )
        )


@pytest.mark.parametrize("length", ["2", "4"])
def test_content_length_mismatch(length):
    with pytest.raises(PatchDownloadError):
        run_download(
            DownloadResponse(
                200,
                {"Content-Length": length},
                [b"abc"],
            )
        )


@pytest.mark.parametrize("status", [
    201, 204, 206, 400, 403, 404, 429, 500, 503,
])
def test_unexpected_http_status(status):
    with pytest.raises(PatchDownloadError):
        run_download(
            DownloadResponse(status, {}, [])
        )


@pytest.mark.parametrize("status", [
    301, 302, 303, 307, 308,
])
def test_redirect(status):
    calls = []

    def transport(target):
        calls.append(target)

        if len(calls) == 1:
            return DownloadResponse(
                status,
                {"Location": "/new.patch"},
                [],
            )

        return DownloadResponse(
            200, {}, [b"abc"]
        )

    result = download_patch(
        URL,
        resolver=resolver,
        transport=transport,
    )

    assert result.redirect_count == 1
    assert result.final_url == (
        "https://example.org/new.patch"
    )
    assert len(calls) == 2
    assert calls[1].addresses == (
        "93.184.216.34",
    )


@pytest.mark.parametrize("location", [
    "https://127.0.0.1/test.patch",
    "https://192.168.1.1/test.patch",
    "https://[::1]/test.patch",
    "https://localhost/test.patch",
    "https://server.internal/test.patch",
])
def test_unsafe_redirect(location):
    calls = []

    def transport(target):
        calls.append(target)

        return DownloadResponse(
            302, {"Location": location}, []
        )

    with pytest.raises(DownloadSecurityError):
        download_patch(
            URL,
            resolver=resolver,
            transport=transport,
        )

    assert len(calls) == 1


def test_https_downgrade():
    with pytest.raises(
        PatchDownloadError, match="downgrade"
    ):
        run_download(
            DownloadResponse(
                302,
                {
                    "Location":
                    "http://example.org/new.patch"
                },
                [],
            ),
            allow_http=True,
        )


def test_redirect_loop():
    with pytest.raises(
        PatchDownloadError, match="loop"
    ):
        run_download(
            DownloadResponse(
                302, {"Location": URL}, []
            )
        )


def test_missing_redirect_location():
    with pytest.raises(PatchDownloadError):
        run_download(
            DownloadResponse(302, {}, [])
        )


def test_redirect_limit():
    with pytest.raises(
        PatchDownloadError, match="redirects"
    ):
        run_download(
            DownloadResponse(
                302,
                {"Location": "/new.patch"},
                [],
            ),
            max_redirects=0,
        )


@pytest.mark.parametrize("encoding", [
    "gzip", "br", "deflate",
])
def test_unsupported_content_encoding(encoding):
    with pytest.raises(PatchDownloadError):
        run_download(
            DownloadResponse(
                200,
                {"Content-Encoding": encoding},
                [b"abc"],
            )
        )


def test_invalid_chunk():
    with pytest.raises(PatchDownloadError):
        run_download(
            DownloadResponse(200, {}, ["abc"])
        )


def test_transport_failure():
    def transport(target):
        raise OSError("Simulated transport failure")

    with pytest.raises(PatchDownloadError):
        download_patch(
            URL,
            resolver=resolver,
            transport=transport,
        )


def test_duplicate_response_header():
    with pytest.raises(PatchDownloadError):
        run_download(
            DownloadResponse(
                200,
                {
                    "Content-Length": "3",
                    "content-length": "4",
                },
                [b"abc"],
            )
        )


def test_response_closed_after_success():
    closed = []

    result = run_download(
        DownloadResponse(
            200,
            {},
            [b"abc"],
            close=lambda: closed.append(True),
        )
    )

    assert result.data == b"abc"
    assert closed == [True]


@pytest.mark.parametrize("status,headers,chunks", [
    (404, {}, []),
    (200, {"Content-Length": "4"}, [b"abc"]),
    (200, {"Content-Encoding": "gzip"}, [b"abc"]),
    (200, {}, ["invalid"]),
    (302, {}, []),
])
def test_response_closed_after_validation_error(
    status, headers, chunks
):
    closed = []

    with pytest.raises(PatchDownloadError):
        run_download(
            DownloadResponse(
                status,
                headers,
                chunks,
                close=lambda: closed.append(True),
            )
        )

    assert closed == [True]


def test_response_closed_after_stream_failure():
    closed = []

    def chunks():
        yield b"abc"
        raise OSError("Simulated stream failure")

    with pytest.raises(PatchDownloadError):
        run_download(
            DownloadResponse(
                200,
                {},
                chunks(),
                close=lambda: closed.append(True),
            )
        )

    assert closed == [True]


def test_redirect_response_closed_before_next_request():
    events = []

    def transport(target):
        events.append(("request", target.url))

        if target.url == URL:
            return DownloadResponse(
                302,
                {"Location": "/next.patch"},
                [],
                close=lambda: events.append(
                    ("close", target.url)
                ),
            )

        return DownloadResponse(
            200,
            {},
            [b"abc"],
            close=lambda: events.append(
                ("close", target.url)
            ),
        )

    result = download_patch(
        URL,
        resolver=resolver,
        transport=transport,
    )

    next_url = "https://example.org/next.patch"

    assert result.data == b"abc"

    assert events == [
        ("request", URL),
        ("close", URL),
        ("request", next_url),
        ("close", next_url),
    ]

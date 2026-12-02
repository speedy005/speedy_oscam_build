"""Offline integration tests for S3 patch downloads."""

import hashlib
import json
import socket

import pytest

from app.services.patch_manager.download_config import (
    PatchConfigError,
)

from app.services.patch_manager.download_transport import (
    DownloadResponse,
)

from app.services.patch_manager.download_service import (
    download_configured_patches,
)


PATCH = (
    b"--- a/file.txt\n"
    b"+++ b/file.txt\n"
    b"@@ -1 +1 @@\n"
    b"-old\n"
    b"+new\n"
)

CONFIG = (
    'PATCHNAME="first.patch"\n'
    'PATCHURL="https://example.org/first.patch"\n'
    'PATCHCOUNT=1\n'
    'PATCHNAME1="second.patch"\n'
    'PATCHURL1="https://example.org/second.patch"\n'
)

SINGLE = (
    'PATCHNAME="first.patch"\n'
    'PATCHURL="https://example.org/first.patch"\n'
)


@pytest.fixture(autouse=True)
def prevent_real_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real network access forbidden.")

    monkeypatch.setattr(
        socket, "socket", forbidden
    )

    monkeypatch.setattr(
        socket, "getaddrinfo", forbidden
    )

    monkeypatch.setattr(
        socket, "create_connection", forbidden
    )


def resolver(hostname, port):
    return ["93.184.216.34"]


def successful_transport(target):
    return DownloadResponse(
        200,
        {"Content-Length": str(len(PATCH))},
        [PATCH],
    )


def run_service(
    directory,
    config=CONFIG,
    transport=successful_transport,
    **kwargs,
):
    return download_configured_patches(
        config,
        directory,
        resolver=resolver,
        transport=transport,
        **kwargs,
    )


def test_single_download(tmp_path):
    report = run_service(
        tmp_path, config=SINGLE
    )

    assert report.total == 1
    assert report.succeeded == 1
    assert report.failed == 0
    assert report.successful is True

    entry = report.entries[0]

    assert entry.name == "first.patch"
    assert entry.index == 0
    assert entry.status == "success"
    assert entry.size_bytes == len(PATCH)
    assert entry.sha256 == (
        hashlib.sha256(PATCH).hexdigest()
    )

    assert (
        tmp_path / "first.patch"
    ).read_bytes() == PATCH


def test_multiple_downloads_in_nitro_order(tmp_path):
    calls = []

    def transport(target):
        calls.append(target.url)
        return successful_transport(target)

    report = run_service(
        tmp_path, transport=transport
    )

    assert report.total == 2
    assert report.succeeded == 2

    assert calls == [
        "https://example.org/first.patch",
        "https://example.org/second.patch",
    ]

    assert [
        entry.index for entry in report.entries
    ] == [0, 1]

    assert sorted(
        path.name for path in tmp_path.iterdir()
    ) == ["first.patch", "second.patch"]


def test_empty_configuration(tmp_path):
    def forbidden(target):
        pytest.fail("Transport must not start.")

    report = run_service(
        tmp_path,
        config="# Empty configuration",
        transport=forbidden,
    )

    assert report.total == 0
    assert report.successful is True
    assert list(tmp_path.iterdir()) == []


def test_invalid_configuration_before_download(tmp_path):
    def forbidden(target):
        pytest.fail("Transport must not start.")

    with pytest.raises(PatchConfigError):
        run_service(
            tmp_path,
            config=CONFIG + "UNKNOWN=value\n",
            transport=forbidden,
        )

    assert list(tmp_path.iterdir()) == []


def test_continue_after_failed_download(tmp_path):
    def transport(target):
        if target.url.endswith("first.patch"):
            return DownloadResponse(404, {}, [])

        return successful_transport(target)

    report = run_service(
        tmp_path, transport=transport
    )

    assert report.total == 2
    assert report.failed == 1
    assert report.succeeded == 1
    assert report.skipped == 0
    assert report.successful is False

    assert report.entries[0].status == "failed"
    assert report.entries[1].status == "success"

    assert not (tmp_path / "first.patch").exists()
    assert (tmp_path / "second.patch").exists()


def test_stop_after_failed_download(tmp_path):
    calls = []

    def transport(target):
        calls.append(target.url)
        return DownloadResponse(404, {}, [])

    report = run_service(
        tmp_path,
        transport=transport,
        stop_on_error=True,
    )

    assert report.failed == 1
    assert report.skipped == 1
    assert report.succeeded == 0

    assert len(calls) == 1
    assert report.entries[1].status == "skipped"
    assert list(tmp_path.iterdir()) == []


def test_invalid_patch_preserves_previous_file(tmp_path):
    target = tmp_path / "first.patch"
    target.write_bytes(b"previous patch")

    report = run_service(
        tmp_path,
        config=SINGLE,
        transport=lambda target: DownloadResponse(
            200, {}, [b"<html>error</html>"]
        ),
    )

    assert report.failed == 1
    assert target.read_bytes() == b"previous patch"
    assert len(list(tmp_path.iterdir())) == 1


def test_successful_replacement(tmp_path):
    target = tmp_path / "first.patch"
    target.write_bytes(b"previous patch")

    report = run_service(
        tmp_path, config=SINGLE
    )

    assert report.entries[0].replaced is True
    assert target.read_bytes() == PATCH


def test_placeholder(tmp_path):
    report = run_service(
        tmp_path,
        config=(
            'PATCHNAME="no.patch"\n'
            'PATCHURL="https://example.org/no.patch"\n'
        ),
        transport=lambda target: DownloadResponse(
            200, {"Content-Length": "0"}, []
        ),
    )

    assert report.succeeded == 1
    assert report.entries[0].placeholder is True
    assert (tmp_path / "no.patch").read_bytes() == b""


def test_unsafe_destination(tmp_path):
    def forbidden(target):
        pytest.fail("Transport must not start.")

    report = run_service(
        tmp_path,
        config=(
            'PATCHNAME="test.patch"\n'
            'PATCHURL="https://127.0.0.1/test.patch"\n'
        ),
        transport=forbidden,
    )

    assert report.failed == 1
    assert list(tmp_path.iterdir()) == []


def test_redirect_report(tmp_path):
    def transport(target):
        if target.url.endswith("first.patch"):
            return DownloadResponse(
                302,
                {"Location": "/new.patch"},
                [],
            )

        return successful_transport(target)

    report = run_service(
        tmp_path,
        config=SINGLE,
        transport=transport,
    )

    assert report.succeeded == 1
    assert report.entries[0].redirect_count == 1
    assert (tmp_path / "first.patch").exists()


def test_normalization_report(tmp_path):
    legacy = (
        b"--- a/file.txt\n"
        b"+++ b/file.txt\n"
        b"@@ -1,2 +1,2 @@\n"
        b"-old\n"
        b"+new\n"
        b"\n"
    )

    report = run_service(
        tmp_path,
        config=SINGLE,
        transport=lambda target: DownloadResponse(
            200, {}, [legacy]
        ),
    )

    assert report.succeeded == 1
    assert report.entries[0].normalization_count == 1

    assert (
        tmp_path / "first.patch"
    ).read_bytes() == legacy


def test_json_report(tmp_path):
    report = run_service(tmp_path)
    data = report.to_dict()

    assert json.loads(json.dumps(data)) == data
    assert data["total"] == 2
    assert data["succeeded"] == 2
    assert data["failed"] == 0
    assert data["skipped"] == 0
    assert data["successful"] is True


def test_missing_storage_directory(tmp_path):
    report = run_service(
        tmp_path / "missing",
        config=SINGLE,
    )

    assert report.failed == 1
    assert list(tmp_path.iterdir()) == []


def test_transport_failure_report(tmp_path):
    def transport(target):
        raise OSError("Simulated failure")

    report = run_service(
        tmp_path,
        config=SINGLE,
        transport=transport,
    )

    assert report.failed == 1
    assert report.entries[0].error
    assert list(tmp_path.iterdir()) == []

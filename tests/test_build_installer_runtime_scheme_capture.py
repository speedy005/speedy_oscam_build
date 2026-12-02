"""Bounded runtime capture regression tests."""

import hashlib
import json

import pytest

from installer.bootstrap_target import BootstrapTargets

from installer.runtime_scheme_capture import (
    RuntimeSchemeCapture,
    RuntimeSchemeCaptureError,
)

from installer.runtime_scheme_report import (
    MAX_REPORT_BYTES,
    RuntimeSchemeReportError,
)

from installer.runtime_scheme_verification import (
    RuntimeSchemeError,
)


@pytest.fixture
def targets(tmp_path):
    root = tmp_path / "program" / ".venv"
    site = root / "lib/python3.14/site-packages"

    return BootstrapTargets(
        environment_root=root,
        purelib=site,
        platlib=site,
        scripts=root / "bin",
        data=root,
        headers_root=root / "include",
        python_version=(3, 14, 4),
    )


@pytest.fixture
def payload(targets):
    report = {
        "version": 1,
        "interpreter": str(
            targets.environment_root / "bin/python"
        ),
        "python_version": [3, 14, 4],
        "scheme": "venv",
        "paths": {
            name: str(getattr(targets, name))
            for name in (
                "purelib",
                "platlib",
                "scripts",
                "data",
            )
        },
    }

    return (
        json.dumps(
            report,
            separators=(",", ":"),
        ) + "\n"
    ).encode("utf-8")


@pytest.mark.parametrize(
    "chunk_size",
    [1, 2, 3, 7, 16, 32, 64, 128, 1024, 16384],
)
def test_valid_chunked_report(
    targets, payload, chunk_size
):
    capture = RuntimeSchemeCapture()

    assert capture.state == "collecting"
    assert capture.size == 0

    for offset in range(
        0, len(payload), chunk_size
    ):
        capture.append(
            payload[offset:offset + chunk_size]
        )

        assert capture.size <= MAX_REPORT_BYTES

    evidence, digest = capture.finish(targets)

    assert digest == hashlib.sha256(
        payload
    ).hexdigest()

    assert evidence.destination_paths_match is True
    assert evidence.runtime_scheme_verified is False
    assert evidence.evidence_only is True
    assert evidence.installation_authorized is False
    assert evidence.execution_authorized is False
    assert evidence.network_authorized is False

    assert capture.state == "consumed"
    assert capture.size == 0

    with pytest.raises(RuntimeSchemeCaptureError):
        capture.append(payload)

    with pytest.raises(RuntimeSchemeCaptureError):
        capture.finish(targets)


@pytest.mark.parametrize(
    "chunk",
    [
        None,
        "",
        b"",
        bytearray(b"{}"),
        memoryview(b"{}"),
        1,
        True,
        {},
        b"\x00",
        b"a\x00b",
        b"\r",
        b"{}\r\n",
        b"{}\n{}\n",
        b"{}\nextra",
    ],
)
def test_invalid_chunk(chunk, targets):
    capture = RuntimeSchemeCapture()

    with pytest.raises(RuntimeSchemeCaptureError):
        capture.append(chunk)

    assert capture.state == "failed"
    assert capture.size == 0

    with pytest.raises(RuntimeSchemeCaptureError):
        capture.finish(targets)


@pytest.mark.parametrize(
    "extra",
    [b"extra", b"\n", b"{}\n", b" "],
)
def test_additional_output_rejected(
    payload, extra
):
    capture = RuntimeSchemeCapture()
    capture.append(payload)

    with pytest.raises(RuntimeSchemeCaptureError):
        capture.append(extra)

    assert capture.state == "failed"
    assert capture.size == 0


@pytest.mark.parametrize(
    "size",
    [
        MAX_REPORT_BYTES + 1,
        MAX_REPORT_BYTES * 2,
        MAX_REPORT_BYTES * 8,
    ],
)
def test_single_chunk_limit(size):
    capture = RuntimeSchemeCapture()

    with pytest.raises(
        RuntimeSchemeCaptureError,
        match="limit exceeded",
    ):
        capture.append(b"x" * size)

    assert capture.state == "failed"
    assert capture.size == 0


@pytest.mark.parametrize(
    "chunk_size",
    [1, 16, 1024, 4096, 8192],
)
def test_cumulative_limit(chunk_size):
    capture = RuntimeSchemeCapture()

    remaining = MAX_REPORT_BYTES

    while remaining:
        size = min(chunk_size, remaining)
        capture.append(b"x" * size)
        remaining -= size

    assert capture.size == MAX_REPORT_BYTES

    with pytest.raises(
        RuntimeSchemeCaptureError,
        match="limit exceeded",
    ):
        capture.append(b"x")

    assert capture.size == 0
    assert capture.state == "failed"


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"{}",
        b"{}\n",
        b"invalid\n",
        b"\xff\n",
        b'{"version":1,"version":1}\n',
    ],
)
def test_invalid_final_report(targets, data):
    capture = RuntimeSchemeCapture()

    if data:
        capture.append(data)

    with pytest.raises(RuntimeSchemeReportError):
        capture.finish(targets)

    assert capture.state == "failed"
    assert capture.size == 0

    with pytest.raises(RuntimeSchemeCaptureError):
        capture.finish(targets)


@pytest.mark.parametrize(
    "name",
    ["purelib", "platlib", "scripts", "data"],
)
def test_invalid_destination(
    targets, payload, name
):
    report = json.loads(payload)
    report["paths"][name] = "/usr"

    capture = RuntimeSchemeCapture()

    capture.append(
        (json.dumps(report) + "\n").encode()
    )

    with pytest.raises(RuntimeSchemeError):
        capture.finish(targets)

    assert capture.state == "failed"
    assert capture.size == 0


def test_abort(targets, payload):
    capture = RuntimeSchemeCapture()
    capture.append(payload)

    capture.abort()
    capture.abort()

    assert capture.state == "failed"
    assert capture.size == 0

    with pytest.raises(RuntimeSchemeCaptureError):
        capture.append(payload)

    with pytest.raises(RuntimeSchemeCaptureError):
        capture.finish(targets)


def test_abort_after_success(targets, payload):
    capture = RuntimeSchemeCapture()
    capture.append(payload)

    capture.finish(targets)
    capture.abort()

    assert capture.state == "consumed"
    assert capture.size == 0


def test_independent_captures(targets, payload):
    first = RuntimeSchemeCapture()
    second = RuntimeSchemeCapture()

    first.append(payload)
    second.append(payload)

    first.abort()

    evidence, digest = second.finish(targets)

    assert first.state == "failed"
    assert second.state == "consumed"
    assert evidence.evidence_only is True
    assert digest == hashlib.sha256(
        payload
    ).hexdigest()

"""Strict runtime scheme report regression tests."""

import json

import pytest

from installer.bootstrap_target import BootstrapTargets

from installer.runtime_scheme_report import (
    MAX_REPORT_BYTES,
    RuntimeSchemeReportError,
    decode_runtime_scheme_report,
)

from installer.runtime_scheme_verification import (
    RuntimeSchemeEvidence,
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
def report(targets):
    return {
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


def encode(report):
    return (
        json.dumps(
            report,
            separators=(",", ":"),
            allow_nan=False,
        ) + "\n"
    ).encode("utf-8")


@pytest.mark.parametrize(
    "scheme",
    ["venv", "posix_venv", "posix_prefix"],
)
def test_valid_report(targets, report, scheme):
    report["scheme"] = scheme

    evidence = decode_runtime_scheme_report(
        encode(report),
        targets,
    )

    assert type(evidence) is RuntimeSchemeEvidence
    assert evidence.destination_paths_match is True
    assert evidence.runtime_scheme_verified is False
    assert evidence.evidence_only is True
    assert evidence.installation_authorized is False
    assert evidence.execution_authorized is False
    assert evidence.network_authorized is False
    assert evidence.scheme == scheme
    assert evidence.environment_root == targets.environment_root


@pytest.mark.parametrize(
    "payload",
    [
        None,
        "",
        bytearray(b"{}\n"),
        b"",
        b"{}",
        b"{}\n{}\n",
        b"{}\n\n",
        b"{}\r\n",
        b"\x00{}\n",
        b"\xff\n",
        b"not-json\n",
        b"[]\n",
        b"null\n",
        b"true\n",
        b"1\n",
        b'{"version":NaN}\n',
        b'{"version":Infinity}\n',
        b'{"version":-Infinity}\n',
        b'{"version":1,"version":1}\n',
        b" " * MAX_REPORT_BYTES + b"\n",
        b"[" * 2000 + b"]" * 2000 + b"\n",
    ],
)
def test_invalid_payload(targets, payload):
    with pytest.raises(RuntimeSchemeReportError):
        decode_runtime_scheme_report(
            payload,
            targets,
        )


@pytest.mark.parametrize(
    "field",
    [
        "version",
        "interpreter",
        "python_version",
        "scheme",
        "paths",
    ],
)
def test_missing_field(targets, report, field):
    del report[field]

    with pytest.raises(RuntimeSchemeReportError):
        decode_runtime_scheme_report(
            encode(report),
            targets,
        )


@pytest.mark.parametrize(
    "field",
    [
        "installation_authorized",
        "execution_authorized",
        "network_authorized",
        "runtime_scheme_verified",
        "unexpected",
    ],
)
def test_extra_field(targets, report, field):
    report[field] = True

    with pytest.raises(RuntimeSchemeReportError):
        decode_runtime_scheme_report(
            encode(report),
            targets,
        )


@pytest.mark.parametrize(
    "version",
    [0, 2, -1, True, None, "1", 1.0],
)
def test_invalid_protocol_version(
    targets, report, version
):
    report["version"] = version

    with pytest.raises(RuntimeSchemeReportError):
        decode_runtime_scheme_report(
            encode(report),
            targets,
        )


@pytest.mark.parametrize(
    "version",
    [
        None,
        "3.14.4",
        [],
        [3, 14],
        [3, 14, 4, 0],
        [True, 14, 4],
        [3, 14, 4.0],
    ],
)
def test_invalid_python_version(
    targets, report, version
):
    report["python_version"] = version

    with pytest.raises(RuntimeSchemeReportError):
        decode_runtime_scheme_report(
            encode(report),
            targets,
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("interpreter", "/usr/bin/python3"),
        ("interpreter", "python"),
        ("interpreter", "/tmp/python\x00"),
        ("scheme", "posix_user"),
        ("scheme", "deb_system"),
        ("python_version", [3, 14, 5]),
        ("python_version", [3, 10, 0]),
        ("paths", []),
        ("paths", {}),
    ],
)
def test_invalid_runtime_evidence(
    targets, report, field, value
):
    report[field] = value

    with pytest.raises(RuntimeSchemeError):
        decode_runtime_scheme_report(
            encode(report),
            targets,
        )


@pytest.mark.parametrize(
    "name",
    ["purelib", "platlib", "scripts", "data"],
)
@pytest.mark.parametrize(
    "destination",
    [
        "/usr/lib/python3",
        "/tmp/foreign",
        "/",
        "relative",
        "/tmp/../escape",
        "/tmp/path\x00",
    ],
)
def test_manipulated_destination(
    targets, report, name, destination
):
    report["paths"][name] = destination

    with pytest.raises(RuntimeSchemeError):
        decode_runtime_scheme_report(
            encode(report),
            targets,
        )


def test_duplicate_nested_field(targets, report):
    payload = encode(report).replace(
        b'"purelib":',
        b'"purelib":"/tmp/foreign","purelib":',
        1,
    )

    with pytest.raises(
        RuntimeSchemeReportError,
        match="Duplicate",
    ):
        decode_runtime_scheme_report(
            payload,
            targets,
        )


def test_original_report_unchanged(targets, report):
    payload = encode(report)

    first = decode_runtime_scheme_report(
        payload, targets
    )

    second = decode_runtime_scheme_report(
        payload, targets
    )

    assert first == second
    assert encode(report) == payload

"""Strict diagnostic runtime scheme report decoding.

A decoded report does not authenticate its origin
or authorize installation or process execution.
"""

import json

from installer.runtime_scheme_verification import (
    verify_reported_runtime_scheme,
)


MAX_REPORT_BYTES = 16384

REPORT_FIELDS = frozenset({
    "version",
    "interpreter",
    "python_version",
    "scheme",
    "paths",
})


class RuntimeSchemeReportError(ValueError):
    """Malformed runtime scheme report."""


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise RuntimeSchemeReportError(
                "Duplicate runtime report field."
            )

        result[key] = value

    return result


def _reject_constant(value):
    raise RuntimeSchemeReportError(
        "Invalid runtime report constant."
    )


def decode_runtime_scheme_report(payload, targets):
    """Decode one bounded report and verify its destinations."""

    if (
        type(payload) is not bytes
        or not 0 < len(payload) <= MAX_REPORT_BYTES
        or not payload.endswith(b"\n")
        or payload.count(b"\n") != 1
        or b"\x00" in payload
        or b"\r" in payload
    ):
        raise RuntimeSchemeReportError(
            "Invalid runtime report framing."
        )

    try:
        report = json.loads(
            payload.decode("utf-8", errors="strict"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )

    except RuntimeSchemeReportError:
        raise

    except (
        UnicodeError,
        ValueError,
        RecursionError,
    ) as exc:
        raise RuntimeSchemeReportError(
            "Invalid runtime report encoding."
        ) from exc

    if (
        type(report) is not dict
        or set(report) != REPORT_FIELDS
    ):
        raise RuntimeSchemeReportError(
            "Invalid runtime report fields."
        )

    if (
        type(report["version"]) is not int
        or report["version"] != 1
    ):
        raise RuntimeSchemeReportError(
            "Unsupported runtime report version."
        )

    version = report["python_version"]

    if (
        type(version) is not list
        or len(version) != 3
        or any(
            type(part) is not int
            for part in version
        )
    ):
        raise RuntimeSchemeReportError(
            "Invalid runtime report Python version."
        )

    return verify_reported_runtime_scheme(
        targets,
        interpreter=report["interpreter"],
        python_version=tuple(version),
        scheme=report["scheme"],
        paths=report["paths"],
    )


def decode_extended_runtime_scheme_report(payload, targets):
    """Decode bounded runtime and isolation observations.

    Observations do not grant installation authority.
    """
    import hashlib
    import re

    if (
        type(payload) is not bytes
        or not 0 < len(payload) <= 262144
        or not payload.endswith(b"\n")
        or payload.count(b"\n") != 1
        or b"\x00" in payload
        or b"\r" in payload
    ):
        raise RuntimeSchemeReportError(
            "Invalid extended report framing."
        )

    try:
        report = json.loads(
            payload.decode("utf-8", errors="strict"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise RuntimeSchemeReportError(
            "Invalid extended report encoding."
        ) from exc

    if (
        type(report) is not dict
        or set(report) != REPORT_FIELDS | {"isolation"}
        or type(report["version"]) is not int
        or report["version"] != 2
    ):
        raise RuntimeSchemeReportError(
            "Invalid extended report fields."
        )

    isolation = report.pop("isolation")

    expected_fields = {
        "namespaces",
        "mounts",
        "network_interfaces",
        "evidence_only",
        "filesystem_isolation_verified",
        "network_isolation_verified",
        "installation_authorized",
    }

    if (
        type(isolation) is not dict
        or set(isolation) != expected_fields
        or isolation["evidence_only"] is not True
        or any(
            isolation[name] is not False
            for name in (
                "filesystem_isolation_verified",
                "network_isolation_verified",
                "installation_authorized",
            )
        )
    ):
        raise RuntimeSchemeReportError(
            "Invalid isolation observation state."
        )

    namespaces = isolation["namespaces"]

    if (
        type(namespaces) is not dict
        or set(namespaces) != {
            "user", "net", "pid", "mnt", "ipc", "uts"
        }
    ):
        raise RuntimeSchemeReportError(
            "Invalid namespace observations."
        )

    for name, value in namespaces.items():
        if (
            type(value) is not str
            or re.fullmatch(
                re.escape(name) + r":\[[0-9]{1,20}\]",
                value,
            ) is None
        ):
            raise RuntimeSchemeReportError(
                "Invalid namespace identity."
            )

    mounts = isolation["mounts"]

    def valid_text(value, limit):
        return (
            type(value) is str
            and 0 < len(value) <= limit
            and all(
                32 <= ord(char) < 127
                for char in value
            )
        )

    def valid_options(values):
        return (
            type(values) is list
            and 0 < len(values) <= 256
            and all(
                valid_text(value, 4096)
                for value in values
            )
        )

    if (
        type(mounts) is not list
        or not 0 < len(mounts) <= 1024
    ):
        raise RuntimeSchemeReportError(
            "Invalid mount observation count."
        )

    for mount in mounts:
        if (
            type(mount) is not list
            or len(mount) != 4
            or not valid_text(mount[0], 4096)
            or not mount[0].startswith("/")
            or not valid_options(mount[1])
            or not valid_text(mount[2], 128)
            or not valid_options(mount[3])
        ):
            raise RuntimeSchemeReportError(
                "Invalid mount observation."
            )

    interfaces = isolation["network_interfaces"]

    if (
        type(interfaces) is not list
        or not 0 < len(interfaces) <= 256
        or not all(
            valid_text(name, 15)
            for name in interfaces
        )
        or len(set(interfaces)) != len(interfaces)
    ):
        raise RuntimeSchemeReportError(
            "Invalid network observations."
        )

    report["version"] = 1

    runtime_payload = (
        json.dumps(
            report,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ) + "\n"
    ).encode("ascii")

    evidence = decode_runtime_scheme_report(
        runtime_payload,
        targets,
    )

    isolation_payload = json.dumps(
        isolation,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")

    return (
        evidence,
        hashlib.sha256(runtime_payload).hexdigest(),
        isolation_payload,
        hashlib.sha256(isolation_payload).hexdigest(),
    )

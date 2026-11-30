"""Strict validation of dedicated supervisor reports."""

import json
from dataclasses import dataclass


MAX_REPORT_BYTES = 4 * 1024 * 1024
MAX_CHILDREN = 100000


class SupervisorReportError(RuntimeError):
    """Supervisor completion evidence is invalid."""


@dataclass(frozen=True)
class ValidatedSupervisorReport:
    supervisor_pid: int
    returncode: int
    reaped_children: tuple
    no_children_remaining: bool


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise SupervisorReportError(
                "Duplicate report field."
            )

        result[key] = value

    return result


def _reject_constant(value):
    raise SupervisorReportError(
        "Invalid JSON constant."
    )


def _valid_exitcode(value):
    return (
        type(value) is int
        and -64 <= value <= 255
    )


def validate_supervisor_report(
    payload,
    *,
    expected_pid,
    supervisor_returncode,
):
    """Validate report structure and observed supervisor exit.

    The caller must independently establish ownership
    of the supervisor process and report descriptor.

    Structural validation does not authenticate the
    report against hostile same-user processes.
    """
    if (
        type(expected_pid) is not int
        or expected_pid <= 0
    ):
        raise SupervisorReportError(
            "Invalid expected supervisor identity."
        )

    if (
        type(supervisor_returncode) is not int
        or supervisor_returncode != 0
    ):
        raise SupervisorReportError(
            "Supervisor did not exit successfully."
        )

    if (
        type(payload) is not bytes
        or not payload
        or len(payload) > MAX_REPORT_BYTES
    ):
        raise SupervisorReportError(
            "Invalid report payload size or type."
        )

    if (
        not payload.endswith(b"\n")
        or payload.count(b"\n") != 1
    ):
        raise SupervisorReportError(
            "Invalid report framing."
        )

    try:
        report = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )

    except (
        UnicodeError,
        ValueError,
        RecursionError,
    ) as exc:
        raise SupervisorReportError(
            "Invalid report encoding."
        ) from exc

    required = {
        "version",
        "status",
        "supervisor_pid",
        "returncode",
        "reaped_children",
        "no_children_remaining",
    }

    if (
        type(report) is not dict
        or set(report) != required
    ):
        raise SupervisorReportError(
            "Invalid report fields."
        )

    if (
        type(report["version"]) is not int
        or report["version"] != 1
    ):
        raise SupervisorReportError(
            "Unsupported report version."
        )

    if report["status"] != "completed":
        raise SupervisorReportError(
            "Supervisor completion not confirmed."
        )

    if (
        type(report["supervisor_pid"]) is not int
        or report["supervisor_pid"] != expected_pid
    ):
        raise SupervisorReportError(
            "Supervisor identity mismatch."
        )

    if report["no_children_remaining"] is not True:
        raise SupervisorReportError(
            "Remaining child processes unresolved."
        )

    if not _valid_exitcode(report["returncode"]):
        raise SupervisorReportError(
            "Invalid build exit code."
        )

    children = report["reaped_children"]

    if (
        type(children) is not list
        or len(children) > MAX_CHILDREN
    ):
        raise SupervisorReportError(
            "Invalid child evidence."
        )

    validated = []

    for child in children:
        if type(child) is not list or len(child) != 2:
            raise SupervisorReportError(
                "Invalid child record."
            )

        pid, code = child

        if (
            type(pid) is not int
            or pid <= 0
            or pid == expected_pid
            or not _valid_exitcode(code)
        ):
            raise SupervisorReportError(
                "Invalid child identity or exit code."
            )

        validated.append((pid, code))

    return ValidatedSupervisorReport(
        supervisor_pid=expected_pid,
        returncode=report["returncode"],
        reaped_children=tuple(validated),
        no_children_remaining=True,
    )

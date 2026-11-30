"""Strict reporting for controlled supervisor execution."""

import json
from dataclasses import dataclass

from app.core.process_supervisor_report import (
    validate_supervisor_report,
    SupervisorReportError,
    MAX_REPORT_BYTES,
)


STOP_REASONS = frozenset({
    "cancelled",
    "shutdown",
    "parent_lost",
    "timeout",
})

REPORT_FIELDS = frozenset({
    "version",
    "status",
    "supervisor_pid",
    "returncode",
    "reaped_children",
    "no_children_remaining",
    "stop_reason",
})


@dataclass(frozen=True)
class ControlledSupervisorReport:
    supervisor_pid: int
    returncode: int
    reaped_children: tuple
    no_children_remaining: bool
    stop_reason: str | None

    @property
    def publication_allowed(self):
        """Conservative process-level publication eligibility."""
        return (
            self.returncode == 0
            and self.stop_reason is None
            and self.no_children_remaining is True
            and not self.reaped_children
        )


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


def _decode_report(payload):
    if (
        type(payload) is not bytes
        or not payload
        or len(payload) > MAX_REPORT_BYTES
        or not payload.endswith(b"\n")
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
    except SupervisorReportError:
        raise
    except (ValueError, RecursionError) as exc:
        raise SupervisorReportError(
            "Invalid supervisor report."
        ) from exc

    if (
        type(report) is not dict
        or set(report) != REPORT_FIELDS
    ):
        raise SupervisorReportError(
            "Invalid report fields."
        )

    return report


def validate_controlled_supervisor_report(
    payload,
    *,
    expected_pid,
    supervisor_returncode,
):
    report = _decode_report(payload)

    if (
        type(report["version"]) is not int
        or report["version"] != 2
    ):
        raise SupervisorReportError(
            "Unsupported report version."
        )

    reason = report["stop_reason"]

    if reason is not None and (
        type(reason) is not str
        or reason not in STOP_REASONS
    ):
        raise SupervisorReportError(
            "Invalid supervisor stop reason."
        )

    # Reuse the existing strict V1 validation for
    # identity, process status and completion evidence.
    legacy = dict(report)

    del legacy["stop_reason"]

    legacy["version"] = 1

    encoded = (
        json.dumps(
            legacy,
            separators=(",", ":"),
            allow_nan=False,
        ) + "\n"
    ).encode("utf-8")

    validated = validate_supervisor_report(
        encoded,
        expected_pid=expected_pid,
        supervisor_returncode=supervisor_returncode,
    )

    return ControlledSupervisorReport(
        supervisor_pid=validated.supervisor_pid,
        returncode=validated.returncode,
        reaped_children=validated.reaped_children,
        no_children_remaining=(
            validated.no_children_remaining
        ),
        stop_reason=reason,
    )

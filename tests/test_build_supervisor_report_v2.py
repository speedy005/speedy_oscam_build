"""Security tests for controlled supervisor reports."""

import json

import pytest

from app.core.process_supervisor_report_v2 import (
    validate_controlled_supervisor_report,
    SupervisorReportError,
)


PID = 12345


def report(**changes):
    result = {
        "version": 2,
        "status": "completed",
        "supervisor_pid": PID,
        "returncode": 0,
        "reaped_children": [],
        "no_children_remaining": True,
        "stop_reason": None,
    }

    result.update(changes)

    return result


def encode(value):
    return (
        json.dumps(
            value,
            separators=(",", ":"),
        ) + "\n"
    ).encode("utf-8")


def validate(value=None, *, exitcode=0):
    if value is None:
        value = report()

    return validate_controlled_supervisor_report(
        encode(value),
        expected_pid=PID,
        supervisor_returncode=exitcode,
    )


def test_successful_report():
    result = validate()

    assert result.supervisor_pid == PID
    assert result.returncode == 0
    assert result.stop_reason is None
    assert result.reaped_children == ()
    assert result.no_children_remaining is True
    assert result.publication_allowed is True


@pytest.mark.parametrize("code", [
    1, 7, 23, 125, 255, -9, -15,
])
def test_failed_build_blocks_publication(code):
    result = validate(report(returncode=code))

    assert result.returncode == code
    assert result.publication_allowed is False


@pytest.mark.parametrize("reason", [
    "cancelled",
    "shutdown",
    "parent_lost",
    "timeout",
])
def test_stop_blocks_publication_even_with_zero_exit(reason):
    result = validate(report(stop_reason=reason))

    assert result.stop_reason == reason
    assert result.publication_allowed is False


@pytest.mark.parametrize("code", [0, 7, -9, -15])
def test_adopted_children_block_publication(code):
    result = validate(
        report(reaped_children=[[23456, code]])
    )

    assert result.reaped_children == ((23456, code),)
    assert result.publication_allowed is False


@pytest.mark.parametrize("reason", [
    "",
    "unknown",
    "completed",
    "success",
    True,
    False,
    0,
    [],
    {},
])
def test_invalid_stop_reason(reason):
    with pytest.raises(SupervisorReportError):
        validate(report(stop_reason=reason))


@pytest.mark.parametrize("version", [
    1, 3, 0, True, False, 2.0, "2",
])
def test_invalid_protocol_version(version):
    with pytest.raises(SupervisorReportError):
        validate(report(version=version))


@pytest.mark.parametrize("code", [1, -9, -15])
def test_supervisor_failure_blocks_report(code):
    with pytest.raises(SupervisorReportError):
        validate(exitcode=code)


def test_wrong_supervisor_identity():
    with pytest.raises(SupervisorReportError):
        validate(report(supervisor_pid=99999))


def test_unconfirmed_completion():
    with pytest.raises(SupervisorReportError):
        validate(report(no_children_remaining=False))


def test_unresolved_status():
    with pytest.raises(SupervisorReportError):
        validate(report(status="unresolved"))


def test_missing_stop_reason():
    value = report()

    del value["stop_reason"]

    with pytest.raises(SupervisorReportError):
        validate(value)


def test_forged_publication_permission():
    with pytest.raises(SupervisorReportError):
        validate(
            report(
                stop_reason="cancelled",
                publication_allowed=True,
            )
        )


def test_unknown_field():
    with pytest.raises(SupervisorReportError):
        validate(report(extra="unexpected"))


def test_duplicate_stop_reason():
    payload = encode(report())

    payload = (
        payload[:-2]
        + b',"stop_reason":"cancelled"}\n'
    )

    with pytest.raises(SupervisorReportError):
        validate_controlled_supervisor_report(
            payload,
            expected_pid=PID,
            supervisor_returncode=0,
        )


@pytest.mark.parametrize("payload", [
    b"",
    b"{}",
    b"{}\n{}\n",
    b"\xff\n",
    b"null\n",
    b"[]\n",
    b'{"version":NaN}\n',
])
def test_invalid_report_payload(payload):
    with pytest.raises(SupervisorReportError):
        validate_controlled_supervisor_report(
            payload,
            expected_pid=PID,
            supervisor_returncode=0,
        )


def test_immutable_report():
    result = validate()

    with pytest.raises(AttributeError):
        result.stop_reason = "cancelled"


def test_multiple_descendants_preserved():
    result = validate(
        report(
            reaped_children=[
                [23456, -9],
                [34567, -15],
                [45678, 0],
            ]
        )
    )

    assert result.reaped_children == (
        (23456, -9),
        (34567, -15),
        (45678, 0),
    )

    assert result.publication_allowed is False

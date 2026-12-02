"""Fail-closed supervisor report validation tests."""

import json

import pytest

from app.core import process_supervisor_report as module


PID = 1234


def valid_report(**changes):
    report = {
        "version": 1,
        "status": "completed",
        "supervisor_pid": PID,
        "returncode": 0,
        "reaped_children": [[1235, 0]],
        "no_children_remaining": True,
    }

    report.update(changes)

    return report


def encode(report):
    return (json.dumps(report) + "\n").encode()


def validate(payload, **options):
    arguments = {
        "expected_pid": PID,
        "supervisor_returncode": 0,
    }

    arguments.update(options)

    return module.validate_supervisor_report(
        payload,
        **arguments,
    )


@pytest.mark.parametrize("code", [
    0, 1, 7, 125, 255, -9, -15,
])
def test_valid_completion(code):
    result = validate(
        encode(valid_report(returncode=code))
    )

    assert result.supervisor_pid == PID
    assert result.returncode == code
    assert result.reaped_children == ((1235, 0),)
    assert result.no_children_remaining is True


@pytest.mark.parametrize("code", [
    None, True, False, 1, -9,
])
def test_failed_supervisor_exit(code):
    with pytest.raises(module.SupervisorReportError):
        validate(
            encode(valid_report()),
            supervisor_returncode=code,
        )


@pytest.mark.parametrize("payload", [
    b"",
    b"{}",
    b"{}\n{}\n",
    b"invalid\n",
    b"\xff\n",
    b'{"version":1,"version":1}\n',
    b'{"version":NaN}\n',
    "{}\n",
    None,
])
def test_invalid_payload(payload):
    with pytest.raises(module.SupervisorReportError):
        validate(payload)


@pytest.mark.parametrize("changes", [
    {"version": True},
    {"version": 2},
    {"status": "unresolved"},
    {"supervisor_pid": 999},
    {"supervisor_pid": True},
    {"returncode": True},
    {"returncode": 256},
    {"returncode": -65},
    {"no_children_remaining": False},
    {"no_children_remaining": 1},
    {"reaped_children": None},
    {"reaped_children": [[0, 0]]},
    {"reaped_children": [[True, 0]]},
    {"reaped_children": [[PID, 0]]},
    {"reaped_children": [[1235, True]]},
    {"reaped_children": [[1235, 256]]},
    {"reaped_children": [[1235]]},
    {"unexpected": "field"},
])
def test_invalid_report_fields(changes):
    with pytest.raises(module.SupervisorReportError):
        validate(encode(valid_report(**changes)))


def test_missing_field():
    report = valid_report()
    del report["returncode"]

    with pytest.raises(module.SupervisorReportError):
        validate(encode(report))


def test_oversized_report(monkeypatch):
    monkeypatch.setattr(
        module, "MAX_REPORT_BYTES", 10
    )

    with pytest.raises(module.SupervisorReportError):
        validate(encode(valid_report()))


def test_child_limit(monkeypatch):
    monkeypatch.setattr(module, "MAX_CHILDREN", 1)

    report = valid_report(
        reaped_children=[[1235, 0], [1236, 0]]
    )

    with pytest.raises(module.SupervisorReportError):
        validate(encode(report))


@pytest.mark.parametrize("pid", [
    None, True, 0, -1, "1234",
])
def test_invalid_expected_identity(pid):
    with pytest.raises(module.SupervisorReportError):
        validate(
            encode(valid_report()),
            expected_pid=pid,
        )


def test_empty_child_evidence():
    result = validate(
        encode(valid_report(reaped_children=[]))
    )

    assert result.reaped_children == ()
    assert result.no_children_remaining is True


def test_pid_reuse_in_child_history():
    result = validate(encode(valid_report(
        reaped_children=[[1235, 0], [1235, 7]]
    )))

    assert result.reaped_children == (
        (1235, 0),
        (1235, 7),
    )

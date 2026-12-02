"""Offline Linux process identity tests."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import os
import pytest

from app.core import process_identity as identity


BOOT = "12345678-1234-1234-1234-123456789abc"
NAMESPACE = "pid:[4026531836]"


def make_stat(
    pid=123,
    name="build process",
    state="S",
    parent=1,
    group=123,
    session=123,
    ticks=500,
):
    fields = [
        state,
        str(parent),
        str(group),
        str(session),
    ] + ["0"] * 15 + [str(ticks)]

    return (
        f"{pid} ({name}) "
        + " ".join(fields)
    )


def parse(content=None):
    return identity.parse_process_stat(
        make_stat() if content is None else content,
        pid=123,
        boot_id=BOOT,
        pid_namespace=NAMESPACE,
    )


def test_parse_process_identity():
    result = parse()

    assert result.pid == 123
    assert result.parent_pid == 1
    assert result.process_group == 123
    assert result.session_id == 123
    assert result.start_ticks == 500
    assert result.boot_id == BOOT
    assert result.pid_namespace == NAMESPACE
    assert result.session_leader is True


@pytest.mark.parametrize(
    "name",
    [
        "normal",
        "name with spaces",
        "name(with parentheses)",
        "name) with ) characters",
        "name\nwith newline",
    ],
)
def test_process_names(name):
    assert parse(
        make_stat(name=name)
    ).start_ticks == 500


@pytest.mark.parametrize(
    "pid",
    [0, -1, True, False, "123", 1.5, None, 2147483648],
)
def test_invalid_pid(pid):
    with pytest.raises(identity.ProcessIdentityError):
        identity.validate_pid(pid)


@pytest.mark.parametrize(
    "content",
    [
        "",
        "123 (broken",
        "123 (short) S 1 2",
        make_stat(pid=124),
        make_stat(state="?"),
        make_stat(ticks=-1),
        make_stat(group=-1),
        make_stat(session=-1),
        make_stat(parent=-1),
        make_stat(ticks="invalid"),
    ],
)
def test_invalid_process_stat(content):
    with pytest.raises(identity.ProcessIdentityError):
        parse(content)


@pytest.mark.parametrize(
    "state, expected",
    [
        ("S", False),
        ("R", False),
        ("D", False),
        ("T", False),
        ("Z", True),
        ("X", True),
    ],
)
def test_terminated_state(state, expected):
    assert parse(
        make_stat(state=state)
    ).terminated is expected


def test_transient_state_does_not_change_identity():
    first = parse()
    second = replace(first, state="R", parent_pid=42)

    assert identity.same_process(first, second)


@pytest.mark.parametrize(
    "changes",
    [
        {"pid": 124},
        {"start_ticks": 501},
        {"boot_id": "different"},
        {"pid_namespace": "pid:[12345]"},
    ],
)
def test_replaced_process_identity(changes):
    first = parse()
    second = replace(first, **changes)

    assert not identity.same_process(first, second)


def test_session_membership():
    leader = parse()

    child = replace(
        leader,
        pid=124,
        parent_pid=123,
        start_ticks=501,
    )

    assert identity.same_session(leader, child)


def test_child_with_separate_process_group():
    leader = parse()

    child = replace(
        leader,
        pid=124,
        process_group=124,
        start_ticks=501,
    )

    assert identity.same_session(leader, child)


@pytest.mark.parametrize(
    "changes",
    [
        {"session_id": 999},
        {"start_ticks": 499},
        {"boot_id": "different"},
        {"pid_namespace": "pid:[12345]"},
    ],
)
def test_unrelated_session(changes):
    leader = parse()
    candidate = replace(leader, **changes)

    assert not identity.same_session(leader, candidate)


def test_nonleader_cannot_identify_session():
    leader = replace(parse(), process_group=99)

    with pytest.raises(identity.ProcessIdentityError):
        identity.same_session(leader, parse())


def test_invalid_boot_id():
    with pytest.raises(identity.ProcessIdentityError):
        identity.normalize_boot_id("invalid")


def test_invalid_namespace():
    with pytest.raises(identity.ProcessIdentityError):
        identity.parse_process_stat(
            make_stat(),
            pid=123,
            boot_id=BOOT,
            pid_namespace="invalid",
        )


@pytest.fixture
def fake_proc(tmp_path):
    root = tmp_path / "proc"

    boot = root / "sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text(BOOT + "\n")

    directory = root / "123"
    (directory / "ns").mkdir(parents=True)
    (directory / "ns/pid").symlink_to(NAMESPACE)
    (directory / "stat").write_text(make_stat())

    return root


def test_read_process_identity(fake_proc):
    result = identity.read_process_identity(
        123, fake_proc
    )

    assert result == parse()


def test_missing_process(fake_proc):
    with pytest.raises(FileNotFoundError):
        identity.read_process_identity(
            999, fake_proc
        )


def test_process_replacement_during_read(
    fake_proc, monkeypatch
):
    first = parse()
    second = replace(first, start_ticks=501)

    parser = Mock(side_effect=[first, second])

    monkeypatch.setattr(
        identity, "parse_process_stat", parser
    )

    with pytest.raises(
        identity.ProcessIdentityError,
        match="changed during inspection",
    ):
        identity.read_process_identity(
            123, fake_proc
        )


def test_read_only_inspection(fake_proc):
    path = fake_proc / "123/stat"
    before = path.read_bytes()

    identity.read_process_identity(123, fake_proc)

    assert path.read_bytes() == before


def test_current_python_process_identity():
    result = identity.read_process_identity(
        os.getpid()
    )

    assert result.pid == os.getpid()
    assert result.process_group == os.getpgrp()
    assert result.session_id == os.getsid(0)
    assert not result.terminated

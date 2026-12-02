"""Offline tests for process session diagnostics."""

from dataclasses import replace
from types import SimpleNamespace

import os
import pytest

from app.core import process_session_diagnostics as diagnostics
from app.core.process_identity import ProcessIdentity
from app.core.process_reservation import ProcessReservation
from app.core.process_registration import ProcessRegistration


BOOT = "12345678-1234-1234-1234-123456789abc"
NAMESPACE = "pid:[4026531836]"
BUILD_ID = "a" * 32
TOKEN = "b" * 64


@pytest.fixture
def environment(tmp_path, monkeypatch):
    owner_pid = os.getpid()

    leader_pid = 123456
    if leader_pid == owner_pid:
        leader_pid += 10

    owner = ProcessIdentity(
        pid=owner_pid,
        parent_pid=1,
        process_group=owner_pid,
        session_id=owner_pid,
        start_ticks=100,
        state="S",
        boot_id=BOOT,
        pid_namespace=NAMESPACE,
    )

    leader = replace(
        owner,
        pid=leader_pid,
        parent_pid=owner_pid,
        process_group=leader_pid,
        session_id=leader_pid,
        start_ticks=200,
    )

    reservation = ProcessReservation(
        schema=1,
        build_id=BUILD_ID,
        token=TOKEN,
        boot_id=BOOT,
        pid_namespace=NAMESPACE,
        owner_pid=owner_pid,
        owner_start_ticks=100,
        status="reserved",
    )

    registration = ProcessRegistration(
        schema=1,
        build_id=BUILD_ID,
        token=TOKEN,
        pid=leader_pid,
        process_group=leader_pid,
        session_id=leader_pid,
        start_ticks=200,
        boot_id=BOOT,
        pid_namespace=NAMESPACE,
        status="registered",
    )

    root = tmp_path / "proc"
    root.mkdir()

    processes = {
        owner_pid: owner,
    }

    env = SimpleNamespace(
        root=root,
        owner=owner,
        leader=leader,
        reservation=reservation,
        registration=registration,
        processes=processes,
    )

    def inspect(pid, proc_root):
        value = processes.get(pid)

        if value is None:
            raise FileNotFoundError(pid)

        if isinstance(value, Exception):
            raise value

        return value

    monkeypatch.setattr(
        diagnostics,
        "read_process_identity",
        inspect,
    )

    (root / str(owner_pid)).mkdir()

    return env


def add_process(env, process):
    env.processes[process.pid] = process

    (env.root / str(process.pid)).mkdir(
        exist_ok=True
    )


def inspect(env):
    result = diagnostics.inspect_process_session(
        env.reservation,
        env.registration,
        env.root,
    )

    assert result.recovery_allowed is False

    return result


def child_process(env):
    pid = env.leader.pid + 1

    if pid == env.owner.pid:
        pid += 1

    return replace(
        env.leader,
        pid=pid,
        parent_pid=env.leader.pid,
        start_ticks=201,
    )


def test_active_leader(environment):
    env = environment
    add_process(env, env.leader)

    result = inspect(env)

    assert result.status == "leader_active"
    assert result.active_pids == (
        env.leader.pid,
    )


def test_leader_without_directory_entry(environment):
    env = environment

    env.processes[env.leader.pid] = env.leader

    assert inspect(env).status == "leader_active"


def test_surviving_child(environment):
    env = environment
    child = child_process(env)

    add_process(env, child)

    result = inspect(env)

    assert result.status == "session_active"
    assert result.active_pids == (child.pid,)


def test_child_in_separate_group(environment):
    env = environment
    child = child_process(env)

    child = replace(
        child, process_group=child.pid
    )

    add_process(env, child)

    assert inspect(env).status == "session_active"


def test_reparented_child(environment):
    env = environment

    child = replace(
        child_process(env),
        parent_pid=1,
    )

    add_process(env, child)

    assert inspect(env).status == "session_active"


def test_no_visible_members(environment):
    result = inspect(environment)

    assert result.status == "no_visible_members"
    assert result.active_pids == ()


@pytest.mark.parametrize("state", ["Z", "X", "x"])
def test_terminated_leader(environment, state):
    env = environment

    add_process(
        env,
        replace(env.leader, state=state),
    )

    result = inspect(env)

    assert result.status == "no_visible_members"
    assert result.terminated_pids == (
        env.leader.pid,
    )


def test_zombie_leader_with_live_child(environment):
    env = environment
    child = child_process(env)

    add_process(
        env,
        replace(env.leader, state="Z"),
    )

    add_process(env, child)

    result = inspect(env)

    assert result.status == "session_active"
    assert result.active_pids == (child.pid,)


def test_reused_pid(environment):
    env = environment

    add_process(
        env,
        replace(env.leader, start_ticks=999),
    )

    result = inspect(env)

    assert result.status == "identity_conflict"


def test_different_boot(environment):
    env = environment

    env.processes[env.owner.pid] = replace(
        env.owner,
        boot_id="different",
    )

    assert inspect(env).status == "different_boot"


def test_different_namespace(environment):
    env = environment

    env.processes[env.owner.pid] = replace(
        env.owner,
        pid_namespace="pid:[99999]",
    )

    assert inspect(env).status == "different_namespace"


@pytest.mark.parametrize(
    "error",
    [
        PermissionError("Access denied"),
        OSError("Read failed"),
        ValueError("Invalid process information"),
    ],
)
def test_unreadable_process(environment, error):
    env = environment

    pid = child_process(env).pid

    env.processes[pid] = error
    (env.root / str(pid)).mkdir()

    result = inspect(env)

    assert result.status == "inspection_incomplete"
    assert result.unreadable_pids == (pid,)


def test_disappearing_process(environment):
    env = environment
    pid = child_process(env).pid

    (env.root / str(pid)).mkdir()

    assert inspect(env).status == "no_visible_members"


def test_unavailable_proc_root(environment):
    env = environment
    env.root = env.root / "missing"

    assert inspect(env).status == "inspection_incomplete"


def test_unavailable_observer(environment):
    env = environment

    env.processes[env.owner.pid] = PermissionError()

    assert inspect(env).status == "inspection_incomplete"


def test_unrelated_session(environment):
    env = environment

    child = replace(
        child_process(env),
        session_id=999,
    )

    add_process(env, child)

    assert inspect(env).status == "no_visible_members"


def test_older_unrelated_process(environment):
    env = environment

    child = replace(
        child_process(env),
        start_ticks=50,
    )

    add_process(env, child)

    assert inspect(env).status == "no_visible_members"


def test_escaped_child_does_not_authorize_recovery(
    environment,
):
    env = environment
    child = child_process(env)

    child = replace(
        child,
        session_id=child.pid,
        process_group=child.pid,
    )

    add_process(env, child)

    result = inspect(env)

    assert result.status == "no_visible_members"
    assert result.recovery_allowed is False


def test_ignore_nonnumeric_entries(environment):
    env = environment

    for name in ("self", "thread-self", "sys", "abc"):
        (env.root / name).mkdir()

    assert inspect(env).status == "no_visible_members"


def test_observer_changes_during_scan(
    environment, monkeypatch
):
    env = environment
    original = diagnostics.read_process_identity
    calls = 0

    def read(pid, root):
        nonlocal calls

        result = original(pid, root)

        if pid == env.owner.pid:
            calls += 1

            if calls >= 3:
                return replace(
                    result, start_ticks=999
                )

        return result

    monkeypatch.setattr(
        diagnostics,
        "read_process_identity",
        read,
    )

    assert inspect(env).status == "inspection_incomplete"


def test_active_and_unreadable_processes(environment):
    env = environment
    child = child_process(env)

    add_process(env, env.leader)

    env.processes[child.pid] = PermissionError()
    (env.root / str(child.pid)).mkdir()

    result = inspect(env)

    assert result.status == "leader_active"
    assert result.unreadable_pids == (child.pid,)


def test_no_process_signals(environment, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Diagnostics must not send signals.")

    monkeypatch.setattr(os, "kill", forbidden)
    monkeypatch.setattr(os, "killpg", forbidden)

    add_process(environment, environment.leader)

    assert inspect(environment).status == "leader_active"

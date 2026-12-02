"""Offline tests for persistent process registration."""

from dataclasses import replace, asdict
from types import SimpleNamespace

import json
import os
import stat
import pytest

from app.core import process_registration as registration
from app.core import process_reservation as reservation
from app.core.process_identity import read_process_identity
from app.core.instance_lock import runtime_instance_lock


BUILD_ID = "a" * 32


@pytest.fixture
def environment(tmp_path, monkeypatch):
    with runtime_instance_lock(
        tmp_path / "runtime"
    ) as root:
        reserved = reservation.reserve_process_start(
            root, BUILD_ID
        )

        owner = read_process_identity(os.getpid())

        pid = 123456

        if pid == owner.pid:
            pid += 1

        child = replace(
            owner,
            pid=pid,
            parent_pid=owner.pid,
            process_group=pid,
            session_id=pid,
            start_ticks=owner.start_ticks + 1,
            state="S",
        )

        env = SimpleNamespace(
            root=root,
            reserved=reserved,
            owner=owner,
            child=child,
            pid=pid,
        )

        def inspect(current_pid):
            if current_pid == os.getpid():
                return env.owner

            if current_pid == env.pid:
                return env.child

            raise FileNotFoundError(current_pid)

        monkeypatch.setattr(
            registration,
            "read_process_identity",
            inspect,
        )

        yield env


def register(env):
    return registration.register_started_process(
        env.root,
        env.reserved,
        env.pid,
    )


def load(env):
    return registration.load_registration(
        env.root, BUILD_ID
    )


def path_for(env):
    return env.root / registration.registration_name(
        BUILD_ID
    )


def reservation_path(env):
    return env.root / reservation.reservation_name(
        BUILD_ID
    )


def test_reserved_without_registration(environment):
    assert load(environment) is None


def test_register_process(environment):
    env = environment
    record = register(env)

    assert record.status == "registered"
    assert record.schema == 1
    assert record.build_id == BUILD_ID
    assert record.token == env.reserved.token
    assert record.pid == env.pid
    assert record.process_group == env.pid
    assert record.session_id == env.pid
    assert record.start_ticks == env.child.start_ticks
    assert record.boot_id == env.owner.boot_id
    assert record.pid_namespace == env.owner.pid_namespace
    assert load(env) == record


def test_reservation_remains_unchanged(environment):
    env = environment
    path = reservation_path(env)

    before = path.stat()
    content = path.read_bytes()

    register(env)

    after = path.stat()

    assert path.read_bytes() == content
    assert before.st_ino == after.st_ino
    assert before.st_mtime_ns == after.st_mtime_ns


def test_private_permissions(environment):
    register(environment)

    assert stat.S_IMODE(
        path_for(environment).stat().st_mode
    ) == 0o600


def test_duplicate_registration(environment):
    original = register(environment)

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        register(environment)

    assert load(environment) == original


def test_missing_reservation(environment):
    env = environment
    reservation_path(env).unlink()

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        register(env)

    assert not path_for(env).exists()


def test_registration_without_reservation(environment):
    env = environment
    register(env)

    reservation_path(env).unlink()

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        load(env)


def test_changed_reservation_token(environment):
    env = environment

    env.reserved = replace(
        env.reserved, token="b" * 64
    )

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        register(env)

    assert not path_for(env).exists()


@pytest.mark.parametrize(
    "changes",
    [
        {"pid": 999},
        {"parent_pid": 999},
        {"process_group": 999},
        {"session_id": 999},
        {"start_ticks": 0},
        {"boot_id": "different"},
        {"pid_namespace": "pid:[12345]"},
        {"state": "Z"},
        {"state": "X"},
    ],
)
def test_invalid_child_identity(
    environment, changes
):
    env = environment

    env.child = replace(
        env.child, **changes
    )

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        register(env)

    assert not path_for(env).exists()


@pytest.mark.parametrize(
    "changes",
    [
        {"pid": 999},
        {"start_ticks": 0},
        {"boot_id": "different"},
        {"pid_namespace": "pid:[12345]"},
        {"state": "Z"},
    ],
)
def test_invalid_owner_identity(
    environment, changes
):
    env = environment

    env.owner = replace(
        env.owner, **changes
    )

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        register(env)

    assert not path_for(env).exists()


def test_process_disappeared(
    environment, monkeypatch
):
    env = environment

    def inspect(pid):
        if pid == os.getpid():
            return env.owner

        raise FileNotFoundError(pid)

    monkeypatch.setattr(
        registration,
        "read_process_identity",
        inspect,
    )

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        register(env)

    assert reservation_path(env).exists()
    assert not path_for(env).exists()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"broken",
        b"{}",
        b"[]",
        b"x" * 5000,
        b'{"schema":1,"schema":1}',
    ],
)
def test_corrupt_registration(
    environment, content
):
    env = environment
    path = path_for(env)

    path.write_bytes(content)
    path.chmod(0o600)

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        load(env)

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        register(env)

    assert path.read_bytes() == content


def test_symlink_registration(
    environment, tmp_path
):
    env = environment
    target = tmp_path / "external"

    target.write_text("untouched")
    path_for(env).symlink_to(target)

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        register(env)

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        load(env)

    assert target.read_text() == "untouched"


def test_hardlink_registration(
    environment, tmp_path
):
    env = environment
    target = tmp_path / "external"

    target.write_text("untouched")
    target.chmod(0o600)

    os.link(target, path_for(env))

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        load(env)


def test_fifo_registration(environment):
    os.mkfifo(
        path_for(environment), 0o600
    )

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        load(environment)


def test_unsafe_permissions(environment):
    register(environment)

    path_for(environment).chmod(0o666)

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        load(environment)


@pytest.mark.parametrize(
    "changes",
    [
        {"schema": True},
        {"schema": 2},
        {"status": "completed"},
        {"token": "b" * 64},
        {"build_id": "b" * 32},
        {"pid": True},
        {"process_group": True},
        {"session_id": True},
        {"start_ticks": -1},
        {"boot_id": "different"},
        {"pid_namespace": "pid:[12345]"},
    ],
)
def test_invalid_stored_registration(
    environment, changes
):
    env = environment

    record = register(env)
    invalid = replace(record, **changes)

    path_for(env).write_text(
        json.dumps(asdict(invalid))
    )

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        load(env)


def test_file_sync_failure(
    environment, monkeypatch
):
    env = environment

    def fail(descriptor):
        raise OSError("Simulated fsync failure")

    monkeypatch.setattr(
        registration.os, "fsync", fail
    )

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        register(env)

    assert reservation_path(env).exists()
    assert path_for(env).exists()

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        register(env)


def test_directory_sync_failure(
    environment, monkeypatch
):
    env = environment
    original = os.fsync

    def sync(descriptor):
        if stat.S_ISDIR(
            os.fstat(descriptor).st_mode
        ):
            raise OSError(
                "Simulated directory sync failure"
            )

        original(descriptor)

    monkeypatch.setattr(
        registration.os, "fsync", sync
    )

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        register(env)

    assert reservation_path(env).exists()
    assert path_for(env).exists()


def test_partial_registration_write(
    environment, monkeypatch
):
    env = environment
    original = os.write
    calls = 0

    def write(descriptor, content):
        nonlocal calls
        calls += 1

        if calls == 1:
            return original(
                descriptor, content[:5]
            )

        raise OSError("Simulated write failure")

    monkeypatch.setattr(
        registration.os, "write", write
    )

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        register(env)

    assert reservation_path(env).exists()
    assert path_for(env).exists()

    with pytest.raises(
        registration.ProcessRegistrationError
    ):
        load(env)


def test_sync_order(
    environment, monkeypatch
):
    original = os.fsync
    calls = []

    def sync(descriptor):
        mode = os.fstat(descriptor).st_mode

        calls.append(
            "directory"
            if stat.S_ISDIR(mode)
            else "file"
        )

        original(descriptor)

    monkeypatch.setattr(
        registration.os, "fsync", sync
    )

    register(environment)

    assert calls == ["file", "directory"]


def test_inspection_is_read_only(environment):
    env = environment
    register(env)

    path = path_for(env)
    before = path.stat()
    content = path.read_bytes()

    load(env)

    after = path.stat()

    assert path.read_bytes() == content
    assert before.st_ino == after.st_ino
    assert before.st_mtime_ns == after.st_mtime_ns

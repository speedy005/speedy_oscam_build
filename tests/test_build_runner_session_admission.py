"""Offline tests for serialized process session admission."""

from unittest.mock import Mock

import pytest

from app.services.build_engine import runner as module
from app.core.instance_lock import runtime_instance_lock
from app.core.process_session_guard import ProcessSessionError
from app.core.process_reservation import (
    load_reservation,
    reserve_process_start,
)


BUILD_ID = "a" * 32
OTHER_ID = "b" * 32


@pytest.fixture
def environment(tmp_path):
    with runtime_instance_lock(tmp_path) as root:
        runner = module.BuildRunner(
            Mock(), process_root=root
        )
        runner._starting.add(BUILD_ID)
        yield runner, root


def test_session_reservation(environment):
    runner, root = environment

    record = runner._reserve_session_process(BUILD_ID)

    assert record.build_id == BUILD_ID
    assert load_reservation(root, BUILD_ID) == record


def test_legacy_runner_refused():
    runner = module.BuildRunner(Mock())
    runner._starting.add(BUILD_ID)

    with pytest.raises(ProcessSessionError):
        runner._reserve_session_process(BUILD_ID)


@pytest.mark.parametrize("attribute,value", [
    ("_shutting_down", True),
    ("_signal_failures", {OTHER_ID: "failure"}),
    ("_unresolved_children", {OTHER_ID: object()}),
    ("_processes", {OTHER_ID: object()}),
    ("_handles", {OTHER_ID: object()}),
    ("_starting", set()),
    ("_starting", {OTHER_ID}),
    ("_starting", {BUILD_ID, OTHER_ID}),
])
def test_unsafe_runner_state_refused(
    environment, attribute, value
):
    runner, root = environment
    setattr(runner, attribute, value)

    with pytest.raises(ProcessSessionError):
        runner._reserve_session_process(BUILD_ID)

    assert load_reservation(root, BUILD_ID) is None


def test_existing_other_build_blocks_reservation(
    environment
):
    runner, root = environment

    original = reserve_process_start(root, OTHER_ID)

    with pytest.raises(ProcessSessionError):
        runner._reserve_session_process(BUILD_ID)

    assert load_reservation(root, BUILD_ID) is None
    assert load_reservation(root, OTHER_ID) == original


def test_duplicate_session_reservation_refused(
    environment
):
    runner, root = environment

    original = runner._reserve_session_process(BUILD_ID)

    with pytest.raises(ProcessSessionError):
        runner._reserve_session_process(BUILD_ID)

    assert load_reservation(root, BUILD_ID) == original


def test_inspection_failure_prevents_reservation(
    environment, monkeypatch
):
    runner, root = environment

    monkeypatch.setattr(
        module,
        "require_session_process_clear",
        Mock(side_effect=ProcessSessionError(
            "Simulated inspection failure"
        )),
    )

    reserve = Mock()

    monkeypatch.setattr(
        module, "reserve_process_start", reserve
    )

    with pytest.raises(ProcessSessionError):
        runner._reserve_session_process(BUILD_ID)

    reserve.assert_not_called()


def test_inspection_and_reservation_share_lock(
    environment, monkeypatch
):
    import threading

    runner, root = environment
    calls = []

    original_check = module.require_session_process_clear
    original_reserve = module.reserve_process_start

    def assert_locked():
        result = []

        def probe():
            acquired = runner._lock.acquire(blocking=False)
            result.append(acquired)
            if acquired:
                runner._lock.release()

        worker = threading.Thread(target=probe)
        worker.start()
        worker.join(timeout=2)

        assert not worker.is_alive()
        assert result == [False]

    def check(root):
        assert_locked()
        calls.append("inspect")
        return original_check(root)

    def reserve(root, build_id):
        assert_locked()
        calls.append("reserve")
        return original_reserve(root, build_id)

    monkeypatch.setattr(
        module, "require_session_process_clear", check
    )

    monkeypatch.setattr(
        module, "reserve_process_start", reserve
    )

    runner._reserve_session_process(BUILD_ID)

    assert calls == ["inspect", "reserve"]

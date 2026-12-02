from threading import RLock, Thread, Event
from types import SimpleNamespace

import pytest

from app.services.source_manager import (
    nitro_checkout_runtime as module,
)


@pytest.fixture
def environment(monkeypatch, tmp_path):
    tasks = SimpleNamespace(accepting=True, closed=0)

    tasks.snapshot = lambda: SimpleNamespace(
        accepting=tasks.accepting
    )

    def close_admission():
        tasks.accepting = False
        tasks.closed += 1

    tasks.close_admission = close_admission

    runner = SimpleNamespace(
        _supervised=True,
        _process_root=tmp_path,
        _shutting_down=False,
        _lock=RLock(),
    )

    runtime = SimpleNamespace(
        runner=runner,
        tasks=tasks,
    )

    evidence = []
    factories = []

    monkeypatch.setattr(
        module,
        "require_process_evidence_clear",
        lambda root: evidence.append(root),
    )

    def factory(**kwargs):
        factories.append(kwargs)

        def command_runner(*args, **kwargs):
            pytest.fail("Unexpected real Git command")

        return command_runner

    monkeypatch.setattr(
        module,
        "create_persistent_checkout_runner",
        factory,
    )

    return runtime, evidence, factories


def assert_released(lock):
    acquired = []

    def probe():
        result = lock.acquire(blocking=False)
        acquired.append(result)
        if result:
            lock.release()

    thread = Thread(target=probe)
    thread.start()
    thread.join(timeout=3)

    assert not thread.is_alive()
    assert acquired == [True]


def test_runner_forwarded(environment):
    runtime, evidence, factories = environment

    def prepare(build_id, *, command_runner):
        assert build_id == "test-build"
        assert callable(command_runner)
        return {"prepared": True}

    result = module.prepare_with_runtime(
        runtime,
        "test-build",
        prepare_operation=prepare,
    )

    assert result == {"prepared": True}
    assert len(evidence) == 2
    assert len(factories) == 1
    assert factories[0]["admission_lock"] is runtime.runner._lock

    assert not factories[0]["abort_requested"]()

    runtime.tasks.accepting = False

    assert factories[0]["abort_requested"]()
    assert_released(runtime.runner._lock)


@pytest.mark.parametrize(
    "state",
    ["tasks_closed", "runner_shutdown"],
)
def test_shutdown_rejected(environment, state):
    runtime, evidence, factories = environment

    if state == "tasks_closed":
        runtime.tasks.accepting = False
    else:
        runtime.runner._shutting_down = True

    with pytest.raises(module.CheckoutRuntimeUnavailable):
        module.prepare_with_runtime(
            runtime,
            "test-build",
            prepare_operation=lambda *a, **k: pytest.fail(
                "Unexpected preparation"
            ),
        )

    assert not factories
    assert_released(runtime.runner._lock)


def test_busy_process_admission(environment):
    runtime, evidence, factories = environment

    ready = Event()
    release = Event()

    def holder():
        with runtime.runner._lock:
            ready.set()
            release.wait(timeout=5)

    thread = Thread(target=holder)
    thread.start()

    try:
        assert ready.wait(timeout=3)

        with pytest.raises(
            module.SourceCheckoutError,
            match="busy",
        ):
            module.prepare_with_runtime(
                runtime,
                "test-build",
                prepare_operation=lambda *a, **k: pytest.fail(
                    "Unexpected preparation"
                ),
            )

        assert not factories

    finally:
        release.set()
        thread.join(timeout=3)

    assert not thread.is_alive()
    assert_released(runtime.runner._lock)


def test_exception_releases_lock(environment):
    runtime, evidence, factories = environment

    def prepare(*args, **kwargs):
        raise ValueError("Synthetic failure")

    with pytest.raises(ValueError, match="Synthetic failure"):
        module.prepare_with_runtime(
            runtime,
            "test-build",
            prepare_operation=prepare,
        )

    assert runtime.tasks.accepting
    assert_released(runtime.runner._lock)


def test_recovery_closes_admission(environment, monkeypatch):
    runtime, evidence, factories = environment

    class SyntheticRecoveryError(RuntimeError):
        pass

    monkeypatch.setattr(
        module,
        "RuntimeRecoveryRequired",
        SyntheticRecoveryError,
    )

    def prepare(*args, **kwargs):
        raise SyntheticRecoveryError("Synthetic recovery")

    with pytest.raises(
        module.CheckoutRuntimeUnavailable,
        match="recovery",
    ):
        module.prepare_with_runtime(
            runtime,
            "test-build",
            prepare_operation=prepare,
        )

    assert runtime.tasks.closed == 1
    assert not runtime.tasks.accepting
    assert_released(runtime.runner._lock)


def test_unsupervised_runtime_rejected(environment):
    runtime, evidence, factories = environment

    runtime.runner._supervised = False

    with pytest.raises(module.CheckoutRuntimeUnavailable):
        module.prepare_with_runtime(
            runtime,
            "test-build",
            prepare_operation=lambda *a, **k: pytest.fail(
                "Unexpected preparation"
            ),
        )

    assert not factories

from threading import Event, Thread

import pytest

from app.core import config
from app.core.build_runtime import managed_build_runtime
from app.core.build_task_registry import BuildTaskError

from app.services.source_manager import (
    nitro_checkout_runtime as service,
)

from app.services.source_manager.checkout import (
    SourceCheckoutError,
)


@pytest.fixture
def runtime():
    with managed_build_runtime(config) as runtime:
        yield runtime

    snapshot = runtime.tasks.snapshot()

    assert not snapshot.accepting
    assert not snapshot.active
    assert not snapshot.reserved


def assert_idle(runtime):
    snapshot = runtime.tasks.snapshot()

    assert not snapshot.active
    assert not snapshot.reserved
    assert not runtime.runner._lock._is_owned()


def test_checkout_registered_as_active_task(runtime):
    identities = []

    def checkout(source_id, *, url_precheck, command_runner):
        assert callable(command_runner)
        snapshot = runtime.tasks.snapshot()

        assert snapshot.accepting
        assert not snapshot.reserved
        assert len(snapshot.active) == 1

        task_id = snapshot.active[0]

        assert task_id.startswith("repository-checkout-")
        assert runtime.runner._lock._is_owned()

        identities.append(task_id)

        return source_id

    for number in range(20):
        source_id = str(number)

        assert service.checkout_with_runtime(
            runtime,
            source_id,
            checkout_operation=checkout,
        ) == source_id

        assert_idle(runtime)

    assert len(set(identities)) == 20


@pytest.mark.parametrize(
    "error",
    [
        SourceCheckoutError("Checkout rejected"),
        OSError("Checkout failed"),
        RuntimeError("Unexpected operation failure"),
        ValueError("Invalid checkout"),
    ],
)
def test_task_released_after_operation_failure(
    runtime,
    error,
):
    def checkout(source_id, *, url_precheck, command_runner):
        assert callable(command_runner)
        assert len(runtime.tasks.snapshot().active) == 1
        raise error

    with pytest.raises(type(error)) as caught:
        service.checkout_with_runtime(
            runtime,
            "test",
            checkout_operation=checkout,
        )

    assert caught.value is error

    assert_idle(runtime)


def test_failed_reservation_leaves_no_task(
    runtime,
    monkeypatch,
):
    def reserve(task_id):
        raise BuildTaskError("Reservation rejected")

    def checkout(*args, **kwargs):
        pytest.fail("Checkout must not execute")

    monkeypatch.setattr(
        runtime.tasks,
        "reserve",
        reserve,
    )

    with pytest.raises(
        service.CheckoutRuntimeUnavailable,
        match="admission unavailable",
    ):
        service.checkout_with_runtime(
            runtime,
            "test",
            checkout_operation=checkout,
        )

    assert_idle(runtime)


def test_shutdown_between_reserve_and_activate(
    runtime,
    monkeypatch,
):
    activate = runtime.tasks.activate

    def close_before_activation(task_id, token):
        runtime.tasks.close_admission()
        return activate(task_id, token)

    def checkout(*args, **kwargs):
        pytest.fail("Checkout must not execute")

    monkeypatch.setattr(
        runtime.tasks,
        "activate",
        close_before_activation,
    )

    with pytest.raises(
        service.CheckoutRuntimeUnavailable,
        match="admission unavailable",
    ):
        service.checkout_with_runtime(
            runtime,
            "test",
            checkout_operation=checkout,
        )

    assert_idle(runtime)
    assert not runtime.tasks.snapshot().accepting


def test_precheck_observes_active_task(
    runtime,
    monkeypatch,
):
    expected = object()

    def precheck(*args, **kwargs):
        assert len(runtime.tasks.snapshot().active) == 1
        assert not runtime.tasks.snapshot().reserved
        assert runtime.runner._lock._is_owned()

        return expected

    def checkout(source_id, *, url_precheck, command_runner):
        assert callable(command_runner)
        return url_precheck(
            object(),
            preferences=None,
        )

    monkeypatch.setattr(
        service,
        "precheck_registered_repository",
        precheck,
    )

    assert service.checkout_with_runtime(
        runtime,
        "test",
        checkout_operation=checkout,
    ) is expected

    assert_idle(runtime)


def test_active_checkout_blocks_idle_confirmation(runtime):
    entered = Event()
    release = Event()
    finished = Event()

    errors = []
    results = []

    def checkout(source_id, *, url_precheck, command_runner):
        assert callable(command_runner)
        entered.set()

        assert release.wait(5)

        return source_id

    def execute():
        try:
            results.append(
                service.checkout_with_runtime(
                    runtime,
                    "test",
                    checkout_operation=checkout,
                )
            )
        except BaseException as exc:
            errors.append(exc)
        finally:
            finished.set()

    thread = Thread(target=execute)
    thread.start()

    try:
        assert entered.wait(2)

        snapshot = runtime.tasks.snapshot()

        assert len(snapshot.active) == 1
        assert not snapshot.reserved

        runtime.tasks.close_admission()

        assert runtime.tasks.wait_until_idle(
            timeout_seconds=0.05
        ) == 1

        assert not finished.is_set()

        with pytest.raises(
            service.CheckoutRuntimeUnavailable,
        ):
            service.checkout_with_runtime(
                runtime,
                "second",
                checkout_operation=checkout,
            )

    finally:
        release.set()
        thread.join(5)

    assert not thread.is_alive()
    assert not errors
    assert results == ["test"]

    assert runtime.tasks.wait_until_idle(
        timeout_seconds=1
    ) == 0

    assert_idle(runtime)


def test_concurrent_checkout_does_not_create_task(runtime):
    entered = Event()
    release = Event()
    errors = []

    def checkout(source_id, *, url_precheck, command_runner):
        assert callable(command_runner)
        entered.set()
        assert release.wait(5)
        return source_id

    def execute():
        try:
            service.checkout_with_runtime(
                runtime,
                "first",
                checkout_operation=checkout,
            )
        except BaseException as exc:
            errors.append(exc)

    thread = Thread(target=execute)
    thread.start()

    try:
        assert entered.wait(2)

        before = runtime.tasks.snapshot()

        assert len(before.active) == 1

        with pytest.raises(
            SourceCheckoutError,
            match="temporarily busy",
        ):
            service.checkout_with_runtime(
                runtime,
                "second",
                checkout_operation=checkout,
            )

        assert runtime.tasks.snapshot() == before

    finally:
        release.set()
        thread.join(5)

    assert not thread.is_alive()
    assert not errors

    assert_idle(runtime)

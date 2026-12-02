from threading import Event, Thread

import pytest

from app.core import config
from app.core.build_runtime import managed_build_runtime

from app.core.runtime_recovery import (
    require_process_evidence_clear,
)

from app.services.source_manager import (
    nitro_checkout_runtime as service,
)

from app.services.source_manager.checkout import (
    SourceCheckoutError,
)

from app.services.speedy_update_supervision import (
    UpdateCleanupUnresolved,
)


@pytest.fixture
def runtime():
    with managed_build_runtime(config) as runtime:
        yield runtime

    snapshot = runtime.tasks.snapshot()

    assert not snapshot.accepting
    assert not snapshot.active
    assert not snapshot.reserved


def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected checkout operation")


def test_missing_runtime():
    with pytest.raises(
        service.CheckoutRuntimeUnavailable,
        match="Managed runtime",
    ):
        service.checkout_with_runtime(
            None,
            "test",
            checkout_operation=forbidden,
        )


def test_closed_admission(runtime):
    runtime.tasks.close_admission()

    with pytest.raises(
        service.CheckoutRuntimeUnavailable,
        match="shutting down",
    ):
        service.checkout_with_runtime(
            runtime,
            "test",
            checkout_operation=forbidden,
        )


def test_busy_process_admission(runtime):
    ready = Event()
    release = Event()

    def holder():
        with runtime.runner._lock:
            ready.set()
            assert release.wait(5)

    thread = Thread(target=holder)
    thread.start()

    try:
        assert ready.wait(2)

        with pytest.raises(
            SourceCheckoutError,
            match="temporarily busy",
        ):
            service.checkout_with_runtime(
                runtime,
                "test",
                checkout_operation=forbidden,
            )

    finally:
        release.set()
        thread.join(5)

    assert not thread.is_alive()


def test_runtime_callback_contract(runtime, monkeypatch):
    source = object()
    preferences = object()
    expected = object()
    events = []

    def precheck(item, **kwargs):
        assert item is source
        assert kwargs["preferences"] is preferences

        assert kwargs["process_root"] == (
            runtime.runner._process_root
        )

        assert kwargs["admission_lock"] is (
            runtime.runner._lock
        )

        assert kwargs["workdir"] == config.PROJECT_ROOT
        assert kwargs["abort_requested"]() is False

        assert runtime.runner._lock._is_owned()

        events.append("precheck")

        return expected

    def checkout(source_id, *, url_precheck, command_runner):
        assert callable(command_runner)
        assert source_id == "test"
        assert runtime.runner._lock._is_owned()

        events.append("checkout-enter")

        assert url_precheck(
            source,
            preferences=preferences,
        ) is expected

        events.append("checkout-complete")

        return expected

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

    assert events == [
        "checkout-enter",
        "precheck",
        "checkout-complete",
    ]

    assert not runtime.runner._lock._is_owned()

    require_process_evidence_clear(
        runtime.runner._process_root
    )


@pytest.mark.parametrize(
    "message",
    [
        "unreachable",
        "authentication failed",
        "redirect unverified",
        "invalid URL",
        "timed out",
    ],
)
def test_failed_precheck_blocks_checkout(
    runtime,
    monkeypatch,
    message,
):
    events = []

    def precheck(*args, **kwargs):
        events.append("precheck")
        raise SourceCheckoutError(message)

    def checkout(source_id, *, url_precheck, command_runner):
        assert callable(command_runner)
        url_precheck(
            object(),
            preferences=object(),
        )

        events.append("actual-checkout")

    monkeypatch.setattr(
        service,
        "precheck_registered_repository",
        precheck,
    )

    with pytest.raises(
        SourceCheckoutError,
        match=message,
    ):
        service.checkout_with_runtime(
            runtime,
            "test",
            checkout_operation=checkout,
        )

    assert events == ["precheck"]
    assert not runtime.runner._lock._is_owned()


def test_shutdown_during_precheck(
    runtime,
    monkeypatch,
):
    events = []

    def precheck(*args, **kwargs):
        assert kwargs["abort_requested"]() is False

        runtime.tasks.close_admission()

        assert kwargs["abort_requested"]() is True

        events.append("cancelled")

    def checkout(source_id, *, url_precheck, command_runner):
        assert callable(command_runner)
        url_precheck(
            object(),
            preferences=object(),
        )

        events.append("actual-checkout")

    monkeypatch.setattr(
        service,
        "precheck_registered_repository",
        precheck,
    )

    with pytest.raises(
        service.CheckoutRuntimeUnavailable,
        match="cancelled",
    ):
        service.checkout_with_runtime(
            runtime,
            "test",
            checkout_operation=checkout,
        )

    assert events == ["cancelled"]
    assert not runtime.runner._lock._is_owned()


def test_unresolved_cleanup_closes_admission(
    runtime,
    monkeypatch,
):
    def precheck(*args, **kwargs):
        raise UpdateCleanupUnresolved(
            "Simulated unresolved cleanup"
        )

    def checkout(source_id, *, url_precheck, command_runner):
        assert callable(command_runner)
        return url_precheck(
            object(),
            preferences=object(),
        )

    monkeypatch.setattr(
        service,
        "precheck_registered_repository",
        precheck,
    )

    with pytest.raises(
        service.CheckoutRuntimeUnavailable,
        match="recovery required",
    ):
        service.checkout_with_runtime(
            runtime,
            "test",
            checkout_operation=checkout,
        )

    assert not runtime.tasks.snapshot().accepting
    assert not runtime.runner._lock._is_owned()


def test_operation_exception_releases_lock(runtime):
    def checkout(source_id, *, url_precheck, command_runner):
        assert callable(command_runner)
        raise OSError("Simulated checkout failure")

    with pytest.raises(
        OSError,
        match="Simulated checkout failure",
    ):
        service.checkout_with_runtime(
            runtime,
            "test",
            checkout_operation=checkout,
        )

    assert not runtime.runner._lock._is_owned()

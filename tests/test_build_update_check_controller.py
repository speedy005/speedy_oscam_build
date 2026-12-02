"""Automatic and manual simulated update check regression."""

from dataclasses import replace
from threading import Event, Thread

import pytest

from updater.release_identity import ReleaseIdentity

from updater.check_controller import (
    DEFAULT_CHECK_INTERVAL,
    UpdateCheckController,
    UpdateCheckError,
    UpdateCheckSettings,
)


@pytest.fixture
def installed():
    return ReleaseIdentity(
        version="1.0.0",
        tag="v1.0.0",
        commit_sha="a" * 40,
        manifest_sha256="b" * 64,
    )


@pytest.fixture
def available():
    return ReleaseIdentity(
        version="1.1.0",
        tag="v1.1.0",
        commit_sha="c" * 40,
        manifest_sha256="d" * 64,
    )


def forbidden_provider():
    pytest.fail("Provider must not be called.")


def check(
    controller,
    installed,
    provider,
    *,
    trigger="startup",
    now=100000,
):
    result = controller.check(
        installed,
        trigger=trigger,
        now=now,
        simulated_provider=provider,
        simulate=True,
    )

    assert result.simulated is True

    for field in (
        "release_authentication_verified",
        "network_performed",
        "download_performed",
        "update_authorized",
        "update_performed",
        "production_authorized",
    ):
        assert getattr(result, field) is False

    return result


def test_default_settings():
    controller = UpdateCheckController()

    assert controller.settings.automatic_enabled
    assert controller.settings.channel == "stable"
    assert controller.settings.interval_seconds == 86400

    assert controller.last_attempt is None
    assert controller.last_success is None


def test_startup_check(installed, available):
    controller = UpdateCheckController()

    result = check(
        controller,
        installed,
        lambda: available,
    )

    assert result.status == "update_available"
    assert result.checked_at == 100000
    assert result.decision.update_available

    assert controller.last_attempt == 100000
    assert controller.last_success == 100000


def test_automatic_disabled(installed):
    controller = UpdateCheckController(
        UpdateCheckSettings(
            automatic_enabled=False,
        )
    )

    result = check(
        controller,
        installed,
        forbidden_provider,
    )

    assert result.status == "automatic_check_disabled"
    assert controller.last_attempt is None


def test_manual_with_automatic_disabled(
    installed, available
):
    controller = UpdateCheckController(
        UpdateCheckSettings(
            automatic_enabled=False,
        )
    )

    result = check(
        controller,
        installed,
        lambda: available,
        trigger="manual",
    )

    assert result.status == "update_available"


@pytest.mark.parametrize(
    "elapsed",
    [0, 1, 3600, 86399],
)
def test_automatic_interval(
    installed, available, elapsed
):
    controller = UpdateCheckController()

    check(
        controller,
        installed,
        lambda: available,
    )

    result = check(
        controller,
        installed,
        forbidden_provider,
        now=100000 + elapsed,
    )

    assert result.status == "check_not_due"
    assert controller.last_attempt == 100000


@pytest.mark.parametrize(
    "elapsed",
    [86400, 86401, 172800],
)
def test_automatic_check_due(
    installed, available, elapsed
):
    controller = UpdateCheckController()

    check(
        controller,
        installed,
        lambda: available,
    )

    result = check(
        controller,
        installed,
        lambda: available,
        now=100000 + elapsed,
    )

    assert result.status == "update_available"
    assert controller.last_success == 100000 + elapsed


def test_manual_ignores_interval(
    installed, available
):
    controller = UpdateCheckController()

    check(
        controller,
        installed,
        lambda: available,
    )

    result = check(
        controller,
        installed,
        lambda: available,
        trigger="manual",
        now=100001,
    )

    assert result.status == "update_available"
    assert controller.last_success == 100001


def test_custom_interval(installed, available):
    controller = UpdateCheckController(
        UpdateCheckSettings(
            interval_seconds=3600,
        )
    )

    check(
        controller,
        installed,
        lambda: available,
    )

    result = check(
        controller,
        installed,
        lambda: available,
        now=103600,
    )

    assert result.status == "update_available"


def test_provider_failure(installed):
    controller = UpdateCheckController()

    def provider():
        raise RuntimeError("Simulated provider failure")

    result = check(
        controller,
        installed,
        provider,
    )

    assert result.status == "check_failed"
    assert result.error_code == "release_provider_failed"
    assert controller.last_attempt == 100000
    assert controller.last_success is None

    result = check(
        controller,
        installed,
        forbidden_provider,
        now=100001,
    )

    assert result.status == "check_not_due"


@pytest.mark.parametrize(
    "response",
    [None, {}, (), "invalid"],
)
def test_invalid_provider_response(
    installed, response
):
    controller = UpdateCheckController()

    result = check(
        controller,
        installed,
        lambda: response,
    )

    assert result.status == "check_failed"
    assert result.error_code == "invalid_release_identity"
    assert controller.last_success is None


def test_invalid_release_metadata(
    installed, available
):
    controller = UpdateCheckController()

    result = check(
        controller,
        installed,
        lambda: replace(
            available,
            commit_sha="invalid",
        ),
    )

    assert result.status == "check_failed"
    assert result.error_code == "invalid_release_identity"


def test_manual_retry_after_failure(
    installed, available
):
    controller = UpdateCheckController()

    check(
        controller,
        installed,
        lambda: None,
    )

    result = check(
        controller,
        installed,
        lambda: available,
        trigger="manual",
        now=100001,
    )

    assert result.status == "update_available"
    assert controller.last_success == 100001


@pytest.mark.parametrize(
    "trigger",
    ["startup", "manual"],
)
def test_clock_regression(
    installed, available, trigger
):
    controller = UpdateCheckController()

    check(
        controller,
        installed,
        lambda: available,
    )

    result = check(
        controller,
        installed,
        forbidden_provider,
        trigger=trigger,
        now=99999,
    )

    assert result.status == "clock_regression"
    assert controller.last_attempt == 100000


@pytest.mark.parametrize(
    "channel,status",
    [
        ("stable", "prerelease_excluded"),
        ("preview", "update_available"),
    ],
)
def test_channel_forwarding(
    installed, available, channel, status
):
    controller = UpdateCheckController(
        UpdateCheckSettings(channel=channel)
    )

    result = check(
        controller,
        installed,
        lambda: replace(
            available,
            version="1.1.0rc1",
            tag="v1.1.0rc1",
        ),
    )

    assert result.status == status


def test_release_conflict(installed):
    controller = UpdateCheckController()

    result = check(
        controller,
        installed,
        lambda: replace(
            installed,
            commit_sha="c" * 40,
        ),
    )

    assert result.status == "release_conflict"
    assert result.decision.release_conflict


def test_concurrent_check_blocked(
    installed, available
):
    controller = UpdateCheckController()

    entered = Event()
    release = Event()
    results = []
    errors = []

    def provider():
        entered.set()

        if not release.wait(timeout=5):
            raise RuntimeError("Fixture timeout")

        return available

    def worker():
        try:
            results.append(
                check(
                    controller,
                    installed,
                    provider,
                )
            )
        except BaseException as exc:
            errors.append(exc)

    thread = Thread(target=worker)
    thread.start()

    try:
        assert entered.wait(timeout=5)

        result = check(
            controller,
            installed,
            forbidden_provider,
            trigger="manual",
        )

        assert result.status == "check_in_progress"

    finally:
        release.set()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert not errors
    assert len(results) == 1
    assert results[0].status == "update_available"


@pytest.mark.parametrize(
    "field,value",
    [
        ("automatic_enabled", 1),
        ("automatic_enabled", None),
        ("interval_seconds", True),
        ("interval_seconds", 3599),
        ("interval_seconds", 604801),
        ("interval_seconds", "86400"),
        ("channel", "nightly"),
        ("channel", None),
    ],
)
def test_invalid_settings(field, value):
    with pytest.raises(UpdateCheckError):
        UpdateCheckController(
            replace(
                UpdateCheckSettings(),
                **{field: value},
            )
        )


@pytest.mark.parametrize(
    "now",
    [None, True, -1, 1.5, "100000"],
)
def test_invalid_timestamp(installed, now):
    controller = UpdateCheckController()

    with pytest.raises(UpdateCheckError):
        check(
            controller,
            installed,
            forbidden_provider,
            now=now,
        )


@pytest.mark.parametrize(
    "trigger",
    [None, "", "background"],
)
def test_invalid_trigger(installed, trigger):
    controller = UpdateCheckController()

    with pytest.raises(UpdateCheckError):
        check(
            controller,
            installed,
            forbidden_provider,
            trigger=trigger,
        )


@pytest.mark.parametrize(
    "simulate",
    [False, None, 1, "yes"],
)
def test_production_check_blocked(
    installed, simulate
):
    controller = UpdateCheckController()

    with pytest.raises(
        UpdateCheckError,
        match="Production update checking unavailable",
    ):
        controller.check(
            installed,
            trigger="manual",
            now=100000,
            simulated_provider=forbidden_provider,
            simulate=simulate,
        )


def test_invalid_provider(installed):
    controller = UpdateCheckController()

    with pytest.raises(UpdateCheckError):
        check(
            controller,
            installed,
            None,
        )

"""Ownership and isolation of update transaction environments."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import stat

import pytest

from updater.isolated_update_environment import (
    IsolatedUpdateEnvironmentError,
    isolated_update_environment,
    verify_isolated_environment,
    require_environment_production_authorization,
)


FIELDS = (
    "program_root",
    "runtime_root",
    "control_root",
    "incoming_root",
    "neighbor_root",
)


def test_private_environment():
    with isolated_update_environment(
        simulate=True
    ) as environment:
        root = environment.root

        assert root.parent == Path("/tmp")
        assert root.name.startswith(
            "speedy-update-transaction-"
        )

        assert verify_isolated_environment(
            environment
        ) is environment

        paths = [
            getattr(environment, field)
            for field in FIELDS
        ]

        assert len(set(paths)) == 5
        assert set(root.iterdir()) == set(paths)

        for path in [root, *paths]:
            assert path.is_dir()
            assert not path.is_symlink()
            assert stat.S_IMODE(
                path.stat().st_mode
            ) == 0o700

        for path in paths:
            assert not list(path.iterdir())

        assert environment.simulation_only is True
        assert environment.production_authorized is False
        assert environment.startup_authorized is False
        assert environment.exchange_authorized is False

    assert not root.exists()


@pytest.mark.parametrize(
    "simulate", [False, None, 1, "true", {}, object()]
)
def test_explicit_simulation_required(simulate):
    with pytest.raises(IsolatedUpdateEnvironmentError):
        with isolated_update_environment(
            simulate=simulate
        ):
            pytest.fail("Unexpected environment creation")


def test_default_simulation_blocked():
    with pytest.raises(IsolatedUpdateEnvironmentError):
        with isolated_update_environment():
            pytest.fail("Unexpected environment creation")


@pytest.mark.parametrize(
    "value", [None, True, {}, object()]
)
def test_invalid_environment(value):
    with pytest.raises(IsolatedUpdateEnvironmentError):
        verify_isolated_environment(value)


def test_expired_environment():
    with isolated_update_environment(
        simulate=True
    ) as environment:
        verify_isolated_environment(environment)

    with pytest.raises(IsolatedUpdateEnvironmentError):
        verify_isolated_environment(environment)


def test_copied_environment_rejected():
    with isolated_update_environment(
        simulate=True
    ) as environment:
        copied = replace(environment)

        assert copied == environment
        assert copied is not environment

        with pytest.raises(IsolatedUpdateEnvironmentError):
            verify_isolated_environment(copied)

        verify_isolated_environment(environment)


@pytest.mark.parametrize("field", FIELDS)
def test_foreign_path_rejected(tmp_path, field):
    with isolated_update_environment(
        simulate=True
    ) as environment:
        changed = replace(
            environment, **{field: tmp_path}
        )

        with pytest.raises(IsolatedUpdateEnvironmentError):
            verify_isolated_environment(changed)

    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "field",
    (
        "production_authorized",
        "startup_authorized",
        "exchange_authorized",
    ),
)
def test_modified_authorization(field):
    with isolated_update_environment(
        simulate=True
    ) as environment:
        changed = replace(
            environment, **{field: True}
        )

        with pytest.raises(IsolatedUpdateEnvironmentError):
            verify_isolated_environment(changed)


@pytest.mark.parametrize("field", FIELDS)
def test_directory_replacement(field):
    with isolated_update_environment(
        simulate=True
    ) as environment:
        path = getattr(environment, field)
        retired = path.with_name(path.name + "-retired")

        path.rename(retired)
        path.mkdir(mode=0o700)

        try:
            with pytest.raises(
                IsolatedUpdateEnvironmentError
            ):
                verify_isolated_environment(environment)

        finally:
            path.rmdir()
            retired.rename(path)

        verify_isolated_environment(environment)


@pytest.mark.parametrize("field", FIELDS)
def test_directory_symlink_rejected(tmp_path, field):
    fixture = tmp_path / "protected"
    fixture.mkdir()
    protected = fixture / "fixture"
    protected.write_bytes(b"protected")

    with isolated_update_environment(
        simulate=True
    ) as environment:
        path = getattr(environment, field)
        retired = path.with_name(path.name + "-retired")

        path.rename(retired)
        path.symlink_to(
            fixture, target_is_directory=True
        )

        try:
            with pytest.raises(
                IsolatedUpdateEnvironmentError
            ):
                verify_isolated_environment(environment)

        finally:
            path.unlink()
            retired.rename(path)

        verify_isolated_environment(environment)

    assert protected.read_bytes() == b"protected"


@pytest.mark.parametrize(
    "field", ("root", *FIELDS)
)
def test_unsafe_permissions(field):
    with isolated_update_environment(
        simulate=True
    ) as environment:
        path = getattr(environment, field)
        path.chmod(0o755)

        try:
            with pytest.raises(
                IsolatedUpdateEnvironmentError
            ):
                verify_isolated_environment(environment)

        finally:
            path.chmod(0o700)

        verify_isolated_environment(environment)


def test_foreign_thread_rejected():
    with isolated_update_environment(
        simulate=True
    ) as environment:
        with ThreadPoolExecutor(
            max_workers=1
        ) as executor:
            future = executor.submit(
                verify_isolated_environment,
                environment,
            )

            with pytest.raises(
                IsolatedUpdateEnvironmentError
            ):
                future.result()

        verify_isolated_environment(environment)


def test_independent_environments():
    with isolated_update_environment(
        simulate=True
    ) as first:
        with isolated_update_environment(
            simulate=True
        ) as second:
            assert first.root != second.root

            verify_isolated_environment(first)
            verify_isolated_environment(second)

            marker = first.runtime_root / "fixture"
            marker.write_bytes(b"first")

            assert not list(second.runtime_root.iterdir())

        assert not second.root.exists()

        verify_isolated_environment(first)

    assert not first.root.exists()


@pytest.mark.parametrize(
    "exception", [RuntimeError, KeyboardInterrupt, SystemExit]
)
def test_cleanup_after_failure(exception):
    with pytest.raises(exception):
        with isolated_update_environment(
            simulate=True
        ) as environment:
            root = environment.root

            fixture = environment.program_root / "fixture"
            fixture.write_bytes(b"temporary")

            raise exception("Simulated interruption")

    assert not root.exists()

    with pytest.raises(IsolatedUpdateEnvironmentError):
        verify_isolated_environment(environment)


def test_production_always_blocked():
    with isolated_update_environment(
        simulate=True
    ) as environment:
        for value in (environment, None, True, {}):
            with pytest.raises(
                IsolatedUpdateEnvironmentError
            ):
                require_environment_production_authorization(
                    value
                )

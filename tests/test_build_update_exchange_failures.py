"""Fault injection for disposable release exchange."""

import errno
from pathlib import Path
import tempfile

import pytest

import updater.isolated_release_exchange as exchange

from tests.test_build_update_target_release import (
    target_fixture,
)

from tests.test_build_update_isolated_release_exchange import (
    run_exchange,
)

from updater.isolated_release_exchange import (
    IsolatedReleaseExchangeError,
)


def snapshot(root):
    result = {}

    for path in sorted(root.rglob("*")):
        info = path.lstat()

        result[path.relative_to(root).as_posix()] = (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
            path.read_bytes() if path.is_file() else None,
        )

    return result


@pytest.fixture
def monitored_exchange(target_fixture, monkeypatch):
    _, record, _, _, release = target_fixture

    old = Path(record.program_root).parent / "old"

    before_old = snapshot(old)
    before_new = snapshot(release.root)

    created = []

    original = tempfile.TemporaryDirectory

    def tracked_directory(*args, **kwargs):
        directory = original(*args, **kwargs)

        if kwargs.get("prefix") == "speedy-update-exchange-":
            created.append(Path(directory.name))

        return directory

    monkeypatch.setattr(
        exchange.tempfile,
        "TemporaryDirectory",
        tracked_directory,
    )

    def verify_after_failure():
        assert created, "Rehearsal sandbox was not created"

        for root in created:
            assert not root.exists()

        assert snapshot(old) == before_old
        assert snapshot(release.root) == before_new

        assert not Path(record.program_root).exists()
        assert not Path(record.runtime_root).exists()
        assert not Path(record.archive_root).exists()

    return target_fixture, created, verify_after_failure


def is_program_path(path, roots):
    path = Path(path)

    return any(
        root / "speedy_oscam_build" in path.parents
        for root in roots
    )


@pytest.mark.parametrize(
    "error_number",
    [
        errno.EIO,
        errno.ENOSPC,
        errno.EACCES,
        errno.EROFS,
    ],
)
def test_replace_failure(
    monitored_exchange, monkeypatch, error_number
):
    fixture, roots, verify = monitored_exchange

    original = exchange.os.replace
    failures = []

    def fail(source, destination, *args, **kwargs):
        if is_program_path(destination, roots):
            failures.append(Path(destination))

            raise OSError(
                error_number,
                "Simulated replacement failure",
            )

        return original(
            source, destination, *args, **kwargs
        )

    monkeypatch.setattr(exchange.os, "replace", fail)

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(fixture)

    assert len(failures) == 1
    verify()


@pytest.mark.parametrize(
    "error_number",
    [
        errno.EIO,
        errno.ENOSPC,
        errno.EACCES,
        errno.EEXIST,
    ],
)
def test_add_failure(
    monitored_exchange, monkeypatch, error_number
):
    fixture, roots, verify = monitored_exchange

    original = exchange.os.link
    failures = []

    def fail(source, destination, *args, **kwargs):
        if is_program_path(destination, roots):
            failures.append(Path(destination))

            raise OSError(
                error_number,
                "Simulated addition failure",
            )

        return original(
            source, destination, *args, **kwargs
        )

    monkeypatch.setattr(exchange.os, "link", fail)

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(fixture)

    assert len(failures) == 1
    verify()


@pytest.mark.parametrize(
    "error_number",
    [
        errno.EIO,
        errno.EACCES,
        errno.EROFS,
    ],
)
def test_remove_failure(
    monitored_exchange, monkeypatch, error_number
):
    fixture, roots, verify = monitored_exchange

    original = Path.unlink
    failures = []

    def fail(path, *args, **kwargs):
        if (
            path.name == "removed.py"
            and is_program_path(path, roots)
        ):
            failures.append(path)

            raise OSError(
                error_number,
                "Simulated removal failure",
            )

        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail)

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(fixture)

    assert len(failures) == 1
    verify()


@pytest.mark.parametrize(
    "copy_number",
    [1, 3, 5],
)
def test_copy_failure(
    monitored_exchange, monkeypatch, copy_number
):
    fixture, _, verify = monitored_exchange

    original = exchange._copy_verified
    calls = []

    def fail(source, destination, entry):
        calls.append(destination)

        if len(calls) == copy_number:
            raise OSError(
                errno.ENOSPC,
                "Simulated copy failure",
            )

        return original(source, destination, entry)

    monkeypatch.setattr(
        exchange, "_copy_verified", fail
    )

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(fixture)

    assert len(calls) == copy_number
    verify()


@pytest.mark.parametrize(
    "phase",
    [
        "_prune_retired_directories",
        "_verify_program_inventory",
        "reverify_update_target",
    ],
)
def test_verification_phase_failure(
    monitored_exchange, monkeypatch, phase
):
    fixture, _, verify = monitored_exchange

    failures = []

    def fail(*args, **kwargs):
        failures.append(phase)

        raise OSError(
            errno.EIO,
            "Simulated verification failure",
        )

    monkeypatch.setattr(exchange, phase, fail)

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(fixture)

    assert failures == [phase]
    verify()


def test_failure_after_successful_replacement(
    monitored_exchange, monkeypatch
):
    fixture, roots, verify = monitored_exchange

    original = exchange.os.replace
    completed = []

    def fail_after(source, destination, *args, **kwargs):
        result = original(
            source, destination, *args, **kwargs
        )

        if is_program_path(destination, roots):
            completed.append(Path(destination))

            assert Path(destination).is_file()

            raise OSError(
                errno.EIO,
                "Failure after successful replacement",
            )

        return result

    monkeypatch.setattr(
        exchange.os, "replace", fail_after
    )

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(fixture)

    assert len(completed) == 1
    verify()


def test_failure_after_successful_addition(
    monitored_exchange, monkeypatch
):
    fixture, roots, verify = monitored_exchange

    original = exchange.os.link
    completed = []

    def fail_after(source, destination, *args, **kwargs):
        result = original(
            source, destination, *args, **kwargs
        )

        if is_program_path(destination, roots):
            completed.append(Path(destination))

            assert Path(destination).is_file()

            raise OSError(
                errno.EIO,
                "Failure after successful addition",
            )

        return result

    monkeypatch.setattr(
        exchange.os, "link", fail_after
    )

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(fixture)

    assert len(completed) == 1
    verify()


def test_failure_after_successful_removal(
    monitored_exchange, monkeypatch
):
    fixture, roots, verify = monitored_exchange

    original = Path.unlink
    completed = []

    def fail_after(path, *args, **kwargs):
        result = original(path, *args, **kwargs)

        if (
            path.name == "removed.py"
            and is_program_path(path, roots)
        ):
            completed.append(path)

            assert not path.exists()

            raise OSError(
                errno.EIO,
                "Failure after successful removal",
            )

        return result

    monkeypatch.setattr(Path, "unlink", fail_after)

    with pytest.raises(IsolatedReleaseExchangeError):
        run_exchange(fixture)

    assert len(completed) == 1
    verify()


@pytest.mark.parametrize(
    "interruption",
    [KeyboardInterrupt, SystemExit],
)
def test_interrupted_exchange_cleanup(
    monitored_exchange, monkeypatch, interruption
):
    fixture, roots, verify = monitored_exchange

    original = exchange.os.replace
    interrupted = []

    def stop(source, destination, *args, **kwargs):
        if is_program_path(destination, roots):
            interrupted.append(Path(destination))
            raise interruption("Simulated interruption")

        return original(
            source, destination, *args, **kwargs
        )

    monkeypatch.setattr(exchange.os, "replace", stop)

    with pytest.raises(interruption):
        run_exchange(fixture)

    assert len(interrupted) == 1
    verify()


def test_retry_after_failed_rehearsal(
    monitored_exchange, monkeypatch
):
    fixture, roots, verify = monitored_exchange

    original = exchange.os.replace

    def fail(source, destination, *args, **kwargs):
        if is_program_path(destination, roots):
            raise OSError(
                errno.EIO,
                "Simulated first attempt failure",
            )

        return original(
            source, destination, *args, **kwargs
        )

    with monkeypatch.context() as temporary_patch:
        temporary_patch.setattr(
            exchange.os, "replace", fail
        )

        with pytest.raises(IsolatedReleaseExchangeError):
            run_exchange(fixture)

    verify()

    result = run_exchange(fixture)

    assert result.isolated_exchange_completed is True
    assert result.current_version == "1.1.0"
    assert result.production_authorized is False

    assert len(roots) == 2
    verify()

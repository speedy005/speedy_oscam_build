"""Regression tests for the isolated backup baseline."""

from dataclasses import replace
import shutil

import pytest

from installer.shared_runtime_reservation import (
    shared_runtime_reservation,
)

from updater.isolated_update_environment import (
    isolated_update_environment,
)

from updater.isolated_backup_baseline import (
    BackupBaselineError,
    verify_backup_baseline,
    require_baseline_authorization,
)

from updater.release_exchange_plan import (
    create_release_exchange_plan,
)

from updater.update_recovery_journal import (
    create_recovery_journal,
)

from tests.test_build_update_backup_semantics import (
    semantic_fixture,
    completed,
    locked_fixture,
    real_backup_fixture,
    assert_locked,
    verify,
)


@pytest.fixture
def baseline_fixture(semantic_fixture, locked_fixture):
    service = semantic_fixture["service"]
    binding = semantic_fixture["binding"]
    installed = semantic_fixture["installed_document"]
    available = locked_fixture[1]["available_document"]

    plan = create_release_exchange_plan(
        binding.record,
        installed,
        available,
    )

    initial = create_recovery_journal(
        semantic_fixture["control_root"],
        binding,
        plan,
        installed,
        available,
        simulate=True,
    )

    with shared_runtime_reservation(
        service.runtime_root
    ) as reservation:

        semantics = verify(
            semantic_fixture, reservation
        )

        with isolated_update_environment(
            simulate=True
        ) as environment:

            shutil.copytree(
                service.program_root,
                environment.program_root,
                dirs_exist_ok=True,
                symlinks=True,
            )

            shutil.copytree(
                service.runtime_root,
                environment.runtime_root,
                dirs_exist_ok=True,
                symlinks=True,
                ignore=shutil.ignore_patterns(
                    ".speedy-build-station.lock",
                    ".speedy-runtime-state",
                ),
            )

            yield {
                **semantic_fixture,
                "environment": environment,
                "reservation": reservation,
                "semantics": semantics,
                "initial": initial,
                "simulate": True,
            }


def check(fixture, **overrides):
    arguments = dict(fixture)
    arguments.update(overrides)

    return verify_backup_baseline(**arguments)


def test_verified_baseline(baseline_fixture):
    result = check(baseline_fixture)

    assert result.baseline_verified is True
    assert result.backup_reverified is True
    assert result.source_runtime_reserved is True
    assert result.simulation_only is True
    assert result.verified_entries > 0
    assert result.verified_files > 0
    assert result.verified_bytes > 0

    assert result.rollback_verified is False
    assert result.exchange_authorized is False
    assert result.startup_authorized is False
    assert result.production_authorized is False

    assert_locked(
        baseline_fixture["service"].runtime_root
    )

    assert check(baseline_fixture) == result


@pytest.mark.parametrize(
    "scope,relative",
    [
        ("program", "VERSION"),
        ("program", "app/rollback_fixture.py"),
        ("runtime", "settings.json"),
        ("runtime", "patches/custom.patch"),
        ("runtime", "profiles/default.json"),
        ("runtime", "binaries/oscam"),
        ("runtime", "logs/build.log"),
    ],
)
@pytest.mark.parametrize(
    "mutation", ["modified", "removed", "permissions"]
)
def test_isolated_inventory_mismatch(
    baseline_fixture, scope, relative, mutation
):
    environment = baseline_fixture["environment"]
    root = getattr(environment, scope + "_root")
    path = root / relative

    if mutation == "modified":
        path.write_bytes(b"changed isolated data")

    elif mutation == "removed":
        path.unlink()

    else:
        path.chmod(
            (path.stat().st_mode & 0o777) ^ 0o100
        )

    with pytest.raises(
        BackupBaselineError,
        match="Isolated baseline differs",
    ):
        check(baseline_fixture)

    assert_locked(
        baseline_fixture["service"].runtime_root
    )


@pytest.mark.parametrize("scope", ["program", "runtime"])
@pytest.mark.parametrize(
    "kind", ["file", "directory", "symlink"]
)
def test_unexpected_entry(
    baseline_fixture, scope, kind
):
    environment = baseline_fixture["environment"]
    root = getattr(environment, scope + "_root")
    path = root / "unexpected-fixture"

    if kind == "file":
        path.write_bytes(b"unexpected")

    elif kind == "directory":
        path.mkdir()

    else:
        path.symlink_to(
            "VERSION"
            if scope == "program"
            else "settings.json"
        )

    with pytest.raises(BackupBaselineError):
        check(baseline_fixture)


@pytest.mark.parametrize(
    "field,value",
    [
        ("transaction_id", "f" * 32),
        ("journal_sha256", "f" * 64),
        ("preparation_sha256", "f" * 64),
    ],
)
def test_foreign_journal(
    baseline_fixture, field, value
):
    initial = replace(
        baseline_fixture["initial"],
        **{field: value},
    )

    with pytest.raises(
        BackupBaselineError,
        match="Initial recovery binding mismatch",
    ):
        check(baseline_fixture, initial=initial)


@pytest.mark.parametrize(
    "value", [False, None, 1, "true"]
)
def test_explicit_simulation(
    baseline_fixture, value
):
    with pytest.raises(BackupBaselineError):
        check(baseline_fixture, simulate=value)


def test_missing_reservation(baseline_fixture):
    with pytest.raises(BackupBaselineError):
        check(baseline_fixture, reservation=None)


def test_forged_semantics(baseline_fixture):
    semantics = replace(
        baseline_fixture["semantics"],
        production_authorized=True,
    )

    with pytest.raises(BackupBaselineError):
        check(baseline_fixture, semantics=semantics)


def test_changed_original(baseline_fixture):
    service = baseline_fixture["service"]

    (service.runtime_root / "settings.json").write_bytes(
        b"changed original fixture"
    )

    with pytest.raises(BackupBaselineError):
        check(baseline_fixture)


def test_production_always_blocked(baseline_fixture):
    result = check(baseline_fixture)

    for value in (result, None, True, {}):
        with pytest.raises(BackupBaselineError):
            require_baseline_authorization(value)


@pytest.mark.parametrize("fail_exchange", [False, True, "crash"])
def test_real_backup_transaction_integration(
    baseline_fixture, locked_fixture, tmp_path,
    monkeypatch, fail_exchange
):
    import hashlib
    import tarfile

    from app.core.update_guard import UPDATE_PENDING

    from installer.release_verification import (
        ReleaseExpectation,
        verified_release,
    )

    from installer.release_manifest import (
        parse_manifest,
    )

    from updater.isolated_release_exchange import (
        _verify_program_inventory,
    )

    from updater.isolated_transaction_flow import (
        run_isolated_transaction,
        TransactionFlowError,
    )

    from updater.update_recovery_storage import (
        read_recovery_journal,
    )

    import updater.isolated_transaction_exchange as exchange_module

    fixture = baseline_fixture
    environment = fixture["environment"]
    service = fixture["service"]
    binding = fixture["binding"]

    installed = fixture["installed_document"]
    available = locked_fixture[1]["available_document"]

    plan = create_release_exchange_plan(
        binding.record,
        installed,
        available,
    )

    source_release = service.program_root.parent / "available"

    archive = tmp_path / "integration-release.tar.gz"
    staging = tmp_path / "integration-staging"
    staging.mkdir(mode=0o700)

    with tarfile.open(archive, "w:gz") as bundle:
        bundle.add(
            source_release,
            arcname="speedy_oscam_build",
        )

    expectation = ReleaseExpectation(
        version=parse_manifest(available).version,
        archive_sha256=hashlib.sha256(
            archive.read_bytes()
        ).hexdigest(),
        manifest_sha256=hashlib.sha256(
            available
        ).hexdigest(),
    )

    original_catalog = service.catalog()

    def snapshot(root):
        return {
            str(path.relative_to(root)): (
                path.read_bytes(),
                path.stat().st_mode,
            )
            for path in root.rglob("*")
            if path.is_file()
        }

    original_program = snapshot(service.program_root)
    original_runtime = snapshot(service.runtime_root)
    isolated_program = snapshot(environment.program_root)

    failures = []

    if fail_exchange == "crash":
        import os

        original_prune = (
            exchange_module._prune_retired_directories
        )

        def crash_after_exchange(*args, **kwargs):
            assert snapshot(
                environment.program_root
            ) != isolated_program

            os._exit(73)

        monkeypatch.setattr(
            exchange_module,
            "_prune_retired_directories",
            crash_after_exchange,
        )

    elif fail_exchange:
        original_prune = (
            exchange_module._prune_retired_directories
        )

        def injected_failure(*args, **kwargs):
            if not failures:
                assert snapshot(
                    environment.program_root
                ) != isolated_program

                failures.append(True)

                raise OSError(
                    "Injected real-backup exchange failure"
                )

            return original_prune(*args, **kwargs)

        monkeypatch.setattr(
            exchange_module,
            "_prune_retired_directories",
            injected_failure,
        )

    with verified_release(
        archive,
        available,
        expectation,
        staging_parent=staging,
    ) as release:

        release.root.chmod(0o700)

        arguments = dict(
            environment=environment,
            initial=fixture["initial"],
            plan=plan,
            record=binding.record,
            installed_document=installed,
            available_document=available,
            release=release,
            simulate=True,
            complete=True,
            release_startup_marker=True,
            backup_context=(
                fixture["control_root"],
                binding,
                service,
                fixture["reservation"],
                fixture["semantics"],
            ),
        )

        if fail_exchange == "crash":
            import os
            import subprocess
            import sys
            from pathlib import Path

            if os.environ.get("OSCAM_CRASH_CHILD") == "1":
                print(
                    "CRASH_ROOT=" + str(environment.root),
                    flush=True,
                )

                import json

                print(
                    "CRASH_SOURCE=" + json.dumps({
                        "program": str(service.program_root),
                        "runtime": str(service.runtime_root),
                        "control": str(service.control_root),
                        "archive": str(service.archive_root),
                        "preparation": str(fixture["control_root"]),
                    }),
                    flush=True,
                )

                run_isolated_transaction(**arguments)

                pytest.fail("Expected process termination.")

            child = subprocess.run(
                [
                    sys.executable,
                    "-u",
                    "-m",
                    "pytest",
                    "-s",
                    "-q",
                    "tests/test_build_update_backup_baseline.py",
                    "-k",
                    "test_real_backup_transaction_integration and crash",
                ],
                env={
                    **os.environ,
                    "OSCAM_CRASH_CHILD": "1",
                },
                capture_output=True,
                text=True,
                timeout=60,
            )

            output = child.stdout + child.stderr

            roots = [
                line.split("CRASH_ROOT=", 1)[1].strip()
                for line in child.stdout.splitlines()
                if "CRASH_ROOT=" in line
            ]

            assert len(roots) == 1, output

            crashed_root = Path(roots[0])

            assert crashed_root.parent == Path("/tmp")
            assert crashed_root.name.startswith(
                "speedy-update-transaction-"
            )
            assert crashed_root.resolve() == crashed_root

            try:
                assert child.returncode == 73, output

                # The child has already crashed as intended.
                # Restore the real implementation for recovery.
                monkeypatch.setattr(
                    exchange_module,
                    "_prune_retired_directories",
                    original_prune,
                )

                print(
                    "OK: Crash injection disabled after child exit.",
                    flush=True,
                )

                journal = read_recovery_journal(
                    crashed_root / "control"
                )

                assert journal.state == "exchange_started"

                assert (
                    crashed_root
                    / "runtime"
                    / UPDATE_PENDING
                ).is_file()

                crashed_program = crashed_root / "simulated_oscam_build"

                assert (
                    snapshot(crashed_program)
                    != isolated_program
                )

                _verify_program_inventory(
                    crashed_program,
                    parse_manifest(available),
                )

                from updater.isolated_update_environment import (
                    reopen_isolated_update_environment,
                    verify_isolated_environment,
                    IsolatedUpdateEnvironmentError,
                )

                with reopen_isolated_update_environment(
                    crashed_root,
                    simulate=True,
                ) as recovered_environment:

                    verify_isolated_environment(
                        recovered_environment
                    )

                    assert (
                        recovered_environment.program_root
                        == crashed_program
                    )

                    assert (
                        read_recovery_journal(
                            recovered_environment.control_root
                        ) == journal
                    )

                    with pytest.raises(
                        IsolatedUpdateEnvironmentError
                    ):
                        with reopen_isolated_update_environment(
                            crashed_root,
                            simulate=True,
                        ):
                            pytest.fail(
                                "Concurrent takeover accepted."
                            )

                    from updater.isolated_transaction_reservation import (
                        isolated_transaction_reservation,
                    )

                    with isolated_transaction_reservation(
                        recovered_environment,
                        simulate=True,
                        recovery=True,
                    ) as recovery_reservation:

                        recovery_reservation.verify_marked(
                            recovered_environment,
                            journal,
                        )

                        assert (
                            recovered_environment.runtime_root
                            / UPDATE_PENDING
                        ).is_file()

                        assert_locked(
                            recovered_environment.runtime_root
                        )

                        print(
                            "OK: Crashed runtime reserved.",
                            flush=True,
                        )

                        print(
                            "OK: Recovery marker verified under lock.",
                            flush=True,
                        )

                    print(
                        "OK: Crashed environment reopened.",
                        flush=True,
                    )

                    print(
                        "OK: Concurrent takeover rejected.",
                        flush=True,
                    )

                assert crashed_root.is_dir()

                with pytest.raises(
                    IsolatedUpdateEnvironmentError
                ):
                    verify_isolated_environment(
                        recovered_environment
                    )

                print(
                    "OK: Recovery ownership released safely.",
                    flush=True,
                )

                import tempfile

                from updater.update_recovery_backup import (
                    verify_interrupted_update_backup,
                )

                import json

                from installer.backup_restore_service import (
                    BackupRestoreService,
                )

                source_lines = [
                    line.split("CRASH_SOURCE=", 1)[1]
                    for line in child.stdout.splitlines()
                    if "CRASH_SOURCE=" in line
                ]

                assert len(source_lines) == 1, output

                child_source = json.loads(source_lines[0])

                child_service = BackupRestoreService(
                    program_root=Path(child_source["program"]),
                    runtime_root=Path(child_source["runtime"]),
                    control_root=Path(child_source["control"]),
                    archive_root=Path(child_source["archive"]),
                )

                child_control = Path(
                    child_source["preparation"]
                )

                marker_path = (
                    crashed_root
                    / "runtime"
                    / UPDATE_PENDING
                )

                marker_before = marker_path.read_bytes()
                program_before = snapshot(crashed_program)

                child_catalog = child_service.catalog()

                from contextlib import ExitStack

                with ExitStack() as source_stack:
                    child_reservation = source_stack.enter_context(
                        shared_runtime_reservation(
                            child_service.runtime_root
                        )
                    )

                    evidence = verify_interrupted_update_backup(
                        child_control,
                        crashed_root / "control",
                        child_service,
                        child_reservation,
                        simulate=True,
                    )

                    assert (
                        evidence.transaction_id
                        == journal.transaction_id
                    )

                    assert (
                        evidence.preparation_sha256
                        == journal.preparation_sha256
                    )

                    assert evidence.backup_reverified is True
                    assert evidence.production_authorized is False

                    backup = evidence.backup

                    with tempfile.TemporaryDirectory(
                        prefix="speedy-restore-integration-"
                    ) as temporary:

                        sandbox = Path(temporary).resolve()

                        for name in (
                            "program",
                            "runtime",
                            "control",
                            "restored-program",
                            "restored-runtime",
                        ):
                            (sandbox / name).mkdir(mode=0o700)

                        restored = child_service.restore_isolated(
                            backup.backup_id,
                            sandbox,
                            confirmed=True,
                        )

                        assert restored.preparation_completed is True
                        assert restored.production_authorized is False

                        assert (
                            restored.archive_sha256
                            == backup.sha256
                        )

                        assert (
                            restored.archive_manifest_sha256
                            == backup.manifest_sha256
                        )

                        _verify_program_inventory(
                            sandbox / "program",
                            parse_manifest(installed),
                        )

                        print(
                            "OK: Exact transaction backup restored.",
                            flush=True,
                        )

                        from updater.update_recovery_binding import (
                            inspect_completed_update_preparation,
                        )

                        from updater.isolated_transaction_exchange import (
                            restore_interrupted_release,
                        )

                        child_binding = (
                            inspect_completed_update_preparation(
                                child_control
                            )
                        )

                        child_plan = create_release_exchange_plan(
                            child_binding.record,
                            installed,
                            available,
                        )

                        import os

                        original_replace = os.replace
                        interrupted_replacements = []

                        def interrupt_rollback_replace(
                            src, dst, *args, **kwargs
                        ):
                            result = original_replace(
                                src, dst, *args, **kwargs
                            )

                            destination = Path(dst)

                            if (
                                destination.is_absolute()
                                and destination.is_relative_to(
                                    crashed_program
                                )
                                and not interrupted_replacements
                            ):
                                interrupted_replacements.append(
                                    destination
                                )

                                raise OSError(
                                    "Injected rollback interruption."
                                )

                            return result

                        from updater.isolated_transaction_reservation import (
                            TransactionReservationError,
                        )

                        with monkeypatch.context() as interruption:
                            interruption.setattr(
                                os,
                                "replace",
                                interrupt_rollback_replace,
                            )

                            with pytest.raises(
                                TransactionReservationError
                            ):
                                with reopen_isolated_update_environment(
                                    crashed_root,
                                    simulate=True,
                                ) as interrupted_environment:

                                    with isolated_transaction_reservation(
                                        interrupted_environment,
                                        simulate=True,
                                        recovery=True,
                                    ) as interrupted_lock:

                                        restore_interrupted_release(
                                            interrupted_environment,
                                            sandbox / "program",
                                            installed,
                                            available,
                                            child_plan,
                                            child_binding,
                                            child_service,
                                            child_control,
                                            child_reservation,
                                            interrupted_lock,
                                            simulate=True,
                                        )

                        assert len(interrupted_replacements) == 1

                        interrupted_journal = read_recovery_journal(
                            crashed_root / "control"
                        )

                        assert (
                            interrupted_journal.state
                            == "recovery_required"
                        )

                        assert (
                            marker_path.read_bytes()
                            == marker_before
                        )

                        print(
                            "OK: Rollback interrupted after file replacement.",
                            flush=True,
                        )

                        print(
                            "OK: Interrupted rollback remains recoverable.",
                            flush=True,
                        )

                        # Release the source reservation before handing
                        # recovery to an independent process.
                        recovery_payload = {
                            "root": str(crashed_root),
                            "restored_program": str(sandbox / "program"),
                            "installed": installed.hex(),
                            "available": available.hex(),
                            "source": child_source,
                        }

                        recovery_child_code = """
                        import json
                        import os
                        import sys
                        from pathlib import Path

                        from installer.backup_restore_service import BackupRestoreService
                        from installer.shared_runtime_reservation import shared_runtime_reservation
                        from updater.isolated_update_environment import reopen_isolated_update_environment
                        from updater.isolated_transaction_reservation import isolated_transaction_reservation
                        from updater.update_recovery_binding import inspect_completed_update_preparation
                        from updater.release_exchange_plan import create_release_exchange_plan
                        from updater.isolated_transaction_exchange import restore_interrupted_release

                        payload = json.loads(sys.argv[1])
                        source = payload["source"]
                        root = Path(payload["root"])

                        service = BackupRestoreService(
                            program_root=Path(source["program"]),
                            runtime_root=Path(source["runtime"]),
                            control_root=Path(source["control"]),
                            archive_root=Path(source["archive"]),
                        )

                        control = Path(source["preparation"])
                        installed = bytes.fromhex(payload["installed"])
                        available = bytes.fromhex(payload["available"])

                        binding = inspect_completed_update_preparation(control)

                        plan = create_release_exchange_plan(
                            binding.record,
                            installed,
                            available,
                        )

                        original_replace = os.replace

                        def crash_after_replacement(src, dst, *args, **kwargs):
                            result = original_replace(src, dst, *args, **kwargs)

                            destination = Path(dst)

                            if (
                                destination.is_absolute()
                                and destination.is_relative_to(
                                    root / "simulated_oscam_build"
                                )
                            ):
                                print(
                                    "OK: Hard rollback crash after replacement.",
                                    flush=True,
                                )
                                os._exit(74)

                            return result

                        with shared_runtime_reservation(
                            service.runtime_root
                        ) as source_lock:

                            with reopen_isolated_update_environment(
                                root,
                                simulate=True,
                            ) as environment:

                                with isolated_transaction_reservation(
                                    environment,
                                    simulate=True,
                                    recovery=True,
                                ) as recovery_lock:

                                    os.replace = crash_after_replacement

                                    restore_interrupted_release(
                                        environment,
                                        Path(payload["restored_program"]),
                                        installed,
                                        available,
                                        plan,
                                        binding,
                                        service,
                                        control,
                                        source_lock,
                                        recovery_lock,
                                        simulate=True,
                                    )

                        raise SystemExit("Expected hard rollback crash.")
                        """

                        child_reservation.verify(child_service.runtime_root)


                        source_stack.close()

                        recovery_child = subprocess.run(
                            [
                                sys.executable,
                                "-u",
                                "-c",
                                recovery_child_code,
                                json.dumps(recovery_payload),
                            ],
                            capture_output=True,
                            text=True,
                            timeout=60,
                        )

                        recovery_output = (
                            recovery_child.stdout
                            + recovery_child.stderr
                        )

                        print(recovery_output, flush=True)

                        assert recovery_child.returncode == 74, recovery_output

                        assert (
                            "OK: Hard rollback crash after replacement."
                            in recovery_child.stdout
                        )

                        hard_crash_journal = read_recovery_journal(
                            crashed_root / "control"
                        )

                        assert hard_crash_journal.state == "rollback_started"

                        assert marker_path.read_bytes() == marker_before

                        child_reservation = source_stack.enter_context(
                            shared_runtime_reservation(
                                child_service.runtime_root
                            )
                        )

                        child_reservation.verify(child_service.runtime_root)

                        print(
                            "OK: Hard rollback crash journal retained.",
                            flush=True,
                        )

                        print(
                            "OK: Source ownership reacquired after hard crash.",
                            flush=True,
                        )

                        with reopen_isolated_update_environment(
                            crashed_root,
                            simulate=True,
                        ) as recovery_environment:

                            with isolated_transaction_reservation(
                                recovery_environment,
                                simulate=True,
                                recovery=True,
                            ) as recovery_lock:

                                rollback_journal = (
                                    restore_interrupted_release(
                                        recovery_environment,
                                        sandbox / "program",
                                        installed,
                                        available,
                                        child_plan,
                                        child_binding,
                                        child_service,
                                        child_control,
                                        child_reservation,
                                        recovery_lock,
                                        simulate=True,
                                        release_startup_marker=False,
                                    )
                                )

                                assert (
                                    rollback_journal.state
                                    == "rolled_back"
                                )

                                assert marker_path.read_bytes() == marker_before

                                recovery_lock.verify_marked(
                                    recovery_environment,
                                    rollback_journal,
                                )

                                terminal_before = snapshot(crashed_program)

                                terminal_identity = {
                                    str(path.relative_to(crashed_program)): (
                                        path.stat().st_ino,
                                        path.stat().st_mtime_ns,
                                        path.stat().st_ctime_ns,
                                    )
                                    for path in crashed_program.rglob("*")
                                    if path.is_file()
                                }


                        print(
                            "OK: Original recovery reservation closed.",
                            flush=True,
                        )

                        assert marker_path.read_bytes() == marker_before

                        assert read_recovery_journal(
                            crashed_root / "control"
                        ) == rollback_journal

                        with reopen_isolated_update_environment(
                            crashed_root,
                            simulate=True,
                        ) as recovery_environment:

                            with isolated_transaction_reservation(
                                recovery_environment,
                                simulate=True,
                                recovery=True,
                            ) as recovery_lock:

                                recovery_lock.verify_marked(
                                    recovery_environment,
                                    rollback_journal,
                                )

                                assert_locked(
                                    recovery_environment.runtime_root
                                )

                                print(
                                    "OK: Terminal environment reopened.",
                                    flush=True,
                                )

                                print(
                                    "OK: Terminal runtime ownership reacquired.",
                                    flush=True,
                                )

                                terminal_journal = restore_interrupted_release(
                                    recovery_environment,
                                    sandbox / "program",
                                    installed,
                                    available,
                                    child_plan,
                                    child_binding,
                                    child_service,
                                    child_control,
                                    child_reservation,
                                    recovery_lock,
                                    simulate=True,
                                    release_startup_marker=True,
                                )

                                assert terminal_journal == rollback_journal

                                assert snapshot(crashed_program) == terminal_before

                                assert {
                                    str(path.relative_to(crashed_program)): (
                                        path.stat().st_ino,
                                        path.stat().st_mtime_ns,
                                        path.stat().st_ctime_ns,
                                    )
                                    for path in crashed_program.rglob("*")
                                    if path.is_file()
                                } == terminal_identity

                                assert not marker_path.exists()

                                print(
                                    "OK: Terminal rollback reverified without file exchange.",
                                    flush=True,
                                )

                                print(
                                    "OK: Terminal journal unchanged.",
                                    flush=True,
                                )

                                print(
                                    "OK: Verified terminal marker released.",
                                    flush=True,
                                )

                                recovery_lock.verify(recovery_environment)

                                _verify_program_inventory(
                                    crashed_program,
                                    parse_manifest(installed),
                                )

                                assert (
                                    snapshot(crashed_program)
                                    == isolated_program
                                )

                                assert (
                                    not marker_path.exists()
                                )

                                print(
                                    "OK: Crashed installation restored.",
                                    flush=True,
                                )

                                print(
                                    "OK: Persistent rollback completed.",
                                    flush=True,
                                )

                    child_reservation.verify(
                        child_service.runtime_root
                    )

                    assert child_service.catalog() == child_catalog

                print(
                    "OK: Persistent transaction binding verified.",
                    flush=True,
                )

                assert snapshot(crashed_program) != program_before
                assert snapshot(crashed_program) == isolated_program
                assert not marker_path.exists()

                assert read_recovery_journal(
                    crashed_root / "control"
                ) == rollback_journal

                assert rollback_journal.history[-3:] == (
                    "rollback_started",
                    "rollback_verified",
                    "rolled_back",
                )

                assert rollback_journal.production_authorized is False

                print(
                    "OK: Interrupted transaction evidence retained.",
                    flush=True,
                )

                print(
                    "OK: Actual exchange interrupted.",
                    flush=True,
                )

                print(
                    "OK: Persistent update journal retained.",
                    flush=True,
                )

                print(
                    "OK: Startup marker retained.",
                    flush=True,
                )

            finally:
                shutil.rmtree(crashed_root)

        elif fail_exchange:
            with pytest.raises(TransactionFlowError):
                run_isolated_transaction(**arguments)

            assert failures == [True]

            journal = read_recovery_journal(
                environment.control_root
            )

            assert journal.state == "rolled_back"

            assert snapshot(
                environment.program_root
            ) == isolated_program

            _verify_program_inventory(
                environment.program_root,
                parse_manifest(installed),
            )

            assert (
                environment.runtime_root / UPDATE_PENDING
            ).exists()

        else:
            result = run_isolated_transaction(**arguments)

            assert result.backup_reverified is True
            assert result.exchange_verified is True
            assert result.transaction_completed is True
            assert result.startup_marker_retained is False

            assert result.journal.state == "completed"
            assert result.production_authorized is False
            assert result.startup_authorized is False

            _verify_program_inventory(
                environment.program_root,
                parse_manifest(available),
            )

            assert not (
                environment.runtime_root / UPDATE_PENDING
            ).exists()

    assert snapshot(
        service.program_root
    ) == original_program

    assert snapshot(
        service.runtime_root
    ) == original_runtime

    assert service.catalog() == original_catalog

    fixture["reservation"].verify(
        service.runtime_root
    )

    assert_locked(service.runtime_root)


def test_cross_process_backup_recovery(baseline_fixture):
    import json
    import subprocess
    import sys
    import tempfile
    from pathlib import Path

    from installer.restore_journal import (
        inspect_restore_journal,
    )

    from installer.release_manifest import (
        parse_manifest,
    )

    from updater.isolated_release_exchange import (
        _verify_program_inventory,
    )

    fixture = baseline_fixture
    service = fixture["service"]
    record = fixture["binding"].record

    entry = service.verify(record.backup_id)
    catalog = service.catalog()

    def snapshot(root):
        return {
            str(path.relative_to(root)): (
                path.read_bytes(),
                path.stat().st_mode,
            )
            for path in root.rglob("*")
            if path.is_file()
        }

    original_program = snapshot(service.program_root)
    original_runtime = snapshot(service.runtime_root)

    with tempfile.TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as temporary:

        sandbox = Path(temporary).resolve()

        for name in (
            "program",
            "runtime",
            "control",
            "restored-program",
            "restored-runtime",
        ):
            (sandbox / name).mkdir(mode=0o700)

        crash_script = """
import os
import sys
from pathlib import Path

root = Path(sys.argv[1])

(root / "program" / "VERSION").write_bytes(
    b"interrupted update"
)

(root / "runtime" / "settings.json").write_bytes(
    b"interrupted runtime"
)

os._exit(73)
"""

        crashed = subprocess.run(
            [sys.executable, "-c", crash_script, str(sandbox)],
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert crashed.returncode == 73

        assert (
            sandbox / "program" / "VERSION"
        ).read_bytes() == b"interrupted update"

        restore_script = """
import json
import sys
from pathlib import Path

from installer.backup_restore_service import (
    BackupRestoreService,
)

service = BackupRestoreService(
    *(Path(value) for value in sys.argv[1:5])
)

backup_id = sys.argv[5]
sandbox = Path(sys.argv[6])

result = service.restore_isolated(
    backup_id,
    sandbox,
    confirmed=True,
)

print(json.dumps({
    "archive_sha256": result.archive_sha256,
    "manifest_sha256": result.archive_manifest_sha256,
    "preparation_completed": result.preparation_completed,
    "shared_runtime_lock": result.shared_runtime_lock,
    "production_authorized": result.production_authorized,
}))
"""

        recovered = subprocess.run(
            [
                sys.executable,
                "-c",
                restore_script,
                str(service.program_root),
                str(service.runtime_root),
                str(service.control_root),
                str(service.archive_root),
                record.backup_id,
                str(sandbox),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )

        assert recovered.returncode == 0, (
            recovered.stdout + recovered.stderr
        )

        result = json.loads(
            recovered.stdout.strip().splitlines()[-1]
        )

        assert result["archive_sha256"] == entry.sha256

        assert (
            result["manifest_sha256"]
            == entry.manifest_sha256
        )

        assert result["preparation_completed"] is True
        assert result["shared_runtime_lock"] is True
        assert result["production_authorized"] is False

        _verify_program_inventory(
            sandbox / "program",
            parse_manifest(fixture["installed_document"]),
        )

        for relative in (
            "settings.json",
            "patches/custom.patch",
            "profiles/default.json",
            "binaries/oscam",
            "logs/build.log",
        ):
            restored = sandbox / "runtime" / relative
            original = service.runtime_root / relative

            assert restored.read_bytes() == original.read_bytes()

            assert (
                restored.stat().st_mode
                == original.stat().st_mode
            )

        journal = inspect_restore_journal(
            sandbox / "runtime"
        )

        assert journal is not None
        assert journal.state == "committed"

    assert service.verify(record.backup_id) == entry
    assert service.catalog() == catalog

    assert snapshot(service.program_root) == original_program
    assert snapshot(service.runtime_root) == original_runtime

    fixture["reservation"].verify(service.runtime_root)
    assert_locked(service.runtime_root)


@pytest.mark.parametrize(
    "state",
    [
        "prepared",
        "startup_blocked",
        "exchange_started",
        "exchange_verified",
        "recovery_required",
        "rollback_started",
        "rollback_verified",
        "rolled_back",
        "completed",
        "foreign",
    ],
)
def test_interrupted_update_backup_binding(
    baseline_fixture, state
):
    from updater.update_recovery_backup import (
        verify_interrupted_update_backup,
        UpdateRecoveryBackupError,
    )

    from updater.update_recovery_storage import (
        publish_recovery_journal,
        advance_recovery_journal,
        read_recovery_journal,
    )

    fixture = baseline_fixture
    environment = fixture["environment"]
    initial = fixture["initial"]
    service = fixture["service"]

    if state == "foreign":
        initial = replace(
            initial,
            transaction_id="f" * 32,
        )

    journal = publish_recovery_journal(
        environment.control_root,
        initial,
        simulate=True,
    )

    transitions = {
        "prepared": (),
        "startup_blocked": (
            "startup_blocked",
        ),
        "exchange_started": (
            "startup_blocked",
            "exchange_started",
        ),
        "exchange_verified": (
            "startup_blocked",
            "exchange_started",
            "exchange_verified",
        ),
        "completed": (
            "startup_blocked",
            "exchange_started",
            "exchange_verified",
            "completed",
        ),
        "recovery_required": (
            "startup_blocked",
            "exchange_started",
            "recovery_required",
        ),
        "rollback_started": (
            "startup_blocked",
            "exchange_started",
            "recovery_required",
            "rollback_started",
        ),
        "rollback_verified": (
            "startup_blocked",
            "exchange_started",
            "recovery_required",
            "rollback_started",
            "rollback_verified",
        ),
        "rolled_back": (
            "startup_blocked",
            "exchange_started",
            "recovery_required",
            "rollback_started",
            "rollback_verified",
            "rolled_back",
        ),
        "foreign": (
            "startup_blocked",
            "exchange_started",
        ),
    }

    for target in transitions[state]:
        journal = advance_recovery_journal(
            environment.control_root,
            journal,
            target,
            simulate=True,
        )

    arguments = dict(
        control_root=fixture["control_root"],
        transaction_control_root=environment.control_root,
        service=service,
        reservation=fixture["reservation"],
        simulate=True,
    )

    catalog = service.catalog()

    if state in ('prepared', 'completed', 'foreign'):
        with pytest.raises(UpdateRecoveryBackupError):
            verify_interrupted_update_backup(
                **arguments
            )
    else:
        result = verify_interrupted_update_backup(
            **arguments
        )

        assert result.backup_reverified is True
        assert result.runtime_reserved is True
        assert result.production_authorized is False
        assert result.recovery_authorized is False

        assert (
            result.transaction_id
            == initial.transaction_id
        )

        assert result.backup == service.verify(
            fixture["binding"].record.backup_id
        )

    assert read_recovery_journal(
        environment.control_root
    ) == journal

    assert service.catalog() == catalog

    fixture["reservation"].verify(
        service.runtime_root
    )

    assert_locked(service.runtime_root)

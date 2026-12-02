"""Diagnostic probe command integration without execution."""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import os
import sys

import pytest

from installer import process_isolation
from installer import transaction_integration
from installer.process_execution import (
    prepare_isolated_installer_process,
    ProcessExecutionError,
)
from installer.bootstrap_target import (
    validate_bootstrap_targets,
    BootstrapTargetError,
)
from installer.runtime_scheme_probe import (
    prepare_runtime_scheme_probe,
)


@pytest.fixture
def prepared_probe(tmp_path, monkeypatch):
    root = tmp_path / "program"
    environment = root / ".venv"
    version = tuple(sys.version_info[:3])

    site = (
        environment / "lib"
        / f"python{version[0]}.{version[1]}"
        / "site-packages"
    )

    site.mkdir(parents=True)
    (environment / "bin").mkdir()
    (environment / "include").mkdir()

    interpreter = environment / "bin/python"

    bootstrap = SimpleNamespace(
        environment=SimpleNamespace(
            environment_root=environment,
            interpreter=interpreter,
            python_version=version,
        )
    )

    dependency = SimpleNamespace(
        plan=SimpleNamespace(
            interpreter=interpreter,
            installation_command=(
                str(interpreter), "-m", "pip",
                "install",
            ),
            verification_command=(
                str(interpreter), "-m", "pip",
                "check",
            ),
        )
    )

    preflight = SimpleNamespace(
        program_root=root,
        bootstrap=SimpleNamespace(
            command=(
                str(interpreter), "-m", "bootstrap",
            )
        ),
    )

    preparation = object.__new__(
        transaction_integration.VerifiedPreparation
    )

    for name, value in (
        ("bootstrap_session", bootstrap),
        ("dependency_session", dependency),
        ("preflight", preflight),
    ):
        object.__setattr__(
            preparation, name, value
        )

    monkeypatch.setattr(
        transaction_integration,
        "verify_live_preparation",
        lambda candidate: candidate,
    )

    backend_checks = []

    monkeypatch.setattr(
        process_isolation,
        "verify_isolation_backend_identity",
        backend_checks.append,
    )

    @contextmanager
    def pinned(candidate):
        assert candidate is preparation

        descriptors = []

        try:
            for directory in (
                root, environment, site
            ):
                descriptors.append(
                    os.open(
                        directory,
                        os.O_RDONLY
                        | os.O_DIRECTORY
                        | os.O_CLOEXEC,
                    )
                )

            yield (
                ("--unshare-net",),
                tuple(descriptors),
            )

        finally:
            for descriptor in descriptors:
                os.close(descriptor)

    monkeypatch.setattr(
        process_isolation,
        "prepare_pinned_transaction_isolation",
        pinned,
    )

    return SimpleNamespace(
        preparation=preparation,
        environment=environment,
        site=site,
        version=version,
        backend_checks=backend_checks,
    )


@pytest.mark.parametrize(
    "timeout", [1, 30, 300, 1800]
)
def test_exact_probe_command(
    prepared_probe, timeout
):
    item = prepared_probe

    targets = validate_bootstrap_targets(
        item.environment,
        item.version,
    )

    expected = prepare_runtime_scheme_probe(
        targets
    )

    digest = "a" * 64

    with prepare_isolated_installer_process(
        item.preparation,
        phase="runtime_scheme_probe",
        expected_backend_sha256=digest,
        timeout=timeout,
    ) as result:

        command, descriptors, actual_timeout = result

        assert command == (
            "/usr/bin/bwrap",
            "--unshare-net",
            "--",
            *expected,
        )

        assert actual_timeout == timeout
        assert len(descriptors) == 3
        assert len(set(descriptors)) == 3

        for descriptor in descriptors:
            assert not os.get_inheritable(
                descriptor
            )

    assert item.backend_checks == [
        digest, digest
    ]

    for descriptor in descriptors:
        with pytest.raises(OSError):
            os.fstat(descriptor)


def test_nonempty_environment_rejected(
    prepared_probe
):
    item = prepared_probe

    (item.site / "unexpected.py").write_text(
        "# unexpected"
    )

    with pytest.raises(
        BootstrapTargetError,
        match="not empty",
    ):
        with prepare_isolated_installer_process(
            item.preparation,
            phase="runtime_scheme_probe",
            expected_backend_sha256="a" * 64,
        ):
            pytest.fail("Unsafe probe prepared")

    assert item.backend_checks == []


@pytest.mark.parametrize(
    "phase",
    [
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    ],
)
def test_existing_commands_unchanged(
    prepared_probe, phase
):
    item = prepared_probe
    prep = item.preparation

    expected = {
        "offline_bootstrap":
            prep.preflight.bootstrap.command,
        "offline_dependencies":
            prep.dependency_session.plan.installation_command,
        "dependency_check":
            prep.dependency_session.plan.verification_command,
    }[phase]

    with prepare_isolated_installer_process(
        prep,
        phase=phase,
        expected_backend_sha256="a" * 64,
    ) as result:
        assert result[0] == (
            "/usr/bin/bwrap",
            "--unshare-net",
            "--",
            *expected,
        )


@pytest.mark.parametrize(
    "phase",
    [None, "", "probe", "arbitrary_command"],
)
def test_unknown_phase_rejected(
    prepared_probe, phase
):
    with pytest.raises(
        ProcessExecutionError,
        match="Unknown isolated process phase",
    ):
        with prepare_isolated_installer_process(
            prepared_probe.preparation,
            phase=phase,
            expected_backend_sha256="a" * 64,
        ):
            pytest.fail("Unknown phase accepted")

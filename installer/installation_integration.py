"""Persistent orchestration of isolated installation phases."""

from dataclasses import dataclass
from pathlib import Path
import json
import os
import stat
import tempfile

from installer.release_deployment import (
    deploy_isolated_release,
)

from installer.environment_execution import (
    execute_isolated_environment,
)

from installer.release_verification import VerifiedRelease

from installer.foundation import (
    installation_lock,
)


STATE_NAME = "installation-status.json"

STATES = frozenset({
    "preparing",
    "files_deployed",
    "environment_verified",
    "simulation_complete",
    "failed",
})


@dataclass(frozen=True)
class InstallationIntegrationResult:
    program_root: Path
    version: str
    status: str
    completed_phases: tuple
    dependencies_verified: bool = False
    offline_installation_required: bool = True
    simulated: bool = True
    installation_complete: bool = False
    startup_authorized: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _validate_sandbox(sandbox):
    _require(
        isinstance(sandbox, Path)
        and sandbox.is_absolute()
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent
            == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-install-integration-"
        ),
        "Isolated installation sandbox required.",
    )

    info = sandbox.lstat()

    _require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "Private installation sandbox required.",
    )


def _sync(root):
    fd = os.open(
        root,
        os.O_RDONLY | os.O_DIRECTORY
        | os.O_NOFOLLOW | os.O_CLOEXEC,
    )

    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _persist_state(control, version, state):
    _require(state in STATES, "Invalid state.")

    document = {
        "schema": 1,
        "version": version,
        "state": state,
        "simulated": True,
        "startup_authorized": False,
    }

    raw = (
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
        ) + "\n"
    ).encode("ascii")

    fd, name = tempfile.mkstemp(
        prefix=".installation-status-",
        dir=control,
    )

    temporary = Path(name)

    try:
        with os.fdopen(fd, "wb") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())

        os.replace(
            temporary,
            control / STATE_NAME,
        )

        _sync(control)

        _require(
            read_installation_state(control)
            == document,
            "Installation state verification failed.",
        )

    finally:
        temporary.unlink(missing_ok=True)


def read_installation_state(control):
    """Read persisted state without changing it."""

    path = control / STATE_NAME

    try:
        fd = os.open(
            path,
            os.O_RDONLY | os.O_NOFOLLOW
            | os.O_NONBLOCK | os.O_CLOEXEC,
        )

    except FileNotFoundError:
        return None

    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())

        _require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600
            and 0 < info.st_size <= 16384,
            "Unsafe installation status.",
        )

        raw = stream.read(16385)

    document = json.loads(raw.decode("ascii"))

    _require(
        isinstance(document, dict)
        and set(document) == {
            "schema",
            "version",
            "state",
            "simulated",
            "startup_authorized",
        }
        and type(document["schema"]) is int
        and document["schema"] == 1
        and isinstance(document["version"], str)
        and document["state"] in STATES
        and document["simulated"] is True
        and document["startup_authorized"] is False,
        "Invalid installation status.",
    )

    return document


def run_isolated_installation(
    release,
    sandbox,
    *,
    runner,
    confirmed=False,
    progress=None,
):
    """Combine deployment and environment setup in a test fixture."""

    _require(
        confirmed is True,
        "Explicit installation confirmation required.",
    )

    _require(
        isinstance(release, VerifiedRelease),
        "Verified release required.",
    )

    _require(
        callable(runner),
        "Execution runner required.",
    )

    _require(
        progress is None or callable(progress),
        "Invalid progress callback.",
    )

    _validate_sandbox(sandbox)

    control = sandbox / "installation-control"
    runtime = sandbox / "runtime"
    target = sandbox / "speedy_oscam_build"

    for root in (control, runtime):
        info = root.lstat()

        _require(
            root.resolve(strict=True) == root
            and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700,
            "Unsafe installation storage.",
        )

    version = release.expectation.version

    with installation_lock(control):
        _require(
            read_installation_state(control) is None,
            "Previous installation evidence retained.",
        )

        _require(
            not os.path.lexists(target),
            "Installation target already exists.",
        )

        _persist_state(
            control, version, "preparing"
        )

        try:
            deployment = deploy_isolated_release(
                release,
                sandbox,
                confirmed=True,
                progress=progress,
            )

            _require(
                deployment.files_verified
                and deployment.program_root == target
                and deployment.version == version,
                "Release deployment verification failed.",
            )

            _persist_state(
                control, version, "files_deployed"
            )

            environment = execute_isolated_environment(
                sandbox,
                runner=runner,
                confirmed=True,
                progress=progress,
            )

            _require(
                environment.environment_verified
                and environment.simulated is True
                and environment.dependencies_verified is False
                and environment.offline_installation_required is True
                and environment.installation_complete is False
                and environment.production_authorized is False
                and environment.program_root == target,
                "Environment verification failed.",
            )

            _persist_state(
                control, version, "environment_verified"
            )

            _persist_state(
                control, version, "simulation_complete"
            )

        except BaseException:
            _persist_state(
                control, version, "failed"
            )
            raise

        return InstallationIntegrationResult(
            program_root=target,
            version=version,
            status="simulation_complete",
            completed_phases=(
                environment.completed_phases
            ),
        )

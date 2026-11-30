"""Protected lifecycle for application build services."""

from contextlib import contextmanager
from dataclasses import dataclass

from app.core import config
from app.core.runtime_state import RuntimeRecoveryRequired
from app.core.process_recovery import (
    inspect_process_recovery,
)
from app.core.process_release import (
    release_completed_process,
)
from app.core.build_task_registry import BuildTaskRegistry
from app.core.instance_lock import runtime_instance_lock
from app.core.runtime_layout import validate_runtime_layout
from app.core.runtime_state import begin_runtime, complete_runtime
from app.core.runtime_recovery import (
    require_process_evidence_clear,
)

from app.services.build_engine.monitor import BuildLogMonitor
from app.services.build_engine.coordinator import BuildCoordinator
from app.services.build_engine.runner import BuildRunner


@dataclass(frozen=True)
class BuildRuntime:
    monitor: BuildLogMonitor
    coordinator: BuildCoordinator
    runner: BuildRunner
    tasks: BuildTaskRegistry


def shutdown_build_runtime(runner, *, attempts=3):
    """Retry bounded shutdown while runtime ownership is held."""

    if (
        isinstance(attempts, bool)
        or not isinstance(attempts, int)
        or not 1 <= attempts <= 10
    ):
        raise ValueError("Invalid shutdown attempt count.")

    for _ in range(attempts):
        remaining = runner.shutdown()

        if (
            isinstance(remaining, bool)
            or not isinstance(remaining, int)
            or remaining < 0
        ):
            raise RuntimeError(
                "Invalid build runner shutdown result."
            )

        if remaining == 0:
            return

    raise RuntimeError(
        "Build runner shutdown incomplete: "
        f"{remaining} active build(s)."
    )


def shutdown_runtime_tasks(runner, tasks, *, timeout_seconds=5.0):
    """Stop task admission and wait for complete build work."""

    tasks.close_admission()

    shutdown_build_runtime(runner)

    remaining = tasks.wait_until_idle(
        timeout_seconds=timeout_seconds,
    )

    if type(remaining) is not int or remaining < 0:
        raise RuntimeError(
            "Invalid build task shutdown result."
        )

    if remaining:
        raise RuntimeError(
            "Build task shutdown incomplete: "
            f"{remaining} pending or active task(s)."
        )

    snapshot = tasks.snapshot()

    if (
        snapshot.accepting
        or snapshot.reserved
        or snapshot.active
    ):
        raise RuntimeError(
            "Build task registry is not idle."
        )


def release_runtime_processes(root):
    """Release confirmed journals during controlled shutdown.

    Requires the instance lock and completed task shutdown.
    Never call during startup or automatic crash recovery.
    """

    report = inspect_process_recovery(root)

    if (
        report.status == "no_evidence"
        and not report.entries
        and not report.invalid_names
    ):
        return ()

    if (
        report.status != "children_reaped"
        or not report.entries
        or report.invalid_names
    ):
        raise RuntimeRecoveryRequired(
            "Persistent process recovery required: "
            + report.status
        )

    build_ids = tuple(
        entry.build_id for entry in report.entries
    )

    if (
        len(set(build_ids)) != len(build_ids)
        or any(
            entry.status != "child_reaped"
            or entry.descendants_verified is not False
            for entry in report.entries
        )
    ):
        raise RuntimeRecoveryRequired(
            "Inconsistent process completion evidence."
        )

    archives = []

    for build_id in build_ids:
        archives.append(
            release_completed_process(
                root, build_id
            )
        )

    final_report = inspect_process_recovery(root)

    if (
        final_report.status != "no_evidence"
        or final_report.entries
        or final_report.invalid_names
    ):
        raise RuntimeRecoveryRequired(
            "Process journal release incomplete."
        )

    return tuple(archives)


@contextmanager
def managed_build_runtime(
    configuration=None, *, on_stopped=None
):
    """Own runtime data before creating or recovering build sessions."""

    if on_stopped is not None and not callable(on_stopped):
        raise TypeError("Invalid runtime completion callback.")

    if configuration is None:
        configuration = config

    production_layout = _production_runtime_layout(
        configuration
    )

    validate_runtime_layout(configuration)

    if production_layout is not None:
        if production_layout.runtime_root != configuration.DATA_DIR:
            raise ValueError("Production runtime layout mismatch.")

        lock = runtime_instance_lock(
            production_layout.runtime_root,
            create=False,
        )
    else:
        lock = runtime_instance_lock(configuration.DATA_DIR)

    with lock as root:
        validate_runtime_layout(configuration)

        if production_layout is not None:
            _require_managed_runtime_startup(
                production_layout
            )

        require_process_evidence_clear(root)
        begin_runtime(root)
        configuration.ensure_runtime_dirs()

        monitor = BuildLogMonitor(
            log_dir=configuration.LOG_DIR
        )

        coordinator = BuildCoordinator(
            monitor,
            process_root=root,
            supervised=True,
        )

        runtime = BuildRuntime(
            monitor=monitor,
            coordinator=coordinator,
            runner=coordinator.runner,
            tasks=BuildTaskRegistry(),
        )

        try:
            yield runtime
        finally:
            shutdown_runtime_tasks(
                runtime.runner, runtime.tasks
            )
            release_runtime_processes(root)
            require_process_evidence_clear(root)

            if on_stopped is not None:
                on_stopped(runtime)

            complete_runtime(root)

def _production_runtime_layout(configuration):
    """Identify installations requiring persistent production checks."""

    from pathlib import Path

    from app.core.installation_layout import (
        InstallationLayout,
        is_managed_production_installation,
    )

    program = Path(__file__).resolve().parents[2]

    if not is_managed_production_installation(program):
        return None

    return InstallationLayout(
        program,
        configuration.DATA_DIR,
    )


def _require_managed_runtime_startup(layout):
    """Authorize verified local execution under the runtime lock."""

    from app.core.update_guard import (
        require_verified_local_startup,
    )

    require_verified_local_startup(layout)

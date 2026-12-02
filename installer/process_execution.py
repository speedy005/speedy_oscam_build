"""Controlled process execution for installer operations."""

from dataclasses import dataclass
from pathlib import Path
import os
import signal
import subprocess


class ProcessExecutionError(RuntimeError):
    """Installer process failed or could not be controlled."""


@dataclass(frozen=True)
class ProcessExecutionResult:
    returncode: int
    runtime_scheme_evidence: object | None = None
    runtime_scheme_sha256: str | None = None
    isolation_observations: object | None = None
    isolation_observations_sha256: str | None = None


def run_installer_process(
    command,
    *,
    cwd,
    env,
    timeout=300,
):
    """Execute one installer process without a shell."""

    if (
        not isinstance(command, tuple)
        or not command
        or any(
            not isinstance(argument, str)
            or not argument
            or "\x00" in argument
            for argument in command
        )
    ):
        raise ValueError("Invalid process command.")

    executable = Path(command[0])

    if not executable.is_absolute():
        raise ValueError("Absolute executable required.")

    if (
        not isinstance(cwd, Path)
        or not cwd.is_absolute()
        or cwd.resolve() != cwd
        or not cwd.is_dir()
        or cwd == Path("/")
    ):
        raise ValueError("Invalid working directory.")

    if (
        type(timeout) is not int
        or not 1 <= timeout <= 1800
    ):
        raise ValueError("Invalid process timeout.")

    if not isinstance(env, dict):
        raise ValueError("Invalid process environment.")

    allowed = {
        "PATH",
        "LANG",
        "LC_ALL",
        "PYTHONNOUSERSITE",
        "PIP_CONFIG_FILE",
        "PIP_DISABLE_PIP_VERSION_CHECK",
        "PIP_NO_INPUT",
        "PIP_NO_INDEX",
        "PIP_NO_CACHE_DIR",
    }

    if set(env) - allowed:
        raise ValueError("Unexpected environment variable.")

    if any(
        not isinstance(value, str)
        or "\x00" in value
        for value in env.values()
    ):
        raise ValueError("Invalid environment value.")

    required = {
        "PATH": "/usr/bin:/bin",
        "PYTHONNOUSERSITE": "1",
        "PIP_CONFIG_FILE": "/dev/null",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
        "PIP_NO_INDEX": "1",
        "PIP_NO_CACHE_DIR": "1",
    }

    if any(
        env.get(key) != value
        for key, value in required.items()
    ):
        raise ValueError("Unsafe process environment.")

    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=dict(env),
            shell=False,
            stdin=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )

    except OSError as exc:
        raise ProcessExecutionError(
            "Installer process could not be started."
        ) from exc

    try:
        code = process.wait(timeout=timeout)

    except BaseException as exc:
        try:
            os.killpg(process.pid, signal.SIGKILL)

        except ProcessLookupError:
            pass

        process.wait(timeout=10)

        if isinstance(exc, subprocess.TimeoutExpired):
            raise ProcessExecutionError(
                "Installer process timed out."
            ) from exc

        raise

    if type(code) is not int or code != 0:
        raise ProcessExecutionError(
            f"Installer process failed: {code}"
        )

    return ProcessExecutionResult(returncode=code)



from contextlib import contextmanager as _process_contextmanager


@_process_contextmanager
def prepare_isolated_installer_process(
    preparation,
    *,
    phase,
    expected_backend_sha256,
    timeout=300,
    extended_diagnostics=False,
):
    """Prepare one transaction-bound isolated process.

    The yielded command is preparation evidence only.
    No execution or production authorization is granted.
    Descriptors are valid only inside this context.
    """

    from installer import process_isolation as isolation

    from installer.transaction_integration import (
        VerifiedPreparation,
        TransactionIntegrationError,
        verify_live_preparation,
    )

    if type(phase) is not str or phase not in (
        "runtime_scheme_probe",
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    ):
        raise ProcessExecutionError(
            "Unknown isolated process phase."
        )

    if type(timeout) is not int or not 1 <= timeout <= 1800:
        raise ProcessExecutionError(
            "Invalid isolated process timeout."
        )

    if type(preparation) is not VerifiedPreparation:
        raise ProcessExecutionError(
            "Exact verified preparation required."
        )

    if type(extended_diagnostics) is not bool:
        raise ProcessExecutionError(
            "Invalid extended diagnostic selection."
        )

    if extended_diagnostics and phase != "runtime_scheme_probe":
        raise ProcessExecutionError(
            "Extended diagnostics require runtime probe."
        )

    def verify_original():
        try:
            actual = verify_live_preparation(preparation)
        except TransactionIntegrationError as exc:
            raise ProcessExecutionError(
                "Live process preparation unavailable."
            ) from exc

        if actual is not preparation:
            raise ProcessExecutionError(
                "Original live process preparation required."
            )

    def select_command():
        bootstrap = preparation.bootstrap_session
        dependency = preparation.dependency_session

        if bootstrap is None or dependency is None:
            raise ProcessExecutionError(
                "Protected process sessions required."
            )

        environment = bootstrap.environment.environment_root
        interpreter = bootstrap.environment.interpreter

        if (
            environment
            != preparation.preflight.program_root / ".venv"
            or interpreter != environment / "bin" / "python"
            or dependency.plan.interpreter != interpreter
        ):
            raise ProcessExecutionError(
                "Isolated process interpreter mismatch."
            )

        commands = {
            "offline_bootstrap":
                preparation.preflight.bootstrap.command,
            "offline_dependencies":
                dependency.plan.installation_command,
            "dependency_check":
                dependency.plan.verification_command,
        }

        if phase == "runtime_scheme_probe":
            from installer.bootstrap_target import (
                validate_bootstrap_targets,
            )
            from installer.runtime_scheme_probe import (
                prepare_runtime_scheme_probe,
                prepare_extended_runtime_scheme_probe,
            )

            targets = validate_bootstrap_targets(
                environment,
                bootstrap.environment.python_version,
            )

            probe = (
                prepare_extended_runtime_scheme_probe
                if extended_diagnostics
                else prepare_runtime_scheme_probe
            )

            command = probe(
                targets
            )
        else:
            command = commands[phase]

        if (
            type(command) is not tuple
            or not command
            or command[0] != str(interpreter)
            or any(
                type(argument) is not str
                or not argument
                or "\x00" in argument
                for argument in command
            )
        ):
            raise ProcessExecutionError(
                "Invalid isolated process command."
            )

        return command

    verify_original()

    command = select_command()

    isolation.verify_isolation_backend_identity(
        expected_backend_sha256
    )

    with isolation.prepare_pinned_transaction_isolation(
        preparation
    ) as prepared:

        arguments, descriptors = prepared

        if (
            type(arguments) is not tuple
            or not arguments
            or type(descriptors) is not tuple
            or len(descriptors) != 3
            or any(
                type(fd) is not int or fd <= 2
                for fd in descriptors
            )
            or len(set(descriptors)) != 3
        ):
            raise ProcessExecutionError(
                "Invalid isolated process descriptors."
            )

        for fd in descriptors:
            os.fstat(fd)

            if os.get_inheritable(fd):
                raise ProcessExecutionError(
                    "Unexpected inheritable process descriptor."
                )

        verify_original()

        if select_command() != command:
            raise ProcessExecutionError(
                "Isolated process command changed."
            )

        isolation.verify_isolation_backend_identity(
            expected_backend_sha256
        )

        yield (
            (
                "/usr/bin/bwrap",
                *arguments,
                "--",
                *command,
            ),
            descriptors,
            timeout,
        )


def _stop_isolated_installer_process(process):
    """Terminate and reap a process created by the isolated runner."""

    try:
        if process.poll() is None:
            try:
                os.killpg(
                    process.pid,
                    signal.SIGKILL,
                )
            except ProcessLookupError:
                pass

        code = process.wait(timeout=10)

    except Exception as exc:
        raise ProcessExecutionError(
            "Isolated process termination unconfirmed."
        ) from exc

    if type(code) is not int:
        raise ProcessExecutionError(
            "Isolated process termination unconfirmed."
        )

    return code


def run_isolated_installer_process(
    preparation,
    *,
    phase,
    expected_backend_sha256,
    timeout=300,
):
    """Run one protected installer phase.

    Production isolation authorization remains mandatory.
    No fallback to unisolated execution is permitted.
    This runner does not finalize an installation or
    advance persistent transaction state.
    """

    from installer import process_isolation as isolation

    # Production remains fail-closed until the separate
    # authorization and capability integration is complete.
    isolation.require_production_isolation()

    with prepare_isolated_installer_process(
        preparation,
        phase=phase,
        expected_backend_sha256=expected_backend_sha256,
        timeout=timeout,
    ) as prepared:

        command, descriptors, verified_timeout = prepared

        if (
            type(command) is not tuple
            or not command
            or command[0] != "/usr/bin/bwrap"
            or type(descriptors) is not tuple
            or len(descriptors) != 3
            or any(
                type(fd) is not int or fd <= 2
                for fd in descriptors
            )
            or len(set(descriptors)) != 3
            or type(verified_timeout) is not int
            or verified_timeout != timeout
            or not 1 <= verified_timeout <= 1800
        ):
            raise ProcessExecutionError(
                "Invalid protected process handoff."
            )

        for fd in descriptors:
            os.fstat(fd)

            if os.get_inheritable(fd):
                raise ProcessExecutionError(
                    "Unexpected inheritable process descriptor."
                )

        # Do not inherit the host environment, credentials,
        # Python configuration or additional descriptors.
        environment = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C",
            "LC_ALL": "C",
        }

        try:
            process = subprocess.Popen(
                command,
                cwd="/",
                env=environment,
                shell=False,
                stdin=subprocess.DEVNULL,
                close_fds=True,
                pass_fds=descriptors,
                start_new_session=True,
            )

        except OSError as exc:
            raise ProcessExecutionError(
                "Isolated installer process could not be started."
            ) from exc

        try:
            code = process.wait(
                timeout=verified_timeout
            )

        except BaseException as exc:
            try:
                _stop_isolated_installer_process(
                    process
                )

            except BaseException as cleanup_error:
                raise ProcessExecutionError(
                    "Isolated process cleanup failed; "
                    "recovery required."
                ) from cleanup_error

            if isinstance(
                exc,
                subprocess.TimeoutExpired,
            ):
                raise ProcessExecutionError(
                    "Isolated installer process timed out."
                ) from exc

            raise

        if type(code) is not int:
            raise ProcessExecutionError(
                "Invalid isolated process return code."
            )

        if code != 0:
            raise ProcessExecutionError(
                f"Isolated installer process failed: {code}"
            )

        return ProcessExecutionResult(
            returncode=code
        )


def _execute_inside_installer_namespace(command, *, timeout):
    """Reuse the existing supervisor inside the installer PID namespace.

    This internal entry point grants no installation authority.
    It must only run as the dedicated isolated PID 1 process.
    """
    from app.core.process_supervisor_execution import (
        execute_controlled_build,
    )

    if os.getpid() != 1:
        raise ProcessExecutionError(
            "Dedicated installer namespace PID 1 required."
        )

    if type(timeout) is not int or not 1 <= timeout <= 1800:
        raise ProcessExecutionError(
            "Invalid internal installer timeout."
        )

    if (
        type(command) is not tuple
        or not command
        or any(
            type(argument) is not str
            or not argument
            or chr(0) in argument
            for argument in command
        )
        or not Path(command[0]).is_absolute()
    ):
        raise ProcessExecutionError(
            "Invalid internal installer command."
        )

    class InternalControlReader:
        def poll(self):
            return None

    result = execute_controlled_build(
        command,
        supervisor_pid=os.getpid(),
        reader=InternalControlReader(),
        timeout_seconds=timeout,
        grace_seconds=1.0,
        cleanup_seconds=5.0,
        poll_seconds=0.02,
    )

    if (
        result.no_children_remaining is not True
        or result.reaped_children
        or result.stop_reason is not None
    ):
        return 125

    if (
        type(result.returncode) is not int
        or not -64 <= result.returncode <= 255
    ):
        raise ProcessExecutionError(
            "Invalid internal supervisor returncode."
        )

    if result.returncode < 0:
        return 128 + abs(result.returncode)

    return result.returncode


from contextlib import contextmanager as _supervisor_contextmanager


@_supervisor_contextmanager
def _prepare_internal_supervisor_archive():
    """Prepare a sealed local supervisor archive.

    This helper does not grant installation authority.
    The caller must retain the original transaction binding.
    """
    import ast
    import fcntl
    import hashlib
    import io
    import os
    import zipfile
    from pathlib import Path

    source_path = Path(__file__).resolve()
    root = source_path.parent.parent

    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    entries = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_execute_inside_installer_namespace"
    ]

    if len(entries) != 1:
        raise ProcessExecutionError(
            "Invalid internal supervisor entry point."
        )

    entry = ast.get_source_segment(source, entries[0])

    launcher = (
        "import os\n"
        "import sys\n"
        "from pathlib import Path\n"
        "class ProcessExecutionError(RuntimeError):\n"
        "    pass\n\n"
        + entry
        + "\n\n"
        "if os.getpid() != 1:\n"
        "    raise SystemExit(125)\n"
        "if len(sys.argv) < 3:\n"
        "    raise SystemExit(125)\n"
        "timeout = int(sys.argv[1])\n"
        "raise SystemExit("
        "_execute_inside_installer_namespace("
        "tuple(sys.argv[2:]), timeout=timeout))\n"
    )

    compile(launcher, "<internal-supervisor>", "exec")

    archive = io.BytesIO()

    core = root / "app" / "core"

    if not core.is_dir() or core.is_symlink():
        raise ProcessExecutionError(
            "Invalid supervisor source directory."
        )

    total = 0
    count = 0

    with zipfile.ZipFile(
        archive,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as bundle:

        bundle.writestr("__main__.py", launcher)
        bundle.writestr("app/__init__.py", "")
        bundle.writestr("app/core/__init__.py", "")

        # Explicit repository descriptor policy dependencies.
        # Do not expose the complete services package.
        services = root / "app" / "services"
        manager = services / "source_manager"

        for directory in (services, manager):
            if (
                directory.is_symlink()
                or not directory.is_dir()
                or not directory.resolve().is_relative_to(root)
            ):
                raise ProcessExecutionError(
                    "Invalid supervisor dependency directory."
                )

        bundle.writestr("app/services/__init__.py", "")
        bundle.writestr(
            "app/services/source_manager/__init__.py", ""
        )

        repository_dependencies = (
            "nitro_repository_cli_arguments.py",
            "nitro_repository_command_fd.py",
            "nitro_repository_worker.py",
            "nitro_repository_capture.py",
            "nitro_repository_output.py",
        )

        source_files = (
            *(
                path for path in sorted(core.rglob("*.py"))
                if path != core / "__init__.py"
            ),
            *(manager / name for name in repository_dependencies),
        )

        for path in source_files:
            allowed_directory = (
                manager if path.parent == manager else core
            )

            if (
                path.is_symlink()
                or not path.is_file()
                or not path.resolve().is_relative_to(allowed_directory)
            ):
                raise ProcessExecutionError(
                    "Invalid supervisor source file."
                )

            data = path.read_bytes()

            count += 1
            total += len(data)

            if (
                count > 512
                or len(data) > 1024 * 1024
                or total > 8 * 1024 * 1024
            ):
                raise ProcessExecutionError(
                    "Supervisor archive limit exceeded."
                )

            bundle.writestr(
                path.relative_to(root).as_posix(),
                data,
            )

    payload = archive.getvalue()

    digest = hashlib.sha256(payload).hexdigest()

    fd = os.memfd_create(
        "speedy-installer-supervisor",
        os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING,
    )

    try:
        with os.fdopen(os.dup(fd), "wb") as stream:
            stream.write(payload)

        os.lseek(fd, 0, os.SEEK_SET)

        seals = (
            fcntl.F_SEAL_WRITE
            | fcntl.F_SEAL_GROW
            | fcntl.F_SEAL_SHRINK
            | fcntl.F_SEAL_SEAL
        )

        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, seals)

        if fcntl.fcntl(fd, fcntl.F_GET_SEALS) != seals:
            raise ProcessExecutionError(
                "Supervisor archive sealing failed."
            )

        if hashlib.sha256(
            os.pread(fd, len(payload), 0)
        ).hexdigest() != digest:
            raise ProcessExecutionError(
                "Supervisor archive verification failed."
            )

        yield fd, digest

    finally:
        os.close(fd)


@_supervisor_contextmanager
def _prepare_nested_supervisor_handoff(
    command,
    descriptors,
    timeout,
):
    """Extend a prepared isolation handoff without granting authority."""
    import fcntl

    if (
        type(command) is not tuple
        or not command
        or command[0] != "/usr/bin/bwrap"
        or command.count("--") != 1
        or any(
            type(argument) is not str
            or not argument
            or chr(0) in argument
            for argument in command
        )
        or type(descriptors) is not tuple
        or len(descriptors) != 3
        or any(
            type(fd) is not int or fd <= 2
            for fd in descriptors
        )
        or len(set(descriptors)) != 3
        or type(timeout) is not int
        or not 1 <= timeout <= 1800
    ):
        raise ProcessExecutionError(
            "Invalid original supervisor handoff."
        )

    boundary = command.index("--")
    options = command[1:boundary]
    payload = command[boundary + 1:]

    required = (
        "--unshare-user",
        "--unshare-net",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
    )

    if (
        any(options.count(flag) != 1 for flag in required)
        or "--as-pid-1" in options
        or "--ro-bind-data" in options
        or not payload
        or not Path(payload[0]).is_absolute()
    ):
        raise ProcessExecutionError(
            "Invalid original isolation arguments."
        )

    for fd in descriptors:
        os.fstat(fd)

        if os.get_inheritable(fd):
            raise ProcessExecutionError(
                "Unexpected inheritable mount descriptor."
            )

    archive_path = "/tmp/speedy-supervisor.pyz"

    if archive_path in command:
        raise ProcessExecutionError(
            "Supervisor archive path already used."
        )

    with _prepare_internal_supervisor_archive() as evidence:
        fd, digest = evidence

        seals = (
            fcntl.F_SEAL_WRITE
            | fcntl.F_SEAL_GROW
            | fcntl.F_SEAL_SHRINK
            | fcntl.F_SEAL_SEAL
        )

        if (
            fd <= 2
            or fd in descriptors
            or os.get_inheritable(fd)
            or fcntl.fcntl(fd, fcntl.F_GET_SEALS) != seals
        ):
            raise ProcessExecutionError(
                "Invalid supervisor archive descriptor."
            )

        updated = (
            "/usr/bin/bwrap",
            *options,
            "--as-pid-1",
            "--ro-bind-data",
            str(fd),
            archive_path,
            "--",
            "/usr/bin/python3",
            "-B",
            "-I",
            "-S",
            archive_path,
            str(timeout),
            *payload,
        )

        combined = (*descriptors, fd)

        os.lseek(fd, 0, os.SEEK_SET)

        yield updated, combined, timeout, digest

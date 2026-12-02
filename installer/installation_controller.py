"""Independent installation decision controller."""

from dataclasses import dataclass
from pathlib import Path

from app.core.installation_layout import (
    InstallationLayout,
    layout_for_patch_manager,
)

from installer.foundation import (
    inspect_installation,
    installer_control_root,
)


@dataclass(frozen=True)
class InstallationDecision:
    layout: InstallationLayout
    control_root: Path
    status: str
    action: str
    version: str | None
    missing: tuple
    invalid: tuple
    runtime_present: bool
    preserve_runtime: bool = True
    network_performed: bool = False
    installation_performed: bool = False
    startup_performed: bool = False


def plan_installation(
    patch_manager_root,
    *,
    runtime_root=None,
    home=None,
):
    """Inspect and plan without installing or starting anything."""

    if (
        not isinstance(patch_manager_root, Path)
        or not patch_manager_root.is_absolute()
        or patch_manager_root == Path("/")
        or ".." in patch_manager_root.parts
        or patch_manager_root.resolve(strict=True)
            != patch_manager_root
        or not patch_manager_root.is_dir()
    ):
        raise ValueError("Unsafe Patch Manager directory.")

    if runtime_root is not None:
        if (
            not isinstance(runtime_root, Path)
            or not runtime_root.is_absolute()
            or runtime_root == Path("/")
            or ".." in runtime_root.parts
            or runtime_root.resolve() != runtime_root
        ):
            raise ValueError("Unsafe runtime directory.")

        if runtime_root.exists() and not runtime_root.is_dir():
            raise ValueError("Runtime is not a directory.")

    layout = layout_for_patch_manager(
        patch_manager_root,
        runtime_root=runtime_root,
    )

    control = installer_control_root(home)

    for root in (
        layout.program_root,
        layout.runtime_root,
    ):
        if (
            control == root
            or control in root.parents
            or root in control.parents
        ):
            raise ValueError(
                "Installer control overlaps application data."
            )

    if (
        layout.runtime_root == patch_manager_root
        or layout.runtime_root in patch_manager_root.parents
        or patch_manager_root in layout.runtime_root.parents
    ):
        raise ValueError(
            "Runtime overlaps Patch Manager storage."
        )

    if (
        layout.runtime_root.exists()
        and not layout.runtime_root.is_dir()
    ):
        raise ValueError("Runtime is not a directory.")

    inspection = inspect_installation(layout)

    actions = {
        "not_installed": "install",
        "verification_required": "verify",
        "incomplete": "repair_required",
        "unsafe": "blocked",
    }

    status = inspection["status"]

    if status not in actions:
        raise ValueError("Unknown installation status.")

    return InstallationDecision(
        layout=layout,
        control_root=control,
        status=status,
        action=actions[status],
        version=inspection["version"],
        missing=tuple(inspection["missing"]),
        invalid=tuple(inspection["invalid"]),
        runtime_present=layout.runtime_root.is_dir(),
    )


def prepare_local_installation(
    program_root,
    runtime_root,
    control_root,
    *,
    bundle_root=None,
    confirmed=False,
    protected=False,
):
    """Run local preparation without installing packages."""
    from installer.maintenance_integration import (
        prepare_maintenance_installation,
        prepare_protected_local_installation,
    )

    if type(protected) is not bool:
        raise ValueError("Invalid protected preparation option.")

    if confirmed is not True:
        raise ValueError(
            "Explicit preparation confirmation required."
        )

    if bundle_root is None:
        bundle_root = Path(__file__).resolve().parents[1]

    paths = (
        program_root,
        runtime_root,
        control_root,
        bundle_root,
    )

    for path in paths:
        if (
            not isinstance(path, Path)
            or not path.is_absolute()
            or path.resolve(strict=True) != path
            or not path.is_dir()
        ):
            raise ValueError(
                "Existing canonical directory required."
            )

    protected_paths = (
        program_root,
        runtime_root,
        control_root,
    )

    for index, first in enumerate(protected_paths):
        for second in protected_paths[index + 1:]:
            if (
                first == second
                or first in second.parents
                or second in first.parents
            ):
                raise ValueError(
                    "Installation directories overlap."
                )

    transaction = control_root / "transaction"
    bootstrap = control_root / "bootstrap"
    dependencies = control_root / "dependencies"

    for directory in (
        transaction,
        bootstrap,
        dependencies,
    ):
        if (
            directory.is_symlink()
            or not directory.is_dir()
            or directory.resolve(strict=True) != directory
        ):
            raise ValueError(
                "Prepared control directories required."
            )

    if protected:
        context = prepare_protected_local_installation(
            runtime_root,
            program_root,
            bundle_root,
            transaction,
            bootstrap,
            dependencies,
            confirmed=True,
        )
    else:
        context = prepare_maintenance_installation(
            runtime_root,
            program_root,
            None,
            None,
            transaction,
            bootstrap,
            dependencies,
            None,
            operation="install",
            bundle_root=bundle_root,
        )

    with context as maintenance:

        prepared = (
            maintenance if protected
            else maintenance.preparation
        )
        preflight = prepared.preflight

        for field in (
            "shared_environment_verified",
            "dependency_snapshot_verified",
            "combined_destinations_verified",
            "combined_entry_points_verified",
        ):
            if getattr(preflight, field) is not True:
                raise ValueError(
                    "Incomplete local preparation."
                )

        if (
            prepared.preflight_bound is not True
            or prepared.preparation_only is not True
            or prepared.installation_authorized is not False
            or prepared.network_authorized is not False
            or prepared.execution_performed is not False
        ):
            raise ValueError(
                "Unexpected preparation authorization."
            )

        result = {
            "status": "local_preparation_verified",
            "bootstrap_packages": len(
                preflight.bootstrap_packages
            ),
            "dependency_packages": len(
                preflight.dependency_packages
            ),
            "local_preparation_verified": True,
            "preparation_only": True,
            "release_required_for_preparation": False,
            "installation_authorized": False,
            "installation_performed": False,
            "network_performed": False,
            "execution_performed": False,
            "startup_authorized": False,
        }

    return result



def plan_local_installation(
    patch_manager_root,
    *,
    runtime_root=None,
    home=None,
):
    """Resolve local installer destinations without creating them."""

    decision = plan_installation(
        patch_manager_root,
        runtime_root=runtime_root,
        home=home,
    )

    return {
        "status": decision.status,
        "action": decision.action,
        "program_root": str(
            decision.layout.program_root
        ),
        "runtime_root": str(
            decision.layout.runtime_root
        ),
        "control_root": str(
            decision.control_root
        ),
        "preserve_runtime": decision.preserve_runtime,
        "release_required_for_planning": False,
        "installation_performed": False,
        "network_performed": False,
        "startup_performed": False,
    }



def prepare_local_directories(
    patch_manager_root,
    *,
    runtime_root=None,
    home=None,
    confirmed=False,
    reserve_program_destination=False,
):
    """Prepare local directories without installing software."""
    import os
    import stat

    if confirmed is not True:
        raise ValueError(
            "Explicit directory preparation confirmation required."
        )

    if type(reserve_program_destination) is not bool:
        raise ValueError("Invalid destination reservation option.")

    decision = plan_installation(
        patch_manager_root,
        runtime_root=runtime_root,
        home=home,
    )

    if decision.status != "not_installed":
        raise ValueError(
            "Fresh installation layout required."
        )

    program = decision.layout.program_root
    runtime = decision.layout.runtime_root
    control = decision.control_root

    roots = (program, runtime, control)

    for index, first in enumerate(roots):
        for second in roots[index + 1:]:
            if (
                first == second
                or first in second.parents
                or second in first.parents
            ):
                raise ValueError(
                    "Installation directories overlap."
                )

    directories = (
        program,
        runtime,
        control,
        control / "transaction",
        control / "bootstrap",
        control / "dependencies",
    )

    if reserve_program_destination:
        if (
            len(program.parts) < 3
            or program.parts[1] != "home"
        ):
            raise ValueError(
                "Native WSL program destination required."
            )

        parent = program.parent
        info = parent.lstat()

        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700
            or parent.resolve(strict=True) != parent
        ):
            raise ValueError(
                "Private program parent required."
            )

    created = []

    def inspect_directory(path):
        info = path.lstat()

        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or path.resolve(strict=True) != path
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            raise ValueError(
                "Unsafe private directory: " + str(path)
            )

    # Validate existing destinations before changing anything.
    for directory in directories:
        if directory.resolve() != directory:
            raise ValueError("Unsafe directory path.")

        if os.path.lexists(directory):
            inspect_directory(directory)

    if os.path.lexists(program):
        raise ValueError(
            "Existing program directory will not be replaced."
        )

    for directory in directories[3:]:
        if os.path.lexists(directory):
            raise ValueError(
                "Existing transaction evidence will not be replaced."
            )

    try:
        for directory in directories:
            if (
                reserve_program_destination
                and directory == program
            ):
                continue

            missing = []
            current = directory

            while not os.path.lexists(current):
                missing.append(current)
                current = current.parent

            if (
                current.resolve(strict=True) != current
                or not current.is_dir()
            ):
                raise ValueError("Unsafe directory parent.")

            for path in reversed(missing):
                path.mkdir(mode=0o700)
                created.append(path)
                inspect_directory(path)

            inspect_directory(directory)

        if (
            reserve_program_destination
            and os.path.lexists(program)
        ):
            raise ValueError(
                "Reserved program destination became occupied."
            )

    except BaseException:
        for path in reversed(created):
            try:
                path.rmdir()
            except OSError:
                pass
        raise

    return {
        "status": "local_directories_prepared",
        "program_root": str(program),
        "runtime_root": str(runtime),
        "control_root": str(control),
        "created_directories": tuple(
            str(path) for path in created
        ),
        "runtime_preserved": True,
        "installation_performed": False,
        "network_performed": False,
        "startup_performed": False,
    }



def plan_local_python_environment(program_root):
    """Reuse the existing Python environment planner."""
    from installer.python_environment import (
        plan_python_environment,
    )

    plan = plan_python_environment(program_root)

    return {
        "status": "python_environment_planned",
        "program_root": str(plan.program_root),
        "environment_root": str(plan.environment_root),
        "interpreter": str(plan.interpreter),
        "base_python": str(plan.base_python),
        "requirements": str(plan.requirements),
        "create_command": list(plan.create_command),
        "execution_environment": dict(
            plan.execution_environment
        ),
        "creation_required": plan.creation_required,
        "environment_created": False,
        "installation_performed": False,
        "execution_performed": False,
        "network_performed": False,
    }



def prepare_local_program_workflow(
    source,
    expected_manifest,
    patch_manager_root,
    *,
    runtime_root=None,
    home=None,
    confirmed=False,
):
    """Combine verified local deployment and environment planning."""
    import tempfile
    from installer.release_deployment import deploy_local_program

    if confirmed is not True:
        raise ValueError("Explicit workflow confirmation required.")

    requested = plan_local_installation(
        patch_manager_root,
        runtime_root=runtime_root,
        home=home,
    )

    if requested["status"] != "not_installed":
        raise ValueError("Fresh installation layout required.")

    with tempfile.TemporaryDirectory(
        prefix="speedy-program-workflow-",
        dir=Path.home(),
    ) as temporary:
        root = Path(temporary).resolve()
        manager = root / "patch-manager"
        runtime = root / "runtime"
        test_home = root / "home"

        for directory in (manager, runtime, test_home):
            directory.mkdir(mode=0o700)

        program = manager / "speedy_oscam_build"

        deployment = deploy_local_program(
            source,
            program,
            expected_manifest,
            confirmed=True,
        )

        if (
            deployment["files_verified"] is not True
            or deployment["release_required"] is not False
            or deployment["execution_performed"] is not False
        ):
            raise ValueError("Unexpected deployment result.")

        python = plan_local_python_environment(program)

        if (
            python["environment_created"] is not False
            or python["execution_performed"] is not False
        ):
            raise ValueError("Unexpected environment execution.")

        preparation = prepare_local_workflow(
            patch_manager_root,
            runtime_root=runtime_root,
            home=home,
            bundle_root=program,
            confirmed=True,
        )

        if (
            preparation["bootstrap_packages"] != 1
            or preparation["dependency_packages"] != 15
            or preparation["installation_performed"] is not False
        ):
            raise ValueError("Unexpected package preparation.")

    return {
        "status": "local_program_workflow_verified",
        "requested_layout": requested,
        "file_count": deployment["file_count"],
        "program_files_verified": True,
        "python_environment_planned": True,
        "bootstrap_packages": preparation["bootstrap_packages"],
        "dependency_packages": preparation["dependency_packages"],
        "release_required": False,
        "simulated": True,
        "temporary_fixture_removed": True,
        "production_authorized": False,
        "installation_performed": False,
        "environment_created": False,
        "execution_performed": False,
        "network_performed": False,
        "startup_authorized": False,
    }


def prepare_local_workflow(
    patch_manager_root,
    *,
    runtime_root=None,
    home=None,
    bundle_root=None,
    confirmed=False,
):
    """Combine existing local preparation phases in a test fixture."""
    import shutil
    import sys
    import tempfile

    if confirmed is not True:
        raise ValueError(
            "Explicit workflow confirmation required."
        )

    if bundle_root is None:
        bundle_root = Path(__file__).resolve().parents[1]

    if (
        not isinstance(bundle_root, Path)
        or not bundle_root.is_absolute()
        or bundle_root.resolve(strict=True) != bundle_root
        or not bundle_root.is_dir()
    ):
        raise ValueError("Unsafe local bundle directory.")

    requirements = bundle_root / "requirements.txt"

    if requirements.is_symlink() or not requirements.is_file():
        raise ValueError("Local requirements unavailable.")

    requested = plan_local_installation(
        patch_manager_root,
        runtime_root=runtime_root,
        home=home,
    )

    if requested["status"] != "not_installed":
        raise ValueError("Fresh installation layout required.")

    # All writable phases remain confined to a private test fixture.
    # No production destination is created or changed.

    with tempfile.TemporaryDirectory(
        prefix="speedy-local-workflow-",
        dir=Path.home(),
    ) as temporary:

        root = Path(temporary).resolve()
        manager = root / "patch-manager"
        runtime = root / "runtime"
        test_home = root / "home"

        for directory in (manager, runtime, test_home):
            directory.mkdir(mode=0o700)

        directories = prepare_local_directories(
            manager,
            runtime_root=runtime,
            home=test_home,
            confirmed=True,
        )

        program = Path(directories["program_root"])
        control = Path(directories["control_root"])

        shutil.copy2(
            requirements,
            program / "requirements.txt",
        )

        python = plan_local_python_environment(program)

        # Static fixture only: never execute the creation command.
        environment = Path(python["environment_root"])
        binaries = environment / "bin"

        binaries.mkdir(parents=True, mode=0o700)

        version = ".".join(map(str, sys.version_info[:3]))
        short = ".".join(map(str, sys.version_info[:2]))

        (
            environment / "lib"
            / ("python" + short)
            / "site-packages"
        ).mkdir(parents=True, mode=0o700)

        base = Path(python["base_python"])

        (binaries / "python").symlink_to(base)

        (environment / "pyvenv.cfg").write_text(
            "home = " + str(base.parent) + "\n"
            "include-system-site-packages = false\n"
            "version = " + version + "\n"
            "executable = " + str(base) + "\n",
            encoding="utf-8",
        )

        prepared = prepare_local_installation(
            program,
            runtime,
            control,
            bundle_root=bundle_root,
            confirmed=True,
        )

        if prepared["local_preparation_verified"] is not True:
            raise ValueError("Local preparation incomplete.")

        if (
            prepared["bootstrap_packages"] != 1
            or prepared["dependency_packages"] != 15
        ):
            raise ValueError("Unexpected package inventory.")

    return {
        "status": "local_workflow_simulation_complete",
        "requested_layout": requested,
        "completed_phases": (
            "target_planning",
            "isolated_directory_preparation",
            "python_environment_planning",
            "static_environment_fixture",
            "verified_local_package_preparation",
        ),
        "bootstrap_packages": prepared["bootstrap_packages"],
        "dependency_packages": prepared["dependency_packages"],
        "simulated": True,
        "preparation_only": True,
        "temporary_fixture_removed": True,
        "production_destinations_created": False,
        "program_deployment_performed": False,
        "environment_created": False,
        "installation_authorized": False,
        "installation_performed": False,
        "execution_performed": False,
        "network_performed": False,
        "startup_authorized": False,
        "release_required_for_preparation": False,
    }



def prepare_local_environment_command(
    program_root,
    *,
    confirmed=False,
):
    """Validate the local environment creation command without executing it."""
    if confirmed is not True:
        raise ValueError(
            "Explicit environment preparation confirmation required."
        )

    plan = plan_local_python_environment(program_root)

    if (
        plan["environment_created"] is not False
        or plan["execution_performed"] is not False
        or plan["network_performed"] is not False
    ):
        raise ValueError("Unexpected environment execution state.")

    root = Path(program_root)

    if (
        not root.is_absolute()
        or root.resolve(strict=True) != root
        or root.name != "speedy_oscam_build"
        or not root.is_dir()
    ):
        raise ValueError("Invalid local program directory.")

    environment = root / ".venv"

    if environment.exists() or environment.is_symlink():
        raise ValueError("Python environment already exists.")

    command = plan["create_command"]

    from installer.python_environment import (
        _speedy_venv_scm_options,
    )

    if (
        not isinstance(command, list)
        or not command
        or not isinstance(command[0], str)
        or not Path(command[0]).is_absolute()
        or not Path(command[0]).is_file()
    ):
        raise ValueError("Unexpected environment creation command.")

    expected_arguments = [
        "-I", "-m", "venv", "--without-pip",
        *_speedy_venv_scm_options(command[0]),
        str(environment),
    ]

    if command[1:] != expected_arguments:
        raise ValueError("Unexpected environment creation command.")

    base = Path(command[0])

    if (
        not base.is_absolute()
        or not base.is_file()
    ):
        raise ValueError("Invalid base Python interpreter.")

    return {
        "status": "local_environment_command_verified",
        "program_root": str(root),
        "environment_root": str(environment),
        "command": tuple(command),
        "execution_environment": dict(
            plan["execution_environment"]
        ),
        "release_required": False,
        "environment_created": False,
        "execution_performed": False,
        "installation_performed": False,
        "network_performed": False,
        "startup_authorized": False,
    }



def create_local_python_environment(
    program_root,
    *,
    confirmed=False,
):
    """Create a private local Python environment without downloading pip."""
    import os
    import stat
    from installer.process_execution import run_installer_process

    if confirmed is not True:
        raise ValueError(
            "Explicit environment creation confirmation required."
        )

    plan = prepare_local_environment_command(
        program_root,
        confirmed=True,
    )

    root = Path(plan["program_root"])
    environment = Path(plan["environment_root"])

    if os.geteuid() == 0:
        raise ValueError("Root installation is not permitted.")

    before = root.lstat()

    if (
        not stat.S_ISDIR(before.st_mode)
        or before.st_uid != os.geteuid()
        or stat.S_IMODE(before.st_mode) != 0o700
        or root.resolve(strict=True) != root
    ):
        raise ValueError("Private local program directory required.")

    if root.parts[1] != "home":
        raise ValueError("Local WSL home directory required.")

    if os.path.lexists(environment):
        raise ValueError("Python environment already exists.")

    execution_environment = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C",
        "LC_ALL": "C",
        "PYTHONNOUSERSITE": "1",
        "PIP_CONFIG_FILE": "/dev/null",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
        "PIP_NO_INDEX": "1",
        "PIP_NO_CACHE_DIR": "1",
    }

    result = run_installer_process(
        plan["command"],
        cwd=root,
        env=execution_environment,
        timeout=120,
    )

    if type(result.returncode) is not int or result.returncode != 0:
        raise RuntimeError("Python environment creation failed.")

    after = root.lstat()

    if (
        before.st_dev != after.st_dev
        or before.st_ino != after.st_ino
        or before.st_mode != after.st_mode
        or before.st_uid != after.st_uid
    ):
        raise RuntimeError("Program directory changed.")

    if (
        environment.is_symlink()
        or not environment.is_dir()
        or environment.resolve(strict=True) != environment
        or not (environment / "pyvenv.cfg").is_file()
        or not (environment / "bin/python").is_file()
    ):
        raise RuntimeError("Python environment incomplete.")

    return {
        "status": "local_environment_created",
        "program_root": str(root),
        "environment_root": str(environment),
        "environment_created": True,
        "execution_performed": True,
        "release_required": False,
        "installation_performed": False,
        "startup_authorized": False,
        "production_authorized": False,
    }



def _initialize_verified_local_production_binding(
    program, runtime, control, receipt,
):
    """Bind verified local installation without authorizing startup."""

    from app.core.installation_layout import (
        InstallationLayout,
        _trusted_production_home,
        inspect_production_installation_marker,
        initialize_production_control_storage,
        inspect_production_control_storage,
        publish_production_installation_binding,
        inspect_production_installation_binding,
    )
    from installer.foundation import installer_control_root
    from installer.installation_receipt import (
        LOCAL_INTEGRITY_SCHEMA_VERSION,
        read_installation_receipt,
        verify_persistent_installation_integrity,
    )
    from installer.python_environment_verification import (
        verify_python_environment,
    )
    from app.core.instance_lock import runtime_instance_lock
    from app.core.update_guard import (
        _require_production_runtime_clear,
    )

    from updater.update_recovery_storage import (
        publish_local_readiness_state,
        read_production_state,
    )

    if control != installer_control_root(
        _trusted_production_home()
    ):
        raise ValueError("Trusted installer control required.")

    layout = InstallationLayout(program, runtime)

    with runtime_instance_lock(runtime, create=False):
        _require_production_runtime_clear(runtime)

        if (
            receipt.schema != LOCAL_INTEGRITY_SCHEMA_VERSION
            or receipt.program_root != str(program)
            or receipt.evidence_only is not True
            or receipt.startup_authorized is not False
            or receipt.production_authorized is not False
            or receipt.installation_complete is not False
            or read_installation_receipt(control) != receipt
        ):
            raise ValueError("Verified local receipt required.")

        marker = inspect_production_installation_marker(layout)

        environment = verify_python_environment(program)

        verified = verify_persistent_installation_integrity(
            control, receipt, environment
        )

        if (
            verified.expected_files_verified is not True
            or verified.startup_authorized is not False
            or verified.production_authorized is not False
        ):
            raise ValueError("Invalid local integrity evidence.")

        storage = initialize_production_control_storage(
            layout, confirmed=True
        )

        if inspect_production_control_storage(layout) != storage:
            raise RuntimeError("Production control storage changed.")

        binding = publish_production_installation_binding(
            layout, confirmed=True
        )

        if inspect_production_installation_binding(layout) != binding:
            raise RuntimeError("Production binding changed.")

        if inspect_production_installation_marker(layout) != marker:
            raise RuntimeError("Installation marker changed.")

        if read_installation_receipt(control) != receipt:
            raise RuntimeError("Installation receipt changed.")

        if verify_persistent_installation_integrity(
            control, receipt, environment
        ) != verified:
            raise RuntimeError("Installation integrity changed.")

        _require_production_runtime_clear(runtime)

        readiness = publish_local_readiness_state(
            layout,
            control,
            receipt,
            confirmed=True,
        )

        if (
            type(readiness) is not dict
            or readiness.get("schema") != 2
            or readiness.get("state") != "ready"
            or readiness.get("revision") != 1
            or readiness.get("transaction_id") is not None
            or readiness.get("installation_id")
                != layout.installation_id
            or readiness.get("evidence_sha256")
                != receipt.integrity_sha256
            or readiness.get("production_authorized")
                is not False
        ):
            raise RuntimeError(
                "Invalid persistent local readiness."
            )

        if read_production_state(layout) != readiness:
            raise RuntimeError(
                "Persistent local readiness changed."
            )

        if inspect_production_installation_binding(
            layout
        ) != binding:
            raise RuntimeError(
                "Production binding changed after readiness."
            )

        if inspect_production_installation_marker(
            layout
        ) != marker:
            raise RuntimeError(
                "Installation marker changed after readiness."
            )

        if read_installation_receipt(control) != receipt:
            raise RuntimeError(
                "Installation receipt changed after readiness."
            )

        _require_production_runtime_clear(runtime)

        return binding


def execute_local_package_installation(
    program_root,
    runtime_root,
    control_root,
    *,
    bundle_root=None,
    expected_manifest=None,
    expected_backend_sha256,
    confirmed=False,
    timeout=300,
    runtime_diagnostics=False,
):
    """Connect local package preparation to protected execution."""
    from installer.maintenance_integration import (
        prepare_protected_local_installation,
    )
    from installer.execution_integration import (
        execute_verified_installation,
        verify_local_execution_prerequisites,
        _require_local_completion_evidence,
    )
    from installer.installation_preflight import (
        _bootstrap_wheels,
        _verify_dependency_snapshot,
    )
    from installer.process_isolation import (
        verify_isolation_backend_identity,
    )

    if confirmed is not True:
        raise ValueError(
            "Explicit local installation confirmation required."
        )

    if type(timeout) is not int or not 1 <= timeout <= 1800:
        raise ValueError("Invalid installation timeout.")

    if type(runtime_diagnostics) is not bool:
        raise ValueError("Invalid runtime diagnostics option.")

    program = Path(program_root)
    runtime = Path(runtime_root)
    control = Path(control_root)

    bundle = (
        Path(__file__).resolve().parents[1]
        if bundle_root is None
        else Path(bundle_root)
    )

    for root in (program, runtime, control, bundle):
        if (
            not root.is_absolute()
            or root == Path("/")
            or root.resolve(strict=True) != root
            or not root.is_dir()
        ):
            raise ValueError("Invalid installation directory.")

    from installer.release_manifest import (
        validate_manifest,
        verify_local_installed_program,
    )
    from app.core.version import APP_VERSION

    if expected_manifest is None:
        raise ValueError("Original program manifest required.")

    manifest = validate_manifest(expected_manifest)

    if manifest.version != APP_VERSION:
        raise ValueError("Program manifest version mismatch.")

    verify_local_installed_program(program, manifest)

    roots = (program, runtime, control)

    for index, first in enumerate(roots):
        for second in roots[index + 1:]:
            if (
                first == second
                or first in second.parents
                or second in first.parents
            ):
                raise ValueError("Installation directories overlap.")

    transaction = control / "transaction"
    bootstrap = control / "bootstrap"
    dependencies = control / "dependencies"

    for root in (transaction, bootstrap, dependencies):
        if (
            root.resolve(strict=True) != root
            or not root.is_dir()
        ):
            raise ValueError("Invalid installation control directory.")

    verify_isolation_backend_identity(
        expected_backend_sha256
    )

    with prepare_protected_local_installation(
        runtime,
        program,
        bundle,
        transaction,
        bootstrap,
        dependencies,
        confirmed=True,
    ) as preparation:

        preflight = preparation.preflight
        bootstrap_session = preparation.bootstrap_session
        dependency_session = preparation.dependency_session

        verify_local_execution_prerequisites(
            preparation,
            preflight,
            expected_backend_sha256=expected_backend_sha256,
            confirmed=True,
        )

        bootstrap_wheels = _bootstrap_wheels(
            preflight.bootstrap,
            bootstrap_session,
        )

        verified_dependencies = _verify_dependency_snapshot(
            dependency_session
        )

        dependency_wheels = tuple(
            (
                dependency_session.wheel_root / wheel.filename,
                wheel,
            )
            for wheel in verified_dependencies.storage.wheels
        )

        wheels = (
            *bootstrap_wheels,
            *dependency_wheels,
        )

        if len(wheels) != 16:
            raise ValueError("Incomplete local package inventory.")

        if runtime_diagnostics:
            from installer.process_supervisor_execution import (
                run_supervised_installer_process,
            )

            diagnostic_result = run_supervised_installer_process(
                preparation,
                phase="runtime_scheme_probe",
                expected_backend_sha256=expected_backend_sha256,
                timeout=timeout,
            )

            if diagnostic_result is None:
                raise RuntimeError(
                    "Missing runtime diagnostic result."
                )

            verify_local_execution_prerequisites(
                preparation,
                preflight,
                expected_backend_sha256=expected_backend_sha256,
                confirmed=True,
            )

        result = execute_verified_installation(
            preflight,
            bootstrap_session,
            dependency_session,
            wheels,
            confirmed=True,
            timeout=timeout,
            live_preparation=preparation,
            local_backend_sha256=expected_backend_sha256,
        )

        completion = _require_local_completion_evidence(
            preparation,
            result,
            confirmed=True,
        )

        if completion is not result.postcheck:
            raise RuntimeError(
                "Original local completion evidence required."
            )

    from app.core.version import APP_VERSION
    from installer.installation_receipt import (
        publish_postcheck_receipt,
    )

    receipt = publish_postcheck_receipt(
        control,
        completion,
        version=APP_VERSION,
        local_installation=True,
        expected_manifest=manifest,
        confirmed=True,
    )

    _initialize_verified_local_production_binding(
        program, runtime, control, receipt
    )

    return result



def execute_local_installation_workflow(
    source,
    expected_manifest,
    native_installation_parent,
    *,
    expected_backend_sha256,
    runtime_root=None,
    confirmed=False,
):
    """Connect the existing independent local installation phases."""
    import os
    import re
    import stat

    from installer.release_deployment import deploy_local_program
    from installer.release_manifest import (
        validate_manifest,
        verify_manifest,
    )
    from installer.process_isolation import (
        verify_isolation_backend_identity,
    )

    if confirmed is not True:
        raise ValueError("Explicit installation confirmation required.")

    if os.geteuid() == 0:
        raise ValueError("Root installation is not permitted.")

    if (
        not isinstance(expected_backend_sha256, str)
        or re.fullmatch(
            r"[0-9a-f]{64}",
            expected_backend_sha256,
        ) is None
    ):
        raise ValueError("Invalid backend SHA256.")

    for directory in (source, native_installation_parent):
        if (
            not isinstance(directory, Path)
            or not directory.is_absolute()
            or directory.resolve(strict=True) != directory
            or not directory.is_dir()
        ):
            raise ValueError("Canonical directory required.")

    parent = native_installation_parent

    if (
        len(parent.parts) < 3
        or parent.parts[1] != "home"
    ):
        raise ValueError("Native WSL installation required.")

    info = parent.lstat()

    if (
        info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("Private installation parent required.")

    decision = plan_installation(
        parent,
        runtime_root=runtime_root,
    )

    if decision.status != "not_installed":
        raise ValueError("Fresh installation required.")

    program = decision.layout.program_root
    runtime = decision.layout.runtime_root
    control = decision.control_root

    for target in (program, runtime, control):
        if (
            source == target
            or source in target.parents
            or target in source.parents
        ):
            raise ValueError("Source and destination overlap.")

    manifest = validate_manifest(expected_manifest)
    verify_manifest(source, manifest)

    verify_isolation_backend_identity(
        expected_backend_sha256
    )

    directories = prepare_local_directories(
        parent,
        runtime_root=runtime_root,
        confirmed=True,
        reserve_program_destination=True,
    )

    if (
        directories["status"] != "local_directories_prepared"
        or directories["program_root"] != str(program)
        or directories["runtime_root"] != str(runtime)
        or directories["control_root"] != str(control)
    ):
        raise RuntimeError("Installation layout changed.")

    deployment = deploy_local_program(
        source,
        program,
        manifest,
        confirmed=True,
    )

    if (
        deployment["status"] != "local_program_deployed"
        or deployment["program_root"] != str(program)
        or deployment["files_verified"] is not True
        or deployment["release_required"] is not False
    ):
        raise RuntimeError("Local deployment verification failed.")

    # Publish the installer-owned marker before environment setup.
    from app.core.installation_layout import (
        publish_production_installation_marker,
        inspect_production_installation_marker,
    )

    from app.core.instance_lock import runtime_instance_lock
    from app.core.update_guard import (
        _require_production_runtime_clear,
    )

    layout = InstallationLayout(program, runtime)

    with runtime_instance_lock(runtime, create=True):
        _require_production_runtime_clear(runtime)

        verify_manifest(program, manifest)

        marker = publish_production_installation_marker(
            layout,
            confirmed=True,
        )

        if inspect_production_installation_marker(layout) != marker:
            raise RuntimeError(
                "Installation marker verification failed."
            )

        _require_production_runtime_clear(runtime)

    environment = create_local_python_environment(
        program,
        confirmed=True,
    )

    if (
        environment["status"] != "local_environment_created"
        or environment["program_root"] != str(program)
        or environment["environment_created"] is not True
    ):
        raise RuntimeError("Python environment creation failed.")

    result = execute_local_package_installation(
        program,
        runtime,
        control,
        bundle_root=program,
        expected_manifest=manifest,
        expected_backend_sha256=expected_backend_sha256,
        confirmed=True,
    )

    if result is None:
        raise RuntimeError("Missing local installation evidence.")

    return result


def _read_local_installation_manifest(path):
    """Read the original local manifest without following file links."""
    import os
    import stat

    from installer.release_manifest import parse_manifest

    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or path.resolve(strict=True) != path
    ):
        raise ValueError("Canonical manifest path required.")

    descriptor = os.open(
        path,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
    )

    def identity(info):
        return (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
            info.st_nlink,
        )

    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or not 0 < before.st_size <= 16 * 1024 * 1024
        ):
            raise ValueError("Invalid local manifest file.")

        payload = stream.read(16 * 1024 * 1024 + 1)
        after = os.fstat(stream.fileno())

        if (
            len(payload) != before.st_size
            or identity(before) != identity(after)
            or identity(after) != identity(path.lstat())
            or path.resolve(strict=True) != path
        ):
            raise ValueError("Manifest changed during reading.")

    return parse_manifest(payload)


def execute_github_installation_workflow(
    download_control_root,
    native_installation_parent,
    *,
    expected_backend_sha256=None,
    expected_version=None,
    expected_commit=None,
    runtime_root=None,
    progress=None,
    confirmed=False,
):
    """Install a verified signed GitHub release."""
    import os
    import stat

    from installer.secure_release import (
        SecureRelease,
        prepare_secure_release,
    )
    from installer.signed_release import (
        verify_authenticated_release_inventory,
    )
    from installer.release_manifest import verify_manifest
    from installer.process_isolation import (
        verify_isolation_backend_identity,
    )
    from installer.authenticated_backend_policy import (
        authenticate_backend_policy,
        read_backend_policy_file,
    )
    from installer.backend_trust_policy import (
        validate_backend_digest,
        inspect_backend_policy_match,
    )

    if confirmed is not True:
        raise ValueError("Explicit installation confirmation required.")

    if os.geteuid() == 0:
        raise ValueError("Root installation is not permitted.")

    if expected_backend_sha256 is not None:
        validate_backend_digest(expected_backend_sha256)

    if progress is not None and not callable(progress):
        raise ValueError("Invalid progress callback.")

    for directory in (
        download_control_root,
        native_installation_parent,
    ):
        if (
            not isinstance(directory, Path)
            or not directory.is_absolute()
            or directory.resolve(strict=True) != directory
            or not directory.is_dir()
            or len(directory.parts) < 3
            or directory.parts[1] != "home"
        ):
            raise ValueError("Private native directory required.")

        info = directory.lstat()

        if (
            info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            raise ValueError("Unsafe private directory.")

    if (
        download_control_root == native_installation_parent
        or download_control_root in native_installation_parent.parents
        or native_installation_parent in download_control_root.parents
    ):
        raise ValueError("Download and installation paths overlap.")

    decision = plan_installation(
        native_installation_parent,
        runtime_root=runtime_root,
    )

    if decision.status != "not_installed":
        raise ValueError("Fresh installation required.")

    if expected_backend_sha256 is not None:
        verify_isolation_backend_identity(
            expected_backend_sha256
        )

    with prepare_secure_release(
        download_control_root,
        expected_version=expected_version,
        expected_commit=expected_commit,
        progress=progress,
    ) as secure:

        if (
            type(secure) is not SecureRelease
            or secure.installation_authorized is not False
        ):
            raise ValueError("Invalid secure release evidence.")

        manifest = verify_authenticated_release_inventory(
            secure.signed
        )

        source = secure.signed.prepared.verified.root

        verify_manifest(source, manifest)

        policy_raw = read_backend_policy_file(source)

        trusted_digests = authenticate_backend_policy(
            secure.signed,
            policy_raw,
        )

        authenticated_digest = inspect_backend_policy_match(
            trusted_digests
        )

        if (
            expected_backend_sha256 is not None
            and expected_backend_sha256 != authenticated_digest
        ):
            raise ValueError(
                "Backend digest conflicts with signed policy."
            )

        verify_isolation_backend_identity(
            authenticated_digest
        )

        if read_backend_policy_file(source) != policy_raw:
            raise ValueError("Backend policy changed.")

        verify_manifest(source, manifest)

        result = execute_local_installation_workflow(
            source,
            manifest,
            native_installation_parent,
            expected_backend_sha256=authenticated_digest,
            runtime_root=runtime_root,
            confirmed=True,
        )

        if result is None:
            raise RuntimeError("Missing installation result.")

        return result


def main(argv=None):
    """Standalone local and GitHub installer entry point."""
    import argparse
    import json

    parser = argparse.ArgumentParser(
        description="Speedy OSCam Build installer",
        allow_abbrev=False,
    )

    parser.add_argument(
        "--prepare-local",
        action="store_true",
    )

    parser.add_argument(
        "--plan-local",
        action="store_true",
    )

    parser.add_argument(
        "--prepare-directories",
        action="store_true",
    )

    parser.add_argument(
        "--simulate-local",
        action="store_true",
        help="Run the complete local preparation simulation.",
    )

    parser.add_argument(
        "--patch-manager-root",
        type=Path,
    )

    parser.add_argument(
        "--program-root",
        type=Path,
    )

    parser.add_argument(
        "--runtime-root",
        type=Path,
    )

    parser.add_argument(
        "--control-root",
        type=Path,
    )

    parser.add_argument(
        "--confirm-preparation",
        action="store_true",
    )

    parser.add_argument(
        "--install-local",
        action="store_true",
        help="Execute the protected local package installation.",
    )

    parser.add_argument(
        "--confirm-installation",
        action="store_true",
    )

    parser.add_argument(
        "--expected-backend-sha256",
    )

    parser.add_argument(
        "--install-workflow",
        action="store_true",
    )

    parser.add_argument(
        "--local-source",
        type=Path,
    )

    parser.add_argument(
        "--local-manifest",
        type=Path,
    )

    parser.add_argument(
        "--native-installation-parent",
        type=Path,
    )

    parser.add_argument(
        "--install-github",
        action="store_true",
        help="Install an authenticated GitHub release.",
    )

    parser.add_argument(
        "--download-control-root",
        type=Path,
    )

    parser.add_argument(
        "--expected-version",
    )

    parser.add_argument(
        "--expected-commit",
    )

    args = parser.parse_args(argv)

    if sum((
        args.plan_local,
        args.prepare_local,
        args.prepare_directories,
        args.simulate_local,
        args.install_local,
        args.install_workflow,
        args.install_github,
    )) != 1:
        parser.error(
            "Select exactly one installer mode."
        )

    if args.install_github:
        from installer.backend_trust_policy import (
            validate_backend_digest,
        )

        if not args.confirm_installation:
            parser.error(
                "--confirm-installation is required."
            )

        if (
            args.confirm_preparation
            or args.patch_manager_root is not None
            or args.program_root is not None
            or args.control_root is not None
            or args.local_source is not None
            or args.local_manifest is not None
        ):
            parser.error(
                "Conflicting GitHub installation arguments."
            )

        if (
            args.download_control_root is None
            or args.native_installation_parent is None
        ):
            parser.error(
                "Download control root and native parent required."
            )

        try:
            if args.expected_backend_sha256 is not None:
                validate_backend_digest(
                    args.expected_backend_sha256
                )

            result = execute_github_installation_workflow(
                args.download_control_root,
                args.native_installation_parent,
                expected_backend_sha256=(
                    args.expected_backend_sha256
                ),
                expected_version=args.expected_version,
                expected_commit=args.expected_commit,
                runtime_root=args.runtime_root,
                confirmed=True,
            )

            if result is None:
                raise RuntimeError(
                    "Missing installation result."
                )

        except (OSError, ValueError, RuntimeError) as exc:
            parser.exit(
                1,
                "GitHub installation refused: "
                + str(exc) + "\n",
            )

        print(json.dumps({
            "status": "github_workflow_completed",
            "startup_authorized": False,
            "production_authorized": False,
        }, sort_keys=True))

        return 0

    if any(
        value is not None for value in (
            args.download_control_root,
            args.expected_version,
            args.expected_commit,
        )
    ):
        parser.error(
            "GitHub arguments require --install-github."
        )

    if args.install_workflow:
        import re
        import os
        import stat

        if not args.confirm_installation:
            parser.error(
                "--confirm-installation is required."
            )

        if (
            args.confirm_preparation
            or args.patch_manager_root is not None
            or args.program_root is not None
            or args.control_root is not None
        ):
            parser.error(
                "Conflicting installation arguments."
            )

        if any(
            value is None for value in (
                args.local_source,
                args.local_manifest,
                args.native_installation_parent,
            )
        ):
            parser.error(
                "Local source, manifest and native parent required."
            )

        if (
            args.expected_backend_sha256 is None
            or re.fullmatch(
                r"[0-9a-f]{64}",
                args.expected_backend_sha256,
            ) is None
        ):
            parser.error(
                "Valid backend SHA256 required."
            )

        try:
            manifest = _read_local_installation_manifest(
                args.local_manifest
            )

            result = execute_local_installation_workflow(
                args.local_source,
                manifest,
                args.native_installation_parent,
                expected_backend_sha256=(
                    args.expected_backend_sha256
                ),
                runtime_root=args.runtime_root,
                confirmed=True,
            )

            if result is None:
                raise RuntimeError(
                    "Missing installation result."
                )

        except (OSError, ValueError, RuntimeError) as exc:
            parser.exit(
                1,
                "Local workflow refused: "
                + str(exc) + "\n",
            )

        print(json.dumps({
            "status": "local_evidence_published",
            "startup_authorized": False,
            "production_authorized": False,
        }, sort_keys=True))

        return 0

    if any(
        value is not None for value in (
            args.local_source,
            args.native_installation_parent,
        )
    ) or (
        args.local_manifest is not None
        and not args.install_local
    ):
        parser.error(
            "Workflow arguments require --install-workflow."
        )

    if args.install_local:
        import re

        if (
            args.patch_manager_root is not None
            or args.confirm_preparation
        ):
            parser.error(
                "Invalid local installation arguments."
            )

        if not args.confirm_installation:
            parser.error(
                "--confirm-installation is required"
            )

        if any(
            value is None for value in (
                args.program_root,
                args.runtime_root,
                args.control_root,
            )
        ):
            parser.error(
                "Program, runtime and control roots are required."
            )

        if (
            args.expected_backend_sha256 is None
            or re.fullmatch(
                r"[0-9a-f]{64}",
                args.expected_backend_sha256,
            ) is None
        ):
            parser.error(
                "Valid backend SHA256 is required."
            )

        if args.local_manifest is None:
            parser.error(
                "--local-manifest is required for --install-local."
            )

        try:
            manifest = _read_local_installation_manifest(
                args.local_manifest
            )

            result = execute_local_package_installation(
                args.program_root,
                args.runtime_root,
                args.control_root,
                expected_manifest=manifest,
                expected_backend_sha256=(
                    args.expected_backend_sha256
                ),
                confirmed=True,
            )

            if result is None:
                raise RuntimeError(
                    "Missing installation result."
                )

        except (OSError, ValueError, RuntimeError) as exc:
            parser.exit(
                1,
                "Local installation refused: "
                + str(exc) + "\\n",
            )

        print(json.dumps({
            "status": "local_evidence_published",
            "startup_authorized": False,
            "production_authorized": False,
        }, sort_keys=True))

        return 0

    if (
        args.confirm_installation
        or args.expected_backend_sha256 is not None
    ):
        parser.error(
            "Installation arguments require --install-local."
        )

    if args.simulate_local:
        if args.patch_manager_root is None:
            parser.error(
                "--patch-manager-root is required"
            )

        if not args.confirm_preparation:
            parser.error(
                "--confirm-preparation is required"
            )

        if (
            args.program_root is not None
            or args.control_root is not None
        ):
            parser.error(
                "Manual program and control roots not allowed."
            )

        try:
            result = prepare_local_workflow(
                args.patch_manager_root,
                runtime_root=args.runtime_root,
                confirmed=True,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            parser.exit(
                1,
                "Local simulation refused: " + str(exc) + "\n",
            )

        print(json.dumps(result, indent=2, sort_keys=True))
        return 0

    if args.prepare_directories:
        if args.patch_manager_root is None:
            parser.error(
                "--patch-manager-root is required"
            )

        if not args.confirm_preparation:
            parser.error(
                "--confirm-preparation is required"
            )

        if (
            args.program_root is not None
            or args.control_root is not None
        ):
            parser.error(
                "Manual program and control roots not allowed."
            )

        try:
            result = prepare_local_directories(
                args.patch_manager_root,
                runtime_root=args.runtime_root,
                confirmed=True,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            parser.exit(
                1,
                "Directory preparation refused: " + str(exc) + "\n",
            )

        print(json.dumps(result, indent=2, sort_keys=True))
        return 0

    if args.plan_local:
        if args.patch_manager_root is None:
            parser.error(
                "--patch-manager-root is required"
            )

        if (
            args.program_root is not None
            or args.control_root is not None
            or args.confirm_preparation
        ):
            parser.error(
                "Preparation arguments not allowed in planning mode."
            )

        try:
            result = plan_local_installation(
                args.patch_manager_root,
                runtime_root=args.runtime_root,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            parser.exit(
                1,
                "Local planning refused: " + str(exc) + "\n",
            )

        print(json.dumps(result, indent=2, sort_keys=True))
        return 0

    if args.patch_manager_root is not None:
        parser.error(
            "Patch Manager root belongs to planning mode."
        )

    if any(
        value is None for value in (
            args.program_root,
            args.runtime_root,
            args.control_root,
        )
    ):
        parser.error(
            "Program, runtime and control roots are required."
        )

    if not args.confirm_preparation:
        parser.error(
            "--confirm-preparation is required"
        )

    try:
        result = prepare_local_installation(
            args.program_root,
            args.runtime_root,
            args.control_root,
            confirmed=True,
            protected=True,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(
            1,
            "Local preparation refused: " + str(exc) + "\n",
        )

    print(json.dumps(result, indent=2, sort_keys=True))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

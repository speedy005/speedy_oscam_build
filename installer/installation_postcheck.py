"""Combined read-only installation integrity verification."""

from dataclasses import dataclass
from pathlib import Path

from installer.installation_preflight import (
    InstallationPreflight,
)

from installer.installed_packages import (
    InstalledPackageComparison,
    verify_installed_inventory,
)

from installer.installed_file_integrity import (
    InstalledFileVerification,
    ExpectedInstalledFile,
    expected_files_from_wheel,
    verify_installed_files,
    MAX_FILES,
)

class InstallationPostcheckError(ValueError):
    """Incomplete or inconsistent installation evidence."""


@dataclass(frozen=True)
class InstallationPostcheck:
    program_root: Path
    environment_root: Path
    dependency_lock_sha256: str
    packages: InstalledPackageComparison
    files: InstalledFileVerification
    package_inventory_verified: bool = True
    unchanged_wheel_files_verified: bool = True
    site_packages_paths_verified: bool = True
    complete_inventory_verified: bool = False
    generated_scripts_verified: bool = False
    execution_verified: bool = False
    release_authentication_verified: bool = False
    installation_complete: bool = False
    startup_authorized: bool = False
    production_authorized: bool = False
    expected_files: tuple[ExpectedInstalledFile, ...] = ()
    generated_script_records: tuple = ()
    environment_path_inventory: tuple = ()


def verify_installation_postcheck(
    preflight,
    wheels,
):
    """Verify installed package metadata and unchanged wheel files.

    This is not a production authorization or execution receipt.
    """

    if not isinstance(preflight, InstallationPreflight):
        raise InstallationPostcheckError(
            "Verified installation preflight required."
        )

    for field in (
        "shared_environment_verified",
        "dependency_snapshot_verified",
        "combined_destinations_verified",
        "combined_entry_points_verified",
    ):
        if getattr(preflight, field) is not True:
            raise InstallationPostcheckError(
                "Incomplete installation preflight."
            )

    if (
        not isinstance(wheels, tuple)
        or not wheels
        or len(wheels) > 512
    ):
        raise InstallationPostcheckError(
            "Invalid wheel collection."
        )

    inventory = preflight.inventory
    targets = preflight.bootstrap.targets
    root = targets.environment_root

    if (
        not isinstance(root, Path)
        or root != preflight.program_root / ".venv"
        or root.resolve() != root
        or not root.is_dir()
    ):
        raise InstallationPostcheckError(
            "Installation environment mismatch."
        )

    expected_identities = {
        (item.filename, item.sha256)
        for item in inventory.wheels
    }

    actual_identities = set()

    from installer.wheel_storage import VerifiedWheel

    for pair in wheels:
        if (
            not isinstance(pair, tuple)
            or len(pair) != 2
            or not isinstance(pair[0], Path)
            or not isinstance(pair[1], VerifiedWheel)
        ):
            raise InstallationPostcheckError(
                "Invalid wheel specification."
            )

        path, wheel = pair

        identity = (wheel.filename, wheel.sha256)

        if identity in actual_identities:
            raise InstallationPostcheckError(
                "Duplicate wheel identity."
            )

        actual_identities.add(identity)

    if (
        actual_identities != expected_identities
        or len(wheels) != len(inventory.wheels)
    ):
        raise InstallationPostcheckError(
            "Wheel collection mismatch."
        )

    expected_packages = tuple(
        (item.package, item.version)
        for item in inventory.wheels
    )

    expected_files = []

    for path, wheel in wheels:
        expected_files.extend(
            expected_files_from_wheel(
                root,
                path,
                wheel,
                inventory,
            )
        )

        if len(expected_files) > MAX_FILES:
            raise InstallationPostcheckError(
                "Combined file limit exceeded."
            )

    expected_files = tuple(
        sorted(
            expected_files,
            key=lambda item: item.relative_path,
        )
    )

    observed_paths = verify_site_packages_inventory(
        preflight
    )

    packages = verify_installed_inventory(
        expected_packages,
        targets.purelib,
    )

    files = verify_installed_files(
        root,
        expected_files,
    )

    if verify_installed_inventory(
        expected_packages,
        targets.purelib,
    ) != packages:
        raise InstallationPostcheckError(
            "Installed package inventory changed."
        )

    if verify_site_packages_inventory(
        preflight
    ) != observed_paths:
        raise InstallationPostcheckError(
            "Installed path inventory changed."
        )

    generated_scripts = _verify_preflight_generated_scripts(
        preflight
    )

    if (
        type(generated_scripts) is not tuple
        or not generated_scripts
        or len(generated_scripts)
            != len(preflight.entry_points.scripts)
    ):
        raise InstallationPostcheckError(
            "Incomplete generated script verification."
        )

    environment_inventory = (
        verify_environment_path_inventory(preflight)
    )

    if (
        type(environment_inventory) is not tuple
        or len(environment_inventory) != 2
        or any(
            type(records) is not tuple
            or not records
            for records in environment_inventory
        )
    ):
        raise InstallationPostcheckError(
            "Incomplete environment path inventory."
        )

    if verify_environment_path_inventory(
        preflight
    ) != environment_inventory:
        raise InstallationPostcheckError(
            "Complete environment path inventory changed."
        )

    return InstallationPostcheck(
        program_root=preflight.program_root,
        environment_root=root,
        dependency_lock_sha256=(
            preflight.dependency_lock_sha256
        ),
        packages=packages,
        files=files,
        complete_inventory_verified=True,
        generated_scripts_verified=True,
        expected_files=expected_files,
        generated_script_records=generated_scripts,
        environment_path_inventory=environment_inventory,
    )


def verify_site_packages_inventory(preflight):
    """Check the installed site-packages path inventory.

    Installer-generated metadata is recognized by exact path.
    Its contents are not authenticated by this check.
    """

    import os
    import stat

    from installer.wheel_destinations import (
        map_wheel_destination,
    )

    targets = preflight.bootstrap.targets
    inventory = preflight.inventory
    root = targets.purelib

    if (
        root.resolve() != root
        or not root.is_dir()
        or not root.is_relative_to(
            targets.environment_root
        )
    ):
        raise InstallationPostcheckError(
            "Unsafe site-packages root."
        )

    expected = set()
    optional = set()
    mapped = []

    for wheel in inventory.wheels:
        for member in wheel.members:
            destination = map_wheel_destination(
                targets,
                wheel.package,
                wheel.dist_info,
                member,
                purelib=wheel.purelib,
                installed=True,
            )

            mapped.append(destination)

            path = destination.destination

            if path.is_relative_to(root):
                relative = path.relative_to(root).as_posix()

                if relative in expected:
                    raise InstallationPostcheckError(
                        "Duplicate installed destination."
                    )

                expected.add(relative)

        for name in (
            "INSTALLER",
            "REQUESTED",
            "direct_url.json",
        ):
            optional.add(
                wheel.dist_info + "/" + name
            )

    recalculated = tuple(
        sorted(
            mapped,
            key=lambda item: str(item.destination),
        )
    )

    if recalculated != inventory.destinations.destinations:
        raise InstallationPostcheckError(
            "Recalculated destination mapping mismatch."
        )

    allowed = expected | optional

    directories = set()

    for name in allowed:
        parts = name.split("/")

        for index in range(1, len(parts)):
            directories.add(
                "/".join(parts[:index])
            )

    observed = set()
    pending = [root]
    entries = 0

    while pending:
        directory = pending.pop()

        if (
            directory.resolve() != directory
            or not directory.is_dir()
        ):
            raise InstallationPostcheckError(
                "Unsafe installed directory."
            )

        with os.scandir(directory) as iterator:
            for entry in iterator:
                entries += 1

                if entries > MAX_FILES * 4:
                    raise InstallationPostcheckError(
                        "Installed inventory limit exceeded."
                    )

                path = Path(entry.path)
                relative = path.relative_to(root).as_posix()
                info = entry.stat(follow_symlinks=False)

                if stat.S_ISDIR(info.st_mode):
                    if relative not in directories:
                        raise InstallationPostcheckError(
                            "Unexpected installed directory: "
                            + relative
                        )

                    pending.append(path)

                elif stat.S_ISREG(info.st_mode):
                    if info.st_nlink != 1:
                        raise InstallationPostcheckError(
                            "Unsafe installed hardlink."
                        )

                    if relative not in allowed:
                        raise InstallationPostcheckError(
                            "Unexpected installed file: "
                            + relative
                        )

                    observed.add(relative)

                else:
                    raise InstallationPostcheckError(
                        "Unsafe installed filesystem entry."
                    )

    missing = expected - observed

    if missing:
        raise InstallationPostcheckError(
            "Missing installed files: "
            + repr(tuple(sorted(missing)))
        )

    return tuple(sorted(observed))


def _verify_preflight_generated_scripts(preflight):
    """Verify reserved launcher contents and filesystem metadata.

    Expected launcher evidence originates from the preflight,
    not from the installed script directory.

    Static wheel scripts and complete environment inventory
    remain separate verification requirements.
    """

    from installer.installation_preflight import (
        InstallationPreflight,
    )

    from installer.wheel_entry_points import (
        GeneratedScript,
        VerifiedEntryPointInventory,
        verify_generated_script_permissions,
    )

    if type(preflight) is not InstallationPreflight:
        raise InstallationPostcheckError(
            "Exact script preflight required."
        )

    inventory = preflight.entry_points

    if type(inventory) is not VerifiedEntryPointInventory:
        raise InstallationPostcheckError(
            "Exact entry point inventory required."
        )

    for field in (
        "metadata_verified",
        "static_script_destinations_verified",
        "collisions_checked",
    ):

        if getattr(inventory, field) is not True:
            raise InstallationPostcheckError(
                "Incomplete script inventory: " + field
            )

    root = preflight.program_root / ".venv"

    targets = preflight.bootstrap.targets

    interpreter = (
        preflight.bootstrap.bootstrap.interpreter
    )

    if (
        targets.environment_root != root
        or targets.scripts != root / "bin"
        or interpreter != root / "bin" / "python"
        or root.resolve() != root
    ):
        raise InstallationPostcheckError(
            "Generated script target binding mismatch."
        )

    if type(inventory.scripts) is not tuple:
        raise InstallationPostcheckError(
            "Immutable script inventory required."
        )

    if not inventory.scripts:
        raise InstallationPostcheckError(
            "Generated script inventory is empty."
        )

    destinations = set()
    records = []

    for script in inventory.scripts:

        if type(script) is not GeneratedScript:
            raise InstallationPostcheckError(
                "Exact generated script required."
            )

        if script.destination in destinations:
            raise InstallationPostcheckError(
                "Duplicate generated script destination."
            )

        destinations.add(script.destination)

        record = verify_generated_script_permissions(
            root,
            interpreter,
            script,
        )

        records.append(record)

    return tuple(
        sorted(
            records,
            key=lambda item: item.relative_path,
        )
    )


def verify_environment_path_inventory(preflight):
    """Check environment paths against reserved installation targets."""
    import os
    import stat

    from installer.python_environment_verification import (
        verify_python_environment,
    )

    environment = verify_python_environment(
        preflight.program_root
    )

    targets = preflight.bootstrap.targets
    root = targets.environment_root

    if (
        environment.structure_verified is not True
        or environment.environment_root != root
        or root != preflight.program_root / ".venv"
        or root.resolve() != root
    ):
        raise InstallationPostcheckError(
            "Environment inventory binding mismatch."
        )

    expected = set()
    optional = set()
    links = {}

    def relative(path):
        if (
            not isinstance(path, Path)
            or not path.is_relative_to(root)
            or path == root
            or ".." in path.parts
        ):
            raise InstallationPostcheckError(
                "Invalid environment inventory destination."
            )

        return path.relative_to(root).as_posix()

    def reserve(path):
        name = relative(path)

        if name in expected:
            raise InstallationPostcheckError(
                "Duplicate environment inventory destination."
            )

        expected.add(name)

    for item in preflight.inventory.destinations.destinations:
        reserve(item.destination)

    for script in preflight.entry_points.scripts:
        reserve(script.destination)

    for wheel in preflight.inventory.wheels:
        for filename in (
            "INSTALLER",
            "REQUESTED",
            "direct_url.json",
        ):
            optional.add(relative(
                targets.purelib
                / wheel.dist_info
                / filename
            ))

    reserve(root / "pyvenv.cfg")

    major, minor = environment.version[:2]

    links["bin/python"] = environment.base_python

    optional_links = {
        f"bin/python{major}": environment.base_python,
        f"bin/python{major}.{minor}": environment.base_python,
        "lib64": root / "lib",
    }

    import sys

    if (
        environment.version[:2] == (3, 14)
        and sys.getfilesystemencoding() == "utf-8"
    ):
        optional_links["bin/\U0001d70bthon"] = (
            environment.base_python
        )

    optional.update({
        "bin/activate",
        "bin/activate.csh",
        "bin/activate.fish",
        "bin/Activate.ps1",
    })

    if (
        expected.intersection(links)
        or expected.intersection(optional_links)
    ):
        raise InstallationPostcheckError(
            "Protected environment path collision."
        )

    allowed = expected | optional

    directories = {
        "bin",
        "lib",
        f"lib/python{major}.{minor}",
        f"lib/python{major}.{minor}/site-packages",
        "include",
        f"include/python{major}.{minor}",
    }

    for name in allowed:
        parts = name.split("/")

        for index in range(1, len(parts)):
            directories.add("/".join(parts[:index]))

    observed = set()
    observed_links = set()
    pending = [root]
    entries = 0

    try:
        while pending:
            directory = pending.pop()

            if (
                directory.resolve() != directory
                or not directory.is_dir()
            ):
                raise InstallationPostcheckError(
                    "Unsafe environment directory."
                )

            with os.scandir(directory) as iterator:
                for entry in iterator:
                    entries += 1

                    if entries > MAX_FILES * 4:
                        raise InstallationPostcheckError(
                            "Environment inventory limit exceeded."
                        )

                    path = Path(entry.path)
                    name = relative(path)
                    info = entry.stat(follow_symlinks=False)

                    if stat.S_ISLNK(info.st_mode):
                        target = links.get(
                            name,
                            optional_links.get(name),
                        )

                        if (
                            target is None
                            or path.resolve(strict=True) != target
                        ):
                            raise InstallationPostcheckError(
                                "Unexpected environment link: " + name
                            )

                        observed_links.add(name)

                    elif stat.S_ISDIR(info.st_mode):
                        if name not in directories:
                            raise InstallationPostcheckError(
                                "Unexpected environment directory: "
                                + name
                            )

                        pending.append(path)

                    elif stat.S_ISREG(info.st_mode):
                        if (
                            name not in allowed
                            or info.st_nlink != 1
                        ):
                            raise InstallationPostcheckError(
                                "Unexpected environment file: "
                                + name
                            )

                        observed.add(name)

                    else:
                        raise InstallationPostcheckError(
                            "Unsafe environment filesystem entry."
                        )

    except (OSError, RuntimeError) as exc:
        raise InstallationPostcheckError(
            "Environment inventory unavailable."
        ) from exc

    if expected - observed:
        raise InstallationPostcheckError(
            "Missing environment files: "
            + repr(tuple(sorted(expected - observed)))
        )

    if set(links) - observed_links:
        raise InstallationPostcheckError(
            "Missing environment interpreter link."
        )

    if verify_python_environment(
        preflight.program_root
    ) != environment:
        raise InstallationPostcheckError(
            "Environment structure changed."
        )

    return (
        tuple(sorted(observed)),
        tuple(sorted(observed_links)),
    )

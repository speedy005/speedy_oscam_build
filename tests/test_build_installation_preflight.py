from dataclasses import replace

from io import BytesIO, StringIO

import base64

import csv

import hashlib

import os

import sys

import zipfile

import pytest

from installer import offline_installation as module

from installer.offline_installation import (
    OfflineInstallationError,
    plan_offline_installation,
)

from installer.python_environment import (
    resolve_base_python,
)

REQUIREMENTS = b"example==1.0\n"


def create_wheel(root):
    prefix = "example-1.0.dist-info"

    files = {
        prefix + "/METADATA": (
            b"Metadata-Version: 2.1\n"
            b"Name: example\n"
            b"Version: 1.0\n"
            b"Requires-Python: >=3.11\n\n"
        ),
        prefix + "/WHEEL": (
            b"Wheel-Version: 1.0\n"
            b"Root-Is-Purelib: true\n"
            b"Tag: py3-none-any\n\n"
        ),
        "example/__init__.py": b"# fixture\n",
    }

    rows = []

    for name, content in files.items():
        digest = base64.urlsafe_b64encode(
            hashlib.sha256(content).digest()
        ).decode("ascii").rstrip("=")

        rows.append([
            name,
            "sha256=" + digest,
            str(len(content)),
        ])

    record = prefix + "/RECORD"

    rows.append([record, "", ""])

    output = StringIO(newline="")

    csv.writer(
        output,
        lineterminator="\n",
    ).writerows(rows)

    files[record] = output.getvalue().encode(
        "utf-8"
    )

    buffer = BytesIO()

    with zipfile.ZipFile(
        buffer, "w"
    ) as archive:
        for name, content in files.items():
            archive.writestr(name, content)

    raw = buffer.getvalue()

    path = root / (
        "example-1.0-py3-none-any.whl"
    )

    path.write_bytes(raw)
    path.chmod(0o600)

    return (
        "example==1.0 --hash=sha256:"
        + hashlib.sha256(raw).hexdigest()
        + "\n"
    ).encode("ascii")

@pytest.fixture
def installation(tmp_path):
    program = tmp_path / "speedy_oscam_build"
    program.mkdir()

    (program / "requirements.txt").write_bytes(
        REQUIREMENTS
    )

    environment = program / ".venv"
    binary = environment / "bin"

    binary.mkdir(parents=True)

    base = resolve_base_python()

    version = ".".join(
        str(value)
        for value in sys.version_info[:3]
    )

    short_version = ".".join(
        str(value)
        for value in sys.version_info[:2]
    )

    (
        environment
        / "lib"
        / ("python" + short_version)
        / "site-packages"
    ).mkdir(parents=True)

    (environment / "pyvenv.cfg").write_text(
        f"home = {base.parent}\n"
        f"version = {version}\n"
        "include-system-site-packages = false\n",
        encoding="utf-8",
    )

    (binary / "python").symlink_to(base)

    wheels = tmp_path / "wheelhouse"
    wheels.mkdir(mode=0o700)

    control = tmp_path / "installer control"
    control.mkdir(mode=0o700)

    lock = create_wheel(wheels)

    return program, wheels, control, lock

from dataclasses import replace

from io import BytesIO, StringIO

from pathlib import Path

import base64

import csv

import hashlib

import sys

import zipfile

import pytest

from installer import wheel_inventory as module

from installer.bootstrap_target import (
    validate_bootstrap_targets,
)

from installer.wheel_storage import (
    VerifiedWheel,
    parse_wheel_filename,
)

from installer.wheel_inventory import (
    WheelInventoryError,
    inspect_verified_inventory,
    verify_installation_inventory,
)

def create_inventory_wheel(
    root,
    name="example",
    *,
    members=None,
    purelib=True,
    invalid_record=False,
    directory_entries=(),
):
    version = "1.0"
    prefix = f"{name}-{version}.dist-info"

    files = {
        prefix + "/METADATA": (
            "Metadata-Version: 2.1\n"
            f"Name: {name}\n"
            f"Version: {version}\n"
            "Requires-Python: >=3.11\n\n"
        ).encode("ascii"),

        prefix + "/WHEEL": (
            "Wheel-Version: 1.0\n"
            f"Root-Is-Purelib: {str(purelib).lower()}\n"
            "Tag: py3-none-any\n\n"
        ).encode("ascii"),
    }

    if members is None:
        members = {
            name + "/__init__.py": (
                b"raise RuntimeError('must not execute')\n"
            ),
        }

    files.update(members)

    rows = []

    for filename, content in files.items():
        digest = base64.urlsafe_b64encode(
            hashlib.sha256(content).digest()
        ).decode("ascii").rstrip("=")

        rows.append([
            filename,
            "sha256=" + digest,
            str(len(content)),
        ])

    record = prefix + "/RECORD"

    rows.append([record, "", ""])

    if invalid_record:
        rows[0][1] = "sha256=invalid"

    output = StringIO(newline="")

    csv.writer(
        output,
        lineterminator="\n",
    ).writerows(rows)

    files[record] = output.getvalue().encode("utf-8")

    buffer = BytesIO()

    with zipfile.ZipFile(buffer, "w") as archive:
        for directory in directory_entries:
            archive.writestr(directory, b"")

        for filename, content in files.items():
            archive.writestr(filename, content)

    raw = buffer.getvalue()

    path = root / f"{name}-{version}-py3-none-any.whl"

    path.write_bytes(raw)
    path.chmod(0o600)

    wheel = VerifiedWheel(
        filename=path.name,
        identity=parse_wheel_filename(path.name),
        size=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
    )

    return path, wheel

from dataclasses import replace
from contextlib import contextmanager

import pytest

from installer.installation_preflight import (
    InstallationPreflightError,
    verify_installation_preflight,
)

from installer.bootstrap_session import (
    prepare_bootstrap_session,
)

from installer.installation_session import (
    prepare_installation_session,
)


@contextmanager
def combined_sessions(installation, tmp_path):
    program, wheels, control, lock = installation

    bootstrap_source = tmp_path / "bootstrap-source"
    bootstrap_source.mkdir(mode=0o700)

    bootstrap_control = tmp_path / "bootstrap-control"
    bootstrap_control.mkdir(mode=0o700)

    create_inventory_wheel(
        bootstrap_source,
        "pip",
        members={
            "pip/__init__.py": b"# fixture\n",
            "pip-1.0.dist-info/entry_points.txt": (
                b"[console_scripts]\n"
                b"pip = pip:main\n"
            ),
        },
    )

    with prepare_bootstrap_session(
        program,
        bootstrap_source,
        bootstrap_control,
        system_owned=False,
    ) as bootstrap:

        with prepare_installation_session(
            program,
            wheels,
            control,
            lock,
        ) as dependencies:

            yield bootstrap, dependencies


def test_combined_preflight(installation, tmp_path):
    with combined_sessions(
        installation, tmp_path
    ) as sessions:

        result = verify_installation_preflight(
            *sessions
        )

        assert result.bootstrap_packages == ("pip",)
        assert result.dependency_packages == ("example",)

        assert {
            wheel.package
            for wheel in result.inventory.wheels
        } == {"pip", "example"}

        assert result.shared_environment_verified is True
        assert result.dependency_snapshot_verified is True
        assert result.combined_destinations_verified is True
        assert result.combined_entry_points_verified is True


def test_preflight_authorization_disabled(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as sessions:

        result = verify_installation_preflight(
            *sessions
        )

        assert result.release_authentication_verified is False
        assert result.runtime_scheme_verified is False
        assert result.filesystem_isolation_verified is False
        assert result.network_isolation_verified is False
        assert result.generated_script_contents_verified is False
        assert result.bootstrap_authorized is False
        assert result.installation_authorized is False
        assert result.network_authorized is False
        assert result.execution_performed is False


def test_preflight_generated_pip_scripts(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as sessions:

        result = verify_installation_preflight(
            *sessions
        )

        major, minor = (
            result.bootstrap.targets.python_version[:2]
        )

        assert {
            script.name
            for script in result.entry_points.scripts
        } == {
            "pip",
            f"pip{major}",
            f"pip{major}.{minor}",
        }


@pytest.mark.parametrize(
    "value",
    [None, {}, [], (), "invalid", 123],
)
def test_invalid_preflight_sessions(value):
    with pytest.raises(InstallationPreflightError):
        verify_installation_preflight(
            value, value
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("snapshot_verified", False),
        ("bootstrap_authorized", True),
        ("installation_authorized", True),
        ("network_authorized", True),
        ("execution_performed", True),
    ],
)
def test_invalid_bootstrap_state(
    installation, tmp_path, field, value
):
    with combined_sessions(
        installation, tmp_path
    ) as (bootstrap, dependencies):

        changed = replace(
            bootstrap,
            **{field: value},
        )

        with pytest.raises(InstallationPreflightError):
            verify_installation_preflight(
                changed, dependencies
            )


@pytest.mark.parametrize(
    "field,value",
    [
        ("lock_materialized", False),
        ("wheel_snapshot_verified", False),
        ("installation_authorized", True),
        ("network_authorized", True),
        ("execution_performed", True),
    ],
)
def test_invalid_dependency_state(
    installation, tmp_path, field, value
):
    with combined_sessions(
        installation, tmp_path
    ) as (bootstrap, dependencies):

        changed = replace(
            dependencies,
            **{field: value},
        )

        with pytest.raises(InstallationPreflightError):
            verify_installation_preflight(
                bootstrap, changed
            )


def test_preflight_modified_lock(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as (bootstrap, dependencies):

        dependencies.lock_path.write_bytes(
            b"modified"
        )

        with pytest.raises(InstallationPreflightError):
            verify_installation_preflight(
                bootstrap, dependencies
            )


def test_preflight_modified_dependency_wheel(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as (bootstrap, dependencies):

        next(
            dependencies.wheel_root.iterdir()
        ).write_bytes(b"modified")

        with pytest.raises(InstallationPreflightError):
            verify_installation_preflight(
                bootstrap, dependencies
            )


def test_preflight_modified_bootstrap_wheel(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as (bootstrap, dependencies):

        next(
            bootstrap.wheel_root.iterdir()
        ).write_bytes(b"modified")

        with pytest.raises(InstallationPreflightError):
            verify_installation_preflight(
                bootstrap, dependencies
            )


def test_preflight_modified_environment(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as (bootstrap, dependencies):

        (
            bootstrap.environment.site_packages
            / "unexpected.pth"
        ).touch()

        with pytest.raises(InstallationPreflightError):
            verify_installation_preflight(
                bootstrap, dependencies
            )


def test_preflight_environment_mismatch(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as (bootstrap, dependencies):

        changed = replace(
            dependencies,
            plan=replace(
                dependencies.plan,
                program_root=tmp_path / "other",
            ),
        )

        with pytest.raises(InstallationPreflightError):
            verify_installation_preflight(
                bootstrap, changed
            )


def test_preflight_interpreter_mismatch(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as (bootstrap, dependencies):

        changed = replace(
            dependencies,
            plan=replace(
                dependencies.plan,
                interpreter=tmp_path / "python",
            ),
        )

        with pytest.raises(InstallationPreflightError):
            verify_installation_preflight(
                bootstrap, changed
            )


def test_preflight_overlapping_sessions(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as (bootstrap, dependencies):

        changed = replace(
            dependencies,
            root=bootstrap.root,
        )

        with pytest.raises(InstallationPreflightError):
            verify_installation_preflight(
                bootstrap, changed
            )


def test_preflight_wrong_lock_digest(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as (bootstrap, dependencies):

        changed = replace(
            dependencies,
            lock_sha256="a" * 64,
        )

        with pytest.raises(InstallationPreflightError):
            verify_installation_preflight(
                bootstrap, changed
            )


def test_preflight_expired_sessions(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as sessions:
        pass

    with pytest.raises(InstallationPreflightError):
        verify_installation_preflight(*sessions)


def test_preflight_deterministic(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as sessions:

        assert (
            verify_installation_preflight(*sessions)
            == verify_installation_preflight(*sessions)
        )


def test_preflight_no_installation_files(
    installation, tmp_path
):
    with combined_sessions(
        installation, tmp_path
    ) as sessions:

        root = sessions[0].environment.environment_root

        before = sorted(
            str(path)
            for path in root.rglob("*")
        )

        verify_installation_preflight(*sessions)

        after = sorted(
            str(path)
            for path in root.rglob("*")
        )

        assert before == after


def test_preflight_no_execution_or_network(
    installation, tmp_path, monkeypatch
):
    import subprocess
    import socket
    import os

    def forbidden(*args, **kwargs):
        pytest.fail(
            "Execution or network prohibited."
        )

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    with combined_sessions(
        installation, tmp_path
    ) as sessions:

        verify_installation_preflight(*sessions)


def test_preflight_runtime_preserved(
    installation, tmp_path
):
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    marker = runtime / "settings.json"
    marker.write_bytes(b"preserve")

    with combined_sessions(
        installation, tmp_path
    ) as sessions:

        verify_installation_preflight(*sessions)

    assert marker.read_bytes() == b"preserve"


@pytest.mark.parametrize(
    "damage",
    [
        None,
        "content",
        "missing",
        "version",
        "extra_package",
        "destination",
        "extra_file",
        "extra_directory",
        "extra_symlink",
        "internal_destination",
    ],
)
def test_combined_installed_integrity(
    installation, tmp_path, damage
):
    from dataclasses import replace
    from io import BytesIO
    import zipfile

    from installer.installation_preflight import (
        _bootstrap_wheels,
        _verify_dependency_snapshot,
    )

    from installer.wheel_metadata import (
        _read_verified_wheel,
    )

    from installer.installed_file_integrity import (
        InstalledFileError,
        expected_files_from_wheel,
        verify_installed_files,
    )

    from installer.installed_packages import (
        InstalledPackageError,
        verify_installed_inventory,
    )

    with combined_sessions(
        installation, tmp_path
    ) as sessions:

        bootstrap_session, dependency_session = sessions

        preflight = verify_installation_preflight(
            *sessions
        )

        targets = preflight.bootstrap.targets
        environment = targets.environment_root

        dependencies = _verify_dependency_snapshot(
            dependency_session
        )

        wheels = (
            *_bootstrap_wheels(
                preflight.bootstrap,
                bootstrap_session,
            ),
            *(
                (
                    dependency_session.wheel_root
                    / wheel.filename,
                    wheel,
                )
                for wheel in dependencies.storage.wheels
            ),
        )

        expected_packages = tuple(
            (item.package, item.version)
            for item in preflight.inventory.wheels
        )

        assert {
            name for name, version in expected_packages
        } == {"pip", "example"}

        records = []

        for wheel_path, wheel in wheels:
            expected = expected_files_from_wheel(
                environment,
                wheel_path,
                wheel,
                preflight.inventory,
            )

            assert expected
            records.extend(expected)

        assert len(records) > 2

        assert len({
            record.relative_path
            for record in records
        }) == len(records)

        if damage == "destination":
            wheel_path, wheel = wheels[0]

            mapping = preflight.inventory.destinations
            entries = list(mapping.destinations)

            index = next(
                index
                for index, entry in enumerate(entries)
                if entry.package
                == preflight.inventory.wheels[0].package
            )

            entries[index] = replace(
                entries[index],
                destination=tmp_path / "outside",
            )

            damaged_inventory = replace(
                preflight.inventory,
                destinations=replace(
                    mapping,
                    destinations=tuple(entries),
                ),
            )

            # Select the wheel owning the altered destination.
            owner = entries[index].package

            verified = next(
                item
                for item in preflight.inventory.wheels
                if item.package == owner
            )

            wheel_path, wheel = next(
                pair
                for pair in wheels
                if pair[1].filename == verified.filename
            )

            with pytest.raises(InstalledFileError):
                expected_files_from_wheel(
                    environment,
                    wheel_path,
                    wheel,
                    damaged_inventory,
                )

            return

        # Copy fixture archive contents into temporary
        # destinations. No pip or Python package execution.
        for wheel_path, wheel in wheels:
            verified = next(
                item
                for item in preflight.inventory.wheels
                if item.filename == wheel.filename
            )

            raw = _read_verified_wheel(
                wheel_path, wheel
            )

            with zipfile.ZipFile(BytesIO(raw)) as archive:
                for entry in (
                    preflight.inventory.destinations.destinations
                ):
                    if entry.package != verified.package:
                        continue

                    destination = entry.destination

                    assert destination.is_relative_to(
                        environment
                    )

                    destination.parent.mkdir(
                        parents=True,
                        exist_ok=True,
                    )

                    destination.write_bytes(
                        archive.read(entry.member)
                    )

        # Reproduce generated launchers as temporary fixture files.
        # Do not execute pip or any generated launcher.
        from installer.wheel_entry_points import (
            expected_generated_script_content,
        )

        interpreter = (
            preflight.bootstrap.bootstrap.interpreter
        )

        assert environment.is_relative_to(tmp_path)
        assert environment.resolve() == environment
        assert interpreter == environment / "bin" / "python"
        assert targets.scripts == environment / "bin"
        assert targets.scripts.resolve() == targets.scripts
        assert preflight.entry_points.scripts

        for script in preflight.entry_points.scripts:
            destination = script.destination

            assert destination.parent == targets.scripts
            assert destination.name == script.name
            assert not destination.exists()
            assert not destination.is_symlink()

            content = expected_generated_script_content(
                interpreter,
                script.reference,
            )

            with destination.open("xb") as stream:
                stream.write(content)

            destination.chmod(0o755)

            assert destination.read_bytes() == content

        if damage == "content":
            record = next(
                item for item in records
                if item.size > 0
            )

            path = environment / record.relative_path
            content = path.read_bytes()

            path.write_bytes(
                bytes([content[0] ^ 1]) + content[1:]
            )

        elif damage == "missing":
            (environment / records[0].relative_path).unlink()

        elif damage == "version":
            metadata = next(
                targets.purelib.glob(
                    "pip-*.dist-info/METADATA"
                )
            )

            metadata.write_bytes(
                b"Metadata-Version: 2.1\n"
                b"Name: pip\n"
                b"Version: 999.0\n\n"
            )

        elif damage == "extra_package":
            directory = (
                targets.purelib / "unexpected-1.0.dist-info"
            )

            directory.mkdir()

            (directory / "METADATA").write_bytes(
                b"Metadata-Version: 2.1\n"
                b"Name: unexpected\n"
                b"Version: 1.0\n\n"
            )

        if damage in {
            "extra_file",
            "extra_directory",
            "extra_symlink",
            "internal_destination",
        }:
            from installer.installation_postcheck import (
                verify_installation_postcheck,
            )

            if damage == "extra_file":
                (targets.purelib / "unexpected.py").write_bytes(
                    b"# unexpected"
                )

            elif damage == "extra_directory":
                (targets.purelib / "unexpected").mkdir()

            elif damage == "extra_symlink":
                (targets.purelib / "unexpected.py").symlink_to(
                    tmp_path / "outside"
                )

            elif damage == "internal_destination":
                mapping = preflight.inventory.destinations
                entries = list(mapping.destinations)

                original = entries[0]

                alternative = (
                    targets.purelib / "alternative.py"
                )

                alternative.write_bytes(
                    original.destination.read_bytes()
                )

                entries[0] = replace(
                    original,
                    destination=alternative,
                )

                preflight = replace(
                    preflight,
                    inventory=replace(
                        preflight.inventory,
                        destinations=replace(
                            mapping,
                            destinations=tuple(entries),
                        ),
                    ),
                )

            from installer.installation_postcheck import (
                InstallationPostcheckError,
            )

            with pytest.raises(InstallationPostcheckError):
                verify_installation_postcheck(
                    preflight,
                    wheels,
                )

            return

        if damage in {"version", "extra_package"}:
            with pytest.raises(InstalledPackageError):
                verify_installed_inventory(
                    expected_packages,
                    targets.purelib,
                )

        elif damage in {"content", "missing"}:
            with pytest.raises(InstalledFileError):
                verify_installed_files(
                    environment,
                    tuple(records),
                )

        else:
            packages = verify_installed_inventory(
                expected_packages,
                targets.purelib,
            )

            files = verify_installed_files(
                environment,
                tuple(records),
            )

            assert packages.inventory_matches
            assert files.expected_files_verified

            assert files.verified_files == len(records)

            assert files.verified_bytes == sum(
                record.size for record in records
            )

            assert not packages.startup_authorized
            assert not files.startup_authorized
            assert not files.production_authorized

            from installer.installation_postcheck import (
                verify_installation_postcheck,
            )

            postcheck = verify_installation_postcheck(
                preflight,
                wheels,
            )

            assert postcheck.program_root == (
                preflight.program_root
            )

            assert postcheck.environment_root == environment

            assert postcheck.dependency_lock_sha256 == (
                preflight.dependency_lock_sha256
            )

            assert postcheck.packages == packages
            assert postcheck.files == files

            assert postcheck.package_inventory_verified
            assert postcheck.site_packages_paths_verified
            assert postcheck.unchanged_wheel_files_verified

            assert postcheck.complete_inventory_verified is True
            assert postcheck.generated_scripts_verified is True

            assert postcheck.expected_files == tuple(
                sorted(
                    records,
                    key=lambda item: item.relative_path,
                )
            )

            assert len(postcheck.generated_script_records) == 3

            assert {
                record.relative_path
                for record in postcheck.generated_script_records
            } == {
                script.destination.relative_to(
                    environment
                ).as_posix()
                for script in preflight.entry_points.scripts
            }

            regular_paths, symlink_paths = (
                postcheck.environment_path_inventory
            )

            assert len(regular_paths) == len(set(regular_paths))
            assert len(symlink_paths) == len(set(symlink_paths))

            expected_record_paths = {
                (
                    targets.purelib
                    / "pip-1.0.dist-info"
                    / "RECORD"
                ).relative_to(environment).as_posix(),
                (
                    targets.purelib
                    / "example-1.0.dist-info"
                    / "RECORD"
                ).relative_to(environment).as_posix(),
            }

            assert len(expected_record_paths) == 2

            for relative_path in expected_record_paths:
                record_path = environment / relative_path

                assert record_path.is_file()
                assert not record_path.is_symlink()
                assert record_path.stat().st_nlink == 1
                assert record_path.stat().st_size > 0

            assert set(regular_paths) == {
                "pyvenv.cfg",
                *expected_record_paths,
                *(
                    record.relative_path
                    for record in records
                ),
                *(
                    record.relative_path
                    for record in postcheck.generated_script_records
                ),
            }

            assert set(symlink_paths) == {"bin/python"}

            for record in postcheck.generated_script_records:
                import hashlib

                raw = (
                    environment / record.relative_path
                ).read_bytes()

                assert len(raw) == record.size
                assert hashlib.sha256(raw).hexdigest() == record.sha256

            print("Complete environment inventory: OK")
            print("Generated script integrity: OK")
            assert not postcheck.execution_verified
            assert not postcheck.installation_complete
            assert not postcheck.startup_authorized
            assert not postcheck.production_authorized



@pytest.mark.parametrize(
    "value",
    [None, {}, (), "invalid"],
)
def test_installation_postcheck_invalid_input(value):
    from installer.installation_postcheck import (
        InstallationPostcheckError,
        verify_installation_postcheck,
    )

    with pytest.raises(InstallationPostcheckError):
        verify_installation_postcheck(value, ())


@pytest.mark.parametrize(
    "damage",
    ["empty", "missing", "duplicate", "invalid"],
)
def test_installation_postcheck_wheel_collection(
    installation, tmp_path, damage
):
    from installer.installation_preflight import (
        _bootstrap_wheels,
        _verify_dependency_snapshot,
    )

    from installer.installation_postcheck import (
        InstallationPostcheckError,
        verify_installation_postcheck,
    )

    with combined_sessions(
        installation, tmp_path
    ) as sessions:

        bootstrap, dependencies = sessions

        preflight = verify_installation_preflight(
            *sessions
        )

        verified = _verify_dependency_snapshot(
            dependencies
        )

        wheels = (
            *_bootstrap_wheels(
                preflight.bootstrap,
                bootstrap,
            ),
            *(
                (
                    dependencies.wheel_root
                    / wheel.filename,
                    wheel,
                )
                for wheel in verified.storage.wheels
            ),
        )

        if damage == "empty":
            wheels = ()

        elif damage == "missing":
            wheels = wheels[:-1]

        elif damage == "duplicate":
            wheels = wheels + (wheels[0],)

        elif damage == "invalid":
            wheels = (None,)

        with pytest.raises(InstallationPostcheckError):
            verify_installation_postcheck(
                preflight,
                wheels,
            )


def test_real_execution_snapshot_binding(
    installation,
    tmp_path,
):
    from installer.execution_integration import (
        ExecutionIntegrationError,
        _capture_execution_snapshot_binding,
        _verify_execution_snapshot_binding,
    )

    from installer.bootstrap_session import (
        PreparedBootstrapSession,
    )

    from installer.installation_session import (
        PreparedInstallationSession,
    )

    with combined_sessions(
        installation,
        tmp_path,
    ) as sessions:

        bootstrap, dependencies = sessions

        assert type(bootstrap) is PreparedBootstrapSession
        assert type(dependencies) is PreparedInstallationSession

        print("PASSED: Actual prepared session types.")

        preflight = verify_installation_preflight(
            *sessions
        )

        assert preflight.shared_environment_verified is True
        assert preflight.dependency_snapshot_verified is True
        assert preflight.combined_destinations_verified is True
        assert preflight.execution_performed is False

        print("PASSED: Original combined preflight.")

        def capture():
            return _capture_execution_snapshot_binding(
                bootstrap,
                dependencies,
            )

        def verify(evidence):
            return _verify_execution_snapshot_binding(
                bootstrap,
                dependencies,
                evidence,
            )

        evidence = capture()

        assert evidence[0] is bootstrap
        assert evidence[1] is dependencies

        print("PASSED: Actual snapshot binding captured.")

        assert verify(evidence) is evidence

        print("PASSED: Original semantic verifiers.")

        expected_directories = {
            bootstrap.root,
            dependencies.root,
        }

        for session_root, directory in (
            (bootstrap.root, bootstrap.wheel_root),
            (dependencies.root, dependencies.wheel_root),
            (dependencies.root, dependencies.lock_path.parent),
        ):
            assert (
                directory == session_root
                or session_root in directory.parents
            )

            while directory != session_root:
                expected_directories.add(directory)
                directory = directory.parent

        actual_directories = {
            item[0] for item in evidence[2]
        }

        assert actual_directories == expected_directories
        assert len(evidence[2]) == len(actual_directories)

        print("PASSED: Complete private directory binding.")
        print("Bound directories:", len(actual_directories))

        print(
            "Bootstrap wheel location:",
            bootstrap.wheel_root.relative_to(bootstrap.root),
        )

        print(
            "Dependency wheel location:",
            dependencies.wheel_root.relative_to(dependencies.root),
        )

        print(
            "Dependency lock location:",
            dependencies.lock_path.relative_to(dependencies.root),
        )
        assert len(evidence[3]) >= 3

        assert any(
            item[0] == dependencies.lock_path
            and item[1] == dependencies.lock_sha256
            for item in evidence[3]
        )

        print("PASSED: Original dependency lock bound.")

        from installer.execution_integration import (
            _execution_snapshot_inputs,
        )

        foreign_bootstrap = replace(
            bootstrap,
            wheel_root=dependencies.wheel_root,
        )

        with pytest.raises(
            ExecutionIntegrationError,
            match="Snapshot outside private session root",
        ):
            _execution_snapshot_inputs(
                foreign_bootstrap,
                dependencies,
            )

        print("PASSED: Foreign bootstrap directory rejected.")

        foreign_dependency = replace(
            dependencies,
            wheel_root=bootstrap.wheel_root,
        )

        with pytest.raises(
            ExecutionIntegrationError,
            match="Snapshot outside private session root",
        ):
            _execution_snapshot_inputs(
                bootstrap,
                foreign_dependency,
            )

        print("PASSED: Foreign dependency directory rejected.")

        foreign_lock = replace(
            dependencies,
            lock_path=bootstrap.root / "foreign.lock",
        )

        with pytest.raises(
            ExecutionIntegrationError,
            match="Snapshot outside private session root",
        ):
            _execution_snapshot_inputs(
                bootstrap,
                foreign_lock,
            )

        print("PASSED: Foreign dependency lock rejected.")


        with pytest.raises(ExecutionIntegrationError):
            _verify_execution_snapshot_binding(
                replace(bootstrap),
                dependencies,
                evidence,
            )

        print("PASSED: Reconstructed bootstrap rejected.")

        with pytest.raises(ExecutionIntegrationError):
            _verify_execution_snapshot_binding(
                bootstrap,
                replace(dependencies),
                evidence,
            )

        print("PASSED: Reconstructed dependency rejected.")

        for _ in range(3):
            assert verify(evidence) is evidence

        print("PASSED: Repeated original binding verification.")

        targets = (
            next(
                item[0]
                for item in evidence[3]
                if item[0].parent == bootstrap.wheel_root
            ),
            next(
                item[0]
                for item in evidence[3]
                if item[0].parent == dependencies.wheel_root
            ),
            dependencies.lock_path,
        )

        for target in targets:

            baseline = capture()
            content = target.read_bytes()

            assert content

            try:
                target.write_bytes(
                    bytes([content[0] ^ 1])
                    + content[1:]
                )

                with pytest.raises(
                    ExecutionIntegrationError
                ):
                    verify(baseline)

                print(
                    "PASSED: Manipulation rejected:",
                    target.name,
                )

            finally:
                target.write_bytes(content)

            with pytest.raises(
                ExecutionIntegrationError
            ):
                verify(baseline)

            print(
                "PASSED: Restored content identity rejected:",
                target.name,
            )

        assert preflight.execution_performed is False

        print("PASSED: No installation execution performed.")

    assert not bootstrap.root.exists()
    assert not dependencies.root.exists()

    print("PASSED: Private session cleanup completed.")


def test_protected_installation_preparation_context(
    installation,
    tmp_path,
):
    import threading

    from app.core.instance_lock import (
        runtime_instance_lock,
    )

    from installer.installation_transaction import (
        inspect_transaction,
    )

    from installer.execution_integration import (
        ExecutionIntegrationError,
        _protected_installation_preparation,
    )

    control = tmp_path / "protected-control"
    runtime = tmp_path / "protected-runtime"

    control.mkdir(mode=0o700)
    runtime.mkdir(mode=0o700)

    with runtime_instance_lock(
        runtime,
        create=True,
    ):
        pass

    with combined_sessions(
        installation,
        tmp_path,
    ) as sessions:

        bootstrap, dependencies = sessions

        with _protected_installation_preparation(
            control,
            runtime,
            bootstrap,
            dependencies,
            confirmed=True,
        ) as context:

            preflight, verify = context

            original_state = inspect_transaction(
                control
            )

            assert original_state.state == "preflight_verified"
            assert original_state.operation == "install"
            assert original_state.installation_authorized is False

            print("PASSED: Actual live transaction bound.")

            for _ in range(3):
                assert verify() is preflight

            print("PASSED: Actual private snapshots verified.")

            errors = []

            def foreign_thread():
                try:
                    verify()
                except ExecutionIntegrationError as exc:
                    errors.append(exc)

            worker = threading.Thread(
                target=foreign_thread
            )

            worker.start()
            worker.join(timeout=10)

            assert not worker.is_alive()
            assert len(errors) == 1

            print("PASSED: Foreign thread rejected.")

            assert inspect_transaction(
                control
            ) == original_state

            assert preflight.execution_performed is False

        with pytest.raises(ExecutionIntegrationError):
            verify()

        print("PASSED: Expired context rejected.")

        completed = inspect_transaction(control)

        assert completed.state == "preparation_complete"
        assert completed.transaction_id == original_state.transaction_id
        assert completed.installation_authorized is False
        assert completed.execution_performed is False

        print("PASSED: Preparation-only completion persisted.")

        with runtime_instance_lock(
            runtime,
            create=False,
        ):
            pass

        print("PASSED: Runtime reservation released.")

        with _protected_installation_preparation(
            control,
            runtime,
            bootstrap,
            dependencies,
            confirmed=True,
        ) as replacement:

            new_preflight, new_verify = replacement

            assert new_verify() is new_preflight

            assert (
                inspect_transaction(control).transaction_id
                != original_state.transaction_id
            )

            with pytest.raises(ExecutionIntegrationError):
                verify()

            print("PASSED: Replacement cannot revive old context.")

    assert not bootstrap.root.exists()
    assert not dependencies.root.exists()

    print("PASSED: Original private sessions cleaned up.")

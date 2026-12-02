from dataclasses import replace
import sys

import pytest

from installer import wheel_destinations as module

from installer.bootstrap_target import (
    validate_bootstrap_targets,
)

from installer.wheel_destinations import (
    WheelDestinationError,
    map_wheel_destination,
    verify_wheel_destinations,
)


@pytest.fixture
def targets(tmp_path):
    root = tmp_path / ".venv"

    short = f"{sys.version_info.major}.{sys.version_info.minor}"

    (
        root / "lib" / f"python{short}" / "site-packages"
    ).mkdir(parents=True)

    (root / "bin").mkdir()

    return validate_bootstrap_targets(
        root,
        tuple(sys.version_info[:3]),
    )


def mapped(targets, member, **kwargs):
    return map_wheel_destination(
        targets,
        "example",
        "example-1.0.dist-info",
        member,
        **kwargs,
    )


def package(*members):
    return (
        "example",
        "example-1.0.dist-info",
        members,
        True,
    )


def other(*members):
    return (
        "other",
        "other-1.0.dist-info",
        members,
        True,
    )


@pytest.mark.parametrize(
    "member,relative,category",
    [
        (
            "example/__init__.py",
            "example/__init__.py",
            "purelib",
        ),
        (
            "example-1.0.dist-info/METADATA",
            "example-1.0.dist-info/METADATA",
            "purelib",
        ),
        (
            "example-1.0.data/purelib/example.py",
            "example.py",
            "purelib",
        ),
        (
            "example-1.0.data/platlib/example.so",
            "example.so",
            "platlib",
        ),
    ],
)
def test_library_mapping(
    targets, member, relative, category
):
    result = mapped(targets, member)

    assert result.destination == targets.purelib / relative
    assert result.category == category


def test_platform_library(targets):
    result = mapped(
        targets,
        "example.so",
        purelib=False,
    )

    assert result.destination == (
        targets.platlib / "example.so"
    )

    assert result.category == "platlib"


def test_script_mapping(targets):
    result = mapped(
        targets,
        "example-1.0.data/scripts/example-tool",
    )

    assert result.destination == (
        targets.scripts / "example-tool"
    )

    assert result.category == "scripts"


@pytest.mark.parametrize(
    "member",
    [
        "",
        "/etc/passwd",
        "../outside.py",
        "example/../../outside.py",
        "example//module.py",
        "./example.py",
        "example/./module.py",
        "example/",
        "example\\module.py",
        "C:/outside.py",
        "example/file:name",
        "example/file?",
        "example/file*",
        "example/file<",
        "example/file>",
        'example/file"',
        "example/file|",
        "example/file\n",
        "example/file\x00",
        "example/file\x7f",
        "example/ä.py",
        "example/file.",
        "example/file ",
        "example/CON",
        "example/NUL.txt",
        "example/COM1.py",
        "example/LPT9.py",
        "example/AUX.py",
        "example/PRN",
        "example/" + "a" * 256,
        "a" * 1025,
    ],
)
def test_invalid_member_paths(targets, member):
    with pytest.raises(WheelDestinationError):
        mapped(targets, member)


@pytest.mark.parametrize(
    "member",
    [
        "unexpected.pth",
        "example/Unexpected.PTH",
        "sitecustomize.py",
        "usercustomize.py",
        "sitecustomize/__init__.py",
        "example-1.0.data/purelib/unexpected.pth",
        "example-1.0.data/platlib/sitecustomize.py",
        "example-1.0.data/scripts/python",
        "example-1.0.data/scripts/python3",
        "example-1.0.data/scripts/activate",
        "example-1.0.data/scripts/Activate.ps1",
        "example-1.0.data/scripts/deactivate",
        "example-1.0.data/scripts/subdir/tool",
        "example-1.0.data/data/pyvenv.cfg",
        "example-1.0.data/headers/example.h",
        "example-1.0.data/unknown/example.py",
        "example-1.0.data/purelib",
        "other-1.0.data/purelib/example.py",
        "other-1.0.dist-info/METADATA",
        "example/nested.data/file.py",
        "example/other.dist-info/METADATA",
    ],
)
def test_prohibited_destinations(targets, member):
    with pytest.raises(WheelDestinationError):
        mapped(targets, member)


def test_existing_file(targets):
    path = targets.purelib / "example.py"
    path.write_bytes(b"preserve")

    with pytest.raises(WheelDestinationError):
        mapped(targets, "example.py")

    assert path.read_bytes() == b"preserve"


def test_existing_directory(targets):
    (targets.purelib / "example.py").mkdir()

    with pytest.raises(WheelDestinationError):
        mapped(targets, "example.py")


def test_existing_parent_file(targets):
    (targets.purelib / "example").touch()

    with pytest.raises(WheelDestinationError):
        mapped(targets, "example/module.py")


def test_symlink_destination(targets, tmp_path):
    external = tmp_path / "external"
    external.write_bytes(b"preserve")

    (
        targets.purelib / "example.py"
    ).symlink_to(external)

    with pytest.raises(WheelDestinationError):
        mapped(targets, "example.py")

    assert external.read_bytes() == b"preserve"


def test_symlink_parent(targets, tmp_path):
    external = tmp_path / "external"
    external.mkdir()

    (
        targets.purelib / "example"
    ).symlink_to(external)

    with pytest.raises(WheelDestinationError):
        mapped(targets, "example/module.py")


def test_valid_multiple_packages(targets):
    result = verify_wheel_destinations(
        targets,
        (
            package("example/__init__.py"),
            other("other/__init__.py"),
        ),
    )

    assert len(result.destinations) == 2
    assert result.static_destinations_verified is True
    assert result.collisions_checked is True
    assert result.wheel_contents_verified is False
    assert result.generated_scripts_verified is False
    assert result.runtime_scheme_verified is False
    assert result.filesystem_isolation_verified is False
    assert result.installation_authorized is False
    assert result.execution_performed is False


@pytest.mark.parametrize(
    "first,second",
    [
        ("shared.py", "shared.py"),
        ("Shared.py", "shared.py"),
        ("shared", "shared/module.py"),
        ("shared/module.py", "shared"),
        ("Shared/a.py", "shared/b.py"),
        (
            "example-1.0.data/purelib/shared.py",
            "shared.py",
        ),
        (
            "example-1.0.data/scripts/tool",
            "other-1.0.data/scripts/tool",
        ),
    ],
)
def test_cross_package_collisions(
    targets, first, second
):
    with pytest.raises(WheelDestinationError):
        verify_wheel_destinations(
            targets,
            (
                package(first),
                other(second),
            ),
        )


def test_internal_collision(targets):
    with pytest.raises(WheelDestinationError):
        verify_wheel_destinations(
            targets,
            (
                package(
                    "example.py",
                    "example-1.0.data/purelib/example.py",
                ),
            ),
        )


def test_duplicate_package(targets):
    with pytest.raises(WheelDestinationError):
        verify_wheel_destinations(
            targets,
            (
                package("first.py"),
                package("second.py"),
            ),
        )


def test_shared_directory_allowed(targets):
    result = verify_wheel_destinations(
        targets,
        (
            package("shared/first.py"),
            other("shared/second.py"),
        ),
    )

    assert len(result.destinations) == 2


def test_destination_limit(targets, monkeypatch):
    monkeypatch.setattr(
        module,
        "MAX_DESTINATIONS",
        1,
    )

    with pytest.raises(WheelDestinationError):
        verify_wheel_destinations(
            targets,
            (package("first.py", "second.py"),),
        )


@pytest.mark.parametrize(
    "field",
    [
        "purelib",
        "platlib",
        "scripts",
        "data",
        "headers_root",
    ],
)
def test_forged_target_path(targets, tmp_path, field):
    changed = replace(
        targets,
        **{field: tmp_path / "outside"},
    )

    with pytest.raises(WheelDestinationError):
        mapped(changed, "example.py")


@pytest.mark.parametrize(
    "value",
    [None, {}, [], (), "invalid", 123],
)
def test_invalid_inventory(targets, value):
    with pytest.raises(WheelDestinationError):
        verify_wheel_destinations(targets, value)


def test_distribution_mismatch(targets):
    with pytest.raises(WheelDestinationError):
        map_wheel_destination(
            targets,
            "example",
            "other-1.0.dist-info",
            "example.py",
        )


def test_deterministic_destinations(targets):
    first = package("example.py")
    second = other("other.py")

    assert verify_wheel_destinations(
        targets, (first, second)
    ) == verify_wheel_destinations(
        targets, (second, first)
    )


def test_no_files_created(targets):
    root = targets.environment_root

    before = sorted(
        str(path)
        for path in root.rglob("*")
    )

    verify_wheel_destinations(
        targets,
        (package("example/__init__.py"),),
    )

    after = sorted(
        str(path)
        for path in root.rglob("*")
    )

    assert before == after


def test_no_execution_or_network(targets, monkeypatch):
    import subprocess
    import socket
    import os

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    verify_wheel_destinations(
        targets,
        (package("example.py"),),
    )

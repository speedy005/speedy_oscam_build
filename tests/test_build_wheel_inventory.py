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


@pytest.fixture
def inventory_fixture(tmp_path):
    root = tmp_path / ".venv"

    short = (
        f"{sys.version_info.major}."
        f"{sys.version_info.minor}"
    )

    (
        root / "lib" / f"python{short}" / "site-packages"
    ).mkdir(parents=True)

    (root / "bin").mkdir()

    targets = validate_bootstrap_targets(
        root,
        tuple(sys.version_info[:3]),
    )

    wheels = tmp_path / "wheelhouse"
    wheels.mkdir(mode=0o700)

    return targets, wheels


def test_verified_inventory(inventory_fixture):
    _, root = inventory_fixture

    result = inspect_verified_inventory(
        *create_inventory_wheel(root)
    )

    assert result.package == "example"
    assert result.version == "1.0"
    assert result.dist_info == "example-1.0.dist-info"
    assert result.purelib is True

    assert result.members == (
        "example-1.0.dist-info/METADATA",
        "example-1.0.dist-info/RECORD",
        "example-1.0.dist-info/WHEEL",
        "example/__init__.py",
    )

    assert result.archive_hash_verified is True
    assert result.record_contents_verified is True
    assert result.installation_authorized is False


def test_installation_inventory_flags(inventory_fixture):
    targets, root = inventory_fixture

    result = verify_installation_inventory(
        targets,
        (create_inventory_wheel(root),),
    )

    assert result.archive_hashes_verified is True
    assert result.record_contents_verified is True
    assert result.member_inventory_verified is True
    assert result.static_destinations_verified is True
    assert result.generated_scripts_verified is False
    assert result.authenticity_verified is False
    assert result.runtime_scheme_verified is False
    assert result.filesystem_isolation_verified is False
    assert result.installation_authorized is False
    assert result.network_authorized is False
    assert result.execution_performed is False

    assert len(result.destinations.destinations) == 4


def test_multiple_wheels(inventory_fixture):
    targets, root = inventory_fixture

    first = create_inventory_wheel(root)
    second = create_inventory_wheel(root, "other")

    result = verify_installation_inventory(
        targets,
        (first, second),
    )

    assert len(result.wheels) == 2
    assert len(result.destinations.destinations) == 8


def test_deterministic_inventory(inventory_fixture):
    targets, root = inventory_fixture

    first = create_inventory_wheel(root)
    second = create_inventory_wheel(root, "other")

    assert verify_installation_inventory(
        targets, (first, second)
    ) == verify_installation_inventory(
        targets, (second, first)
    )


def test_platform_category(inventory_fixture):
    _, root = inventory_fixture

    result = inspect_verified_inventory(
        *create_inventory_wheel(
            root,
            purelib=False,
        )
    )

    assert result.purelib is False


def test_directory_entries_excluded(inventory_fixture):
    _, root = inventory_fixture

    result = inspect_verified_inventory(
        *create_inventory_wheel(
            root,
            directory_entries=("example/",),
        )
    )

    assert "example/" not in result.members
    assert "example/__init__.py" in result.members


def test_wrong_hash(inventory_fixture):
    _, root = inventory_fixture

    path, wheel = create_inventory_wheel(root)

    with pytest.raises(WheelInventoryError):
        inspect_verified_inventory(
            path,
            replace(wheel, sha256="a" * 64),
        )


def test_wrong_size(inventory_fixture):
    _, root = inventory_fixture

    path, wheel = create_inventory_wheel(root)

    with pytest.raises(WheelInventoryError):
        inspect_verified_inventory(
            path,
            replace(wheel, size=wheel.size + 1),
        )


def test_invalid_record(inventory_fixture):
    _, root = inventory_fixture

    with pytest.raises(WheelInventoryError):
        inspect_verified_inventory(
            *create_inventory_wheel(
                root,
                invalid_record=True,
            )
        )


def test_modified_archive(inventory_fixture):
    _, root = inventory_fixture

    path, wheel = create_inventory_wheel(root)

    path.write_bytes(b"modified")

    with pytest.raises(WheelInventoryError):
        inspect_verified_inventory(path, wheel)


@pytest.mark.parametrize(
    "member",
    [
        "unexpected.pth",
        "sitecustomize.py",
        "usercustomize.py",
        "example/CON.txt",
        "example-1.0.data/data/pyvenv.cfg",
        "example-1.0.data/headers/example.h",
        "example-1.0.data/scripts/python",
        "example-1.0.data/scripts/activate",
        "example-1.0.data/scripts/nested/tool",
    ],
)
def test_archive_prohibited_destinations(
    inventory_fixture, member
):
    targets, root = inventory_fixture

    wheel = create_inventory_wheel(
        root,
        members={member: b"fixture"},
    )

    with pytest.raises(WheelInventoryError):
        verify_installation_inventory(
            targets, (wheel,)
        )


@pytest.mark.parametrize(
    "signature",
    ["RECORD.jws", "RECORD.p7s"],
)
def test_unsupported_record_signature(
    inventory_fixture, signature
):
    _, root = inventory_fixture

    wheel = create_inventory_wheel(
        root,
        members={
            "example-1.0.dist-info/" + signature:
                b"fixture",
        },
    )

    with pytest.raises(WheelInventoryError):
        inspect_verified_inventory(*wheel)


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
def test_actual_archive_collisions(
    inventory_fixture, first, second
):
    targets, root = inventory_fixture

    wheels = (
        create_inventory_wheel(
            root,
            members={first: b"first"},
        ),
        create_inventory_wheel(
            root,
            "other",
            members={second: b"second"},
        ),
    )

    with pytest.raises(WheelInventoryError):
        verify_installation_inventory(
            targets, wheels
        )


def test_internal_archive_collision(inventory_fixture):
    targets, root = inventory_fixture

    wheel = create_inventory_wheel(
        root,
        members={
            "example.py": b"first",
            "example-1.0.data/purelib/example.py":
                b"second",
        },
    )

    with pytest.raises(WheelInventoryError):
        verify_installation_inventory(
            targets, (wheel,)
        )


def test_existing_destination(inventory_fixture):
    targets, root = inventory_fixture

    existing = targets.purelib / "example.py"
    existing.write_bytes(b"preserve")

    wheel = create_inventory_wheel(
        root,
        members={"example.py": b"replacement"},
    )

    with pytest.raises(WheelInventoryError):
        verify_installation_inventory(
            targets, (wheel,)
        )

    assert existing.read_bytes() == b"preserve"


def test_duplicate_package(inventory_fixture):
    targets, root = inventory_fixture

    wheel = create_inventory_wheel(root)

    with pytest.raises(WheelInventoryError):
        verify_installation_inventory(
            targets, (wheel, wheel)
        )


def test_inventory_file_limit(
    inventory_fixture, monkeypatch
):
    _, root = inventory_fixture

    wheel = create_inventory_wheel(root)

    monkeypatch.setattr(
        module,
        "MAX_INVENTORY_FILES",
        1,
    )

    with pytest.raises(WheelInventoryError):
        inspect_verified_inventory(*wheel)


def test_combined_inventory_limit(
    inventory_fixture, monkeypatch
):
    targets, root = inventory_fixture

    wheels = (
        create_inventory_wheel(root),
        create_inventory_wheel(root, "other"),
    )

    monkeypatch.setattr(
        module,
        "MAX_INVENTORY_FILES",
        7,
    )

    with pytest.raises(WheelInventoryError):
        verify_installation_inventory(
            targets, wheels
        )


def test_inventory_wheel_limit(
    inventory_fixture, monkeypatch
):
    targets, root = inventory_fixture

    wheels = (
        create_inventory_wheel(root),
        create_inventory_wheel(root, "other"),
    )

    monkeypatch.setattr(
        module,
        "MAX_INVENTORY_WHEELS",
        1,
    )

    with pytest.raises(WheelInventoryError):
        verify_installation_inventory(
            targets, wheels
        )


@pytest.mark.parametrize(
    "value",
    [None, {}, [], (), "invalid", 123],
)
def test_invalid_inventory(inventory_fixture, value):
    targets, _ = inventory_fixture

    with pytest.raises(WheelInventoryError):
        verify_installation_inventory(
            targets, value
        )


@pytest.mark.parametrize(
    "value",
    [None, {}, [], (), ("invalid",), 123],
)
def test_invalid_specification(
    inventory_fixture, value
):
    targets, _ = inventory_fixture

    with pytest.raises(WheelInventoryError):
        verify_installation_inventory(
            targets, (value,)
        )


def test_relative_wheel_path(inventory_fixture):
    _, root = inventory_fixture

    path, wheel = create_inventory_wheel(root)

    with pytest.raises(WheelInventoryError):
        inspect_verified_inventory(
            Path(path.name), wheel
        )


def test_inventory_revalidation(
    inventory_fixture, monkeypatch
):
    targets, root = inventory_fixture

    wheel = create_inventory_wheel(root)

    original = module.inspect_verified_inventory
    calls = []

    def tracked(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(
        module,
        "inspect_verified_inventory",
        tracked,
    )

    verify_installation_inventory(
        targets, (wheel,)
    )

    assert len(calls) == 2


def test_changed_archive_during_mapping(
    inventory_fixture, monkeypatch
):
    targets, root = inventory_fixture

    wheel = create_inventory_wheel(root)

    original = module.verify_wheel_destinations

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        wheel[0].write_bytes(b"modified")
        return result

    monkeypatch.setattr(
        module,
        "verify_wheel_destinations",
        changed,
    )

    with pytest.raises(WheelInventoryError):
        verify_installation_inventory(
            targets, (wheel,)
        )


def test_no_execution_or_network(
    inventory_fixture, monkeypatch
):
    import subprocess
    import socket
    import os

    targets, root = inventory_fixture

    wheel = create_inventory_wheel(root)

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    verify_installation_inventory(
        targets, (wheel,)
    )


def test_no_installation_files(inventory_fixture):
    targets, root = inventory_fixture

    wheel = create_inventory_wheel(root)

    before = sorted(
        str(path)
        for path in targets.environment_root.rglob("*")
    )

    verify_installation_inventory(
        targets, (wheel,)
    )

    after = sorted(
        str(path)
        for path in targets.environment_root.rglob("*")
    )

    assert before == after


def test_original_archive_preserved(inventory_fixture):
    targets, root = inventory_fixture

    path, wheel = create_inventory_wheel(root)

    content = path.read_bytes()
    timestamp = path.stat().st_mtime_ns

    verify_installation_inventory(
        targets, ((path, wheel),)
    )

    assert path.read_bytes() == content
    assert path.stat().st_mtime_ns == timestamp

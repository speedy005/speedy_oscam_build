from dataclasses import replace

from io import BytesIO, StringIO

from pathlib import Path

import base64

import csv

import hashlib

import sys

import zipfile

import pytest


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

import sys

import pytest

from installer import wheel_entry_points as module

from installer.wheel_entry_points import (
    WheelEntryPointError,
    parse_entry_points,
    inspect_wheel_entry_points,
    verify_entry_point_inventory,
)


def entry_document(name="example-tool"):
    return (
        "[console_scripts]\n"
        f"{name} = example.cli:main\n"
    ).encode("ascii")


def entry_wheel(root, name="example", raw=None):
    if raw is None:
        raw = entry_document()

    return create_inventory_wheel(
        root,
        name,
        members={
            f"{name}-1.0.dist-info/entry_points.txt":
                raw,
            f"{name}/__init__.py":
                b"raise RuntimeError('must not execute')\n",
        },
    )


def test_parse_console_script():
    entries = parse_entry_points(
        "example",
        entry_document(),
    )

    assert len(entries) == 1
    assert entries[0].name == "example-tool"
    assert entries[0].group == "console_scripts"
    assert entries[0].reference == "example.cli:main"


def test_parse_multiple_groups():
    entries = parse_entry_points(
        "example",
        b"[console_scripts]\n"
        b"example = example.cli:main\n"
        b"[gui_scripts]\n"
        b"example-gui = example.gui:main\n",
    )

    assert len(entries) == 2


def test_empty_entry_document():
    assert parse_entry_points("example", b"") == ()


@pytest.mark.parametrize(
    "raw",
    [
        b"invalid",
        b"[DEFAULT]\nname = example:main\n",
        b"[DEFAULT]\n",
        b"[console_scripts]\n"
        b"tool = example:main\n"
        b"tool = example:other\n",
        b"[console_scripts]\n"
        b"Tool = example:main\n"
        b"tool = example:other\n",
        b"[console_scripts]\n"
        b"tool = example:main\n"
        b"[console_scripts]\n"
        b"other = example:main\n",
        b"[console_scripts]\n../tool = example:main\n",
        b"[console_scripts]\n/tool = example:main\n",
        b"[console_scripts]\ntool/path = example:main\n",
        b"[console_scripts]\ntool. = example:main\n",
        b"[console_scripts]\ntool = example\n",
        b"[console_scripts]\ntool = example:main()\n",
        b"[console_scripts]\ntool = example:main;evil\n",
        b"[console_scripts]\ntool = example:main [extra]\n",
        b"[console_scripts]\ntool = example:main\n"
        b"    another_line\n",
        b"[invalid group]\ntool = example:main\n",
        b"[console_scripts]\ntool = example:main\x00\n",
        b"\xff",
    ],
)
def test_invalid_entry_documents(raw):
    with pytest.raises(WheelEntryPointError):
        parse_entry_points("example", raw)


@pytest.mark.parametrize(
    "raw",
    [None, "", [], {}, 123],
)
def test_invalid_document_type(raw):
    with pytest.raises(WheelEntryPointError):
        parse_entry_points("example", raw)


def test_document_size_limit(monkeypatch):
    monkeypatch.setattr(
        module,
        "MAX_ENTRY_POINT_BYTES",
        1,
    )

    with pytest.raises(WheelEntryPointError):
        parse_entry_points(
            "example",
            entry_document(),
        )


def test_entry_count_limit(monkeypatch):
    monkeypatch.setattr(
        module,
        "MAX_ENTRY_POINTS",
        1,
    )

    with pytest.raises(WheelEntryPointError):
        parse_entry_points(
            "example",
            b"[console_scripts]\n"
            b"first = example:main\n"
            b"second = example:main\n",
        )


def test_archive_without_entry_points(inventory_fixture):
    _, root = inventory_fixture

    inventory, entries = inspect_wheel_entry_points(
        *create_inventory_wheel(root)
    )

    assert inventory.package == "example"
    assert entries == ()


def test_verified_archive_entry_points(inventory_fixture):
    _, root = inventory_fixture

    inventory, entries = inspect_wheel_entry_points(
        *entry_wheel(root)
    )

    assert inventory.package == "example"
    assert len(entries) == 1
    assert entries[0].name == "example-tool"


def test_generated_script_destination(inventory_fixture):
    targets, root = inventory_fixture

    result = verify_entry_point_inventory(
        targets,
        (entry_wheel(root),),
    )

    assert len(result.scripts) == 1

    assert result.scripts[0].destination == (
        targets.scripts / "example-tool"
    )

    assert result.metadata_verified is True
    assert result.static_script_destinations_verified is True
    assert result.collisions_checked is True
    assert result.generated_script_contents_verified is False
    assert result.runtime_scheme_verified is False
    assert result.authenticity_verified is False
    assert result.installation_authorized is False
    assert result.network_authorized is False
    assert result.execution_performed is False


def test_plugin_entry_point_no_script(inventory_fixture):
    targets, root = inventory_fixture

    wheel = entry_wheel(
        root,
        raw=(
            b"[example.plugins]\n"
            b"plugin = example.plugin:register\n"
        ),
    )

    result = verify_entry_point_inventory(
        targets, (wheel,)
    )

    assert len(result.entry_points) == 1
    assert result.scripts == ()


def test_gui_script_destination(inventory_fixture):
    targets, root = inventory_fixture

    wheel = entry_wheel(
        root,
        raw=(
            b"[gui_scripts]\n"
            b"example-gui = example.gui:main\n"
        ),
    )

    result = verify_entry_point_inventory(
        targets, (wheel,)
    )

    assert result.scripts[0].destination == (
        targets.scripts / "example-gui"
    )


@pytest.mark.parametrize(
    "name",
    [
        "python",
        "python3",
        "python3.14",
        "activate",
        "Activate.ps1",
        "deactivate",
        "CON",
        "NUL.txt",
        "COM1",
        "unexpected.pth",
        "sitecustomize.py",
    ],
)
def test_protected_script_names(
    inventory_fixture, name
):
    targets, root = inventory_fixture

    wheel = entry_wheel(
        root,
        raw=entry_document(name),
    )

    with pytest.raises(WheelEntryPointError):
        verify_entry_point_inventory(
            targets, (wheel,)
        )


@pytest.mark.parametrize(
    "first,second",
    [
        ("shared", "shared"),
        ("Shared", "shared"),
    ],
)
def test_cross_package_script_collision(
    inventory_fixture, first, second
):
    targets, root = inventory_fixture

    wheels = (
        entry_wheel(
            root,
            raw=entry_document(first),
        ),
        entry_wheel(
            root,
            "other",
            raw=entry_document(second),
        ),
    )

    with pytest.raises(WheelEntryPointError):
        verify_entry_point_inventory(
            targets, wheels
        )


def test_console_gui_collision(inventory_fixture):
    targets, root = inventory_fixture

    wheel = entry_wheel(
        root,
        raw=(
            b"[console_scripts]\n"
            b"tool = example.cli:main\n"
            b"[gui_scripts]\n"
            b"tool = example.gui:main\n"
        ),
    )

    with pytest.raises(WheelEntryPointError):
        verify_entry_point_inventory(
            targets, (wheel,)
        )


def test_archive_script_collision(inventory_fixture):
    targets, root = inventory_fixture

    wheel = create_inventory_wheel(
        root,
        members={
            "example-1.0.dist-info/entry_points.txt":
                entry_document(),
            "example-1.0.data/scripts/example-tool":
                b"fixture",
        },
    )

    with pytest.raises(WheelEntryPointError):
        verify_entry_point_inventory(
            targets, (wheel,)
        )


@pytest.mark.parametrize(
    "name",
    ["example-tool", "Example-Tool"],
)
def test_existing_script(inventory_fixture, name):
    targets, root = inventory_fixture

    existing = targets.scripts / name
    existing.write_bytes(b"preserve")

    with pytest.raises(WheelEntryPointError):
        verify_entry_point_inventory(
            targets, (entry_wheel(root),)
        )

    assert existing.read_bytes() == b"preserve"


def test_pip_versioned_scripts(inventory_fixture):
    targets, root = inventory_fixture

    wheel = entry_wheel(
        root,
        "pip",
        raw=(
            b"[console_scripts]\n"
            b"pip = pip._internal.cli.main:main\n"
        ),
    )

    result = verify_entry_point_inventory(
        targets, (wheel,)
    )

    major, minor = targets.python_version[:2]

    assert {
        script.name for script in result.scripts
    } == {
        "pip",
        f"pip{major}",
        f"pip{major}.{minor}",
    }


def test_pip_versioned_collision(inventory_fixture):
    targets, root = inventory_fixture

    pip = entry_wheel(
        root,
        "pip",
        raw=(
            b"[console_scripts]\n"
            b"pip = pip._internal.cli.main:main\n"
        ),
    )

    other = entry_wheel(
        root,
        "other",
        raw=entry_document(
            f"pip{sys.version_info.major}"
        ),
    )

    with pytest.raises(WheelEntryPointError):
        verify_entry_point_inventory(
            targets, (pip, other)
        )


def test_modified_entry_archive(inventory_fixture):
    _, root = inventory_fixture

    path, wheel = entry_wheel(root)

    path.write_bytes(b"modified")

    with pytest.raises(WheelEntryPointError):
        inspect_wheel_entry_points(path, wheel)


def test_deterministic_script_inventory(inventory_fixture):
    targets, root = inventory_fixture

    first = entry_wheel(
        root,
        raw=entry_document("first"),
    )

    second = entry_wheel(
        root,
        "other",
        raw=entry_document("second"),
    )

    assert verify_entry_point_inventory(
        targets, (first, second)
    ) == verify_entry_point_inventory(
        targets, (second, first)
    )


def test_no_generated_files(inventory_fixture):
    targets, root = inventory_fixture

    before = sorted(
        str(path)
        for path in targets.environment_root.rglob("*")
    )

    verify_entry_point_inventory(
        targets, (entry_wheel(root),)
    )

    after = sorted(
        str(path)
        for path in targets.environment_root.rglob("*")
    )

    assert before == after


def test_no_execution_or_network(
    inventory_fixture, monkeypatch
):
    import subprocess
    import socket
    import os

    targets, root = inventory_fixture
    wheel = entry_wheel(root)

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    verify_entry_point_inventory(
        targets, (wheel,)
    )




@pytest.mark.parametrize(
    "aliases",
    (
        ("pip3",),
        ("pip3", "pip3.14"),
        ("pip2", "pip2.7", "pip3.9"),
        ("pip3.14", "pip3"),
    ),
)
def test_pip_alias_normalization(
    inventory_fixture,
    aliases,
):
    targets, root = inventory_fixture

    reference = "pip._internal.cli.main:main"

    raw = (
        "[console_scripts]\n"
        + "pip = " + reference + "\n"
        + "".join(
            name + " = " + reference + "\n"
            for name in aliases
        )
    ).encode("ascii")

    wheel = entry_wheel(
        root,
        "pip",
        raw=raw,
    )

    result = verify_entry_point_inventory(
        targets,
        (wheel,),
    )

    major, minor = targets.python_version[:2]

    expected_names = {
        "pip",
        f"pip{major}",
        f"pip{major}.{minor}",
    }

    assert len(result.scripts) == 3

    assert {
        script.name for script in result.scripts
    } == expected_names

    assert {
        script.destination for script in result.scripts
    } == {
        targets.scripts / name
        for name in expected_names
    }

    assert all(
        script.package == "pip"
        and script.reference == reference
        for script in result.scripts
    )

    assert {
        entry.name for entry in result.entry_points
    } == {"pip", *aliases}

    assert len(result.entry_points) == (
        1 + len(aliases)
    )

    assert result.collisions_checked is True
    assert result.installation_authorized is False
    assert result.execution_performed is False


def test_pip_alias_normalization_conflicting_reference(
    inventory_fixture,
):
    targets, root = inventory_fixture

    wheel = entry_wheel(
        root,
        "pip",
        raw=(
            b"[console_scripts]\n"
            b"pip = pip._internal.cli.main:main\n"
            b"pip3 = pip.other:main\n"
        ),
    )

    with pytest.raises(
        WheelEntryPointError,
        match="Conflicting pip console alias",
    ):
        verify_entry_point_inventory(
            targets,
            (wheel,),
        )


@pytest.mark.parametrize(
    "collision_kind",
    (
        "foreign_package",
        "casefold",
        "gui_script",
        "archive_member",
        "existing_file",
    ),
)
def test_pip_alias_normalization_preserves_collisions(
    inventory_fixture,
    collision_kind,
):
    targets, root = inventory_fixture

    major, minor = targets.python_version[:2]

    alias = f"pip{major}"

    raw = (
        "[console_scripts]\n"
        "pip = pip._internal.cli.main:main\n"
        + alias
        + " = pip._internal.cli.main:main\n"
    ).encode("ascii")

    if collision_kind == "gui_script":
        raw += (
            "[gui_scripts]\n"
            + alias
            + " = pip._internal.cli.main:main\n"
        ).encode("ascii")

    pip = entry_wheel(
        root,
        "pip",
        raw=raw,
    )

    wheels = (pip,)

    if collision_kind == "foreign_package":
        wheels += (
            entry_wheel(
                root,
                "other",
                raw=entry_document(alias),
            ),
        )

    elif collision_kind == "casefold":
        wheels += (
            entry_wheel(
                root,
                "other",
                raw=entry_document(alias.upper()),
            ),
        )

    elif collision_kind == "archive_member":
        wheels += (
            create_inventory_wheel(
                root,
                members={
                    "example-1.0.data/scripts/" + alias:
                        b"fixture",
                },
            ),
        )

    elif collision_kind == "existing_file":
        existing = targets.scripts / alias
        existing.write_bytes(b"preserve")

    with pytest.raises(WheelEntryPointError):
        verify_entry_point_inventory(
            targets,
            wheels,
        )

    if collision_kind == "existing_file":
        assert existing.read_bytes() == b"preserve"


def test_generated_script_independent_simple_content():
    from pathlib import Path

    from installer.wheel_entry_points import (
        expected_generated_script_content,
    )

    interpreter = Path(
        "/tmp/speedy_oscam_build/.venv/bin/python"
    )

    content = expected_generated_script_content(
        interpreter,
        "pip._internal.cli.main:main",
    )

    expected = (
        b"#!/tmp/speedy_oscam_build/.venv/bin/python\n"
        b"# -*- coding: utf-8 -*-\n"
        b"import re\n"
        b"import sys\n"
        b"from pip._internal.cli.main import main\n"
        b"if __name__ == '__main__':\n"
        b"    sys.argv[0] = re.sub("
        b"r'(-script\\.pyw|\\.exe)?$', "
        b"'', sys.argv[0])\n"
        b"    sys.exit(main())\n"
    )

    assert content == expected


def test_generated_script_independent_long_interpreter():
    from pathlib import Path

    from installer.wheel_entry_points import (
        expected_generated_script_content,
    )

    interpreter = Path(
        "/tmp/" + "a" * 150
        + "/speedy_oscam_build/.venv/bin/python"
    )

    content = expected_generated_script_content(
        interpreter,
        "example:main",
    )

    expected_prefix = (
        b"#!/bin/sh\n"
        + b"\x27\x27\x27exec\x27 "
        + str(interpreter).encode("utf-8")
        + b' "$0" "$@"\n'
        + b"\x27 \x27\x27\x27\n"
    )

    assert content.startswith(expected_prefix)
    assert content.endswith(b"    sys.exit(main())\n")


def test_generated_script_independent_space_interpreter():
    from pathlib import Path

    from installer.wheel_entry_points import (
        expected_generated_script_content,
    )

    interpreter = Path(
        "/tmp/test space/.venv/bin/python"
    )

    content = expected_generated_script_content(
        interpreter,
        "example:main",
    )

    expected_prefix = (
        b"#!/bin/sh\n"
        b"\x27\x27\x27exec\x27 "
        b'"/tmp/test space/.venv/bin/python"'
        b' "$0" "$@"\n'
        b"\x27 \x27\x27\x27\n"
    )

    assert content.startswith(expected_prefix)


@pytest.mark.parametrize("length", [124, 125])
def test_generated_script_independent_shebang_boundary(
    length,
):
    from pathlib import Path

    from installer.wheel_entry_points import (
        expected_generated_script_content,
    )

    suffix = "/.venv/bin/python"

    interpreter = Path(
        "/" + "a" * (
            length - len(suffix) - 1
        ) + suffix
    )

    assert len(str(interpreter).encode()) == length

    content = expected_generated_script_content(
        interpreter,
        "example:main",
    )

    if length == 124:
        assert content.startswith(
            b"#!" + str(interpreter).encode() + b"\n"
        )
    else:
        assert content.startswith(b"#!/bin/sh\n")


def test_generated_script_independent_nested_callable():
    from pathlib import Path

    from installer.wheel_entry_points import (
        expected_generated_script_content,
    )

    content = expected_generated_script_content(
        Path("/tmp/.venv/bin/python"),
        "example.cli:Application.run",
    )

    assert b"from example.cli import Application\n" in content

    assert content.endswith(
        b"    sys.exit(Application.run())\n"
    )


@pytest.mark.parametrize(
    "reference",
    [
        "",
        "example",
        "example:",
        ":main",
        "example:main()",
        "example:main;other",
        "example:main\nimport os",
        "example:main:other",
        "example..cli:main",
        "example:class",
        "example:main [extra]",
    ],
)
def test_generated_script_independent_invalid_reference(
    reference,
):
    from pathlib import Path

    from installer.wheel_entry_points import (
        expected_generated_script_content,
        WheelEntryPointError,
    )

    with pytest.raises(WheelEntryPointError):
        expected_generated_script_content(
            Path("/tmp/.venv/bin/python"),
            reference,
        )


@pytest.mark.parametrize(
    "interpreter",
    [
        "relative/.venv/bin/python",
        "/tmp/bin/python",
        "/tmp/.venv/bin/python3",
        "/tmp/../other/.venv/bin/python",
        "/tmp/$HOME/.venv/bin/python",
        "/tmp/a'b/.venv/bin/python",
        '/tmp/a"b/.venv/bin/python',
        "/tmp/a\nb/.venv/bin/python",
        "/tmp/a;b/.venv/bin/python",
        "/tmp/a`b/.venv/bin/python",
    ],
)
def test_generated_script_independent_invalid_interpreter(
    interpreter,
):
    from pathlib import Path

    from installer.wheel_entry_points import (
        expected_generated_script_content,
        WheelEntryPointError,
    )

    with pytest.raises(WheelEntryPointError):
        expected_generated_script_content(
            Path(interpreter),
            "example:main",
        )


def test_generated_script_independent_integrity_record(
    tmp_path,
):
    import hashlib

    from installer.wheel_entry_points import (
        GeneratedScript,
        expected_generated_script_content,
        expected_generated_script_file,
    )

    root = tmp_path / ".venv"
    interpreter = root / "bin" / "python"

    script = GeneratedScript(
        package="example",
        name="example-cli",
        reference="example:main",
        destination=root / "bin" / "example-cli",
    )

    record = expected_generated_script_file(
        root,
        interpreter,
        script,
    )

    content = expected_generated_script_content(
        interpreter,
        script.reference,
    )

    assert record.relative_path == "bin/example-cli"
    assert record.size == len(content)
    assert record.sha256 == hashlib.sha256(
        content
    ).hexdigest()

    assert not root.exists()


@pytest.mark.parametrize(
    "tamper_kind",
    ["modified", "removed", "symlink", "hardlink"],
)
def test_generated_script_independent_file_integrity(
    tmp_path,
    tamper_kind,
):
    import os

    from installer.wheel_entry_points import (
        GeneratedScript,
        expected_generated_script_content,
        expected_generated_script_file,
    )

    from installer.installed_file_integrity import (
        InstalledFileError,
        verify_installed_files,
    )

    root = tmp_path / ".venv"
    scripts = root / "bin"

    scripts.mkdir(parents=True)

    interpreter = scripts / "python"
    destination = scripts / "example-cli"

    script = GeneratedScript(
        package="example",
        name="example-cli",
        reference="example:main",
        destination=destination,
    )

    content = expected_generated_script_content(
        interpreter,
        script.reference,
    )

    record = expected_generated_script_file(
        root,
        interpreter,
        script,
    )

    destination.write_bytes(content)
    destination.chmod(0o755)

    verified = verify_installed_files(
        root,
        (record,),
    )

    assert verified.verified_files == 1
    assert verified.verified_bytes == len(content)
    assert verified.expected_files_verified is True

    assert verified.generated_scripts_verified is False
    assert verified.complete_inventory_verified is False
    assert verified.production_authorized is False

    if tamper_kind == "modified":

        modified = content.replace(
            b"import re\n",
            b"import os\n",
            1,
        )

        assert len(modified) == len(content)

        destination.write_bytes(modified)

    elif tamper_kind == "removed":

        destination.unlink()

    elif tamper_kind == "symlink":

        other = tmp_path / "other"
        other.write_bytes(content)

        destination.unlink()
        destination.symlink_to(other)

    elif tamper_kind == "hardlink":

        os.link(
            destination,
            tmp_path / "hardlink",
        )

    with pytest.raises(InstalledFileError):
        verify_installed_files(
            root,
            (record,),
        )


def test_generated_script_independent_foreign_destination(
    tmp_path,
):
    from installer.wheel_entry_points import (
        GeneratedScript,
        expected_generated_script_file,
        WheelEntryPointError,
    )

    root = tmp_path / ".venv"

    script = GeneratedScript(
        package="example",
        name="example-cli",
        reference="example:main",
        destination=tmp_path / "foreign" / "example-cli",
    )

    with pytest.raises(WheelEntryPointError):
        expected_generated_script_file(
            root,
            root / "bin" / "python",
            script,
        )


@pytest.fixture
def generated_permission_fixture(tmp_path):

    from installer.wheel_entry_points import (
        GeneratedScript,
        expected_generated_script_content,
    )

    root = tmp_path / ".venv"
    scripts = root / "bin"

    scripts.mkdir(parents=True)

    root.chmod(0o700)
    scripts.chmod(0o700)

    interpreter = scripts / "python"

    script = GeneratedScript(
        package="example",
        name="example-cli",
        reference="example:main",
        destination=scripts / "example-cli",
    )

    content = expected_generated_script_content(
        interpreter,
        script.reference,
    )

    script.destination.write_bytes(content)
    script.destination.chmod(0o755)

    return root, interpreter, script, content


@pytest.mark.parametrize(
    "mode",
    [0o700, 0o750, 0o755],
)
def test_generated_script_permission_valid(
    generated_permission_fixture,
    mode,
):

    from installer.wheel_entry_points import (
        expected_generated_script_file,
        verify_generated_script_permissions,
    )

    root, interpreter, script, content = (
        generated_permission_fixture
    )

    script.destination.chmod(mode)

    result = verify_generated_script_permissions(
        root,
        interpreter,
        script,
    )

    assert result == expected_generated_script_file(
        root,
        interpreter,
        script,
    )


@pytest.mark.parametrize(
    "mode",
    [
        0o000,
        0o400,
        0o600,
        0o644,
        0o666,
        0o722,
        0o775,
        0o777,
        0o4755,
        0o2755,
        0o1755,
    ],
)
def test_generated_script_permission_invalid(
    generated_permission_fixture,
    mode,
):

    from installer.wheel_entry_points import (
        WheelEntryPointError,
        verify_generated_script_permissions,
    )

    root, interpreter, script, content = (
        generated_permission_fixture
    )

    script.destination.chmod(mode)

    with pytest.raises(
        WheelEntryPointError,
        match="permissions|read/execute",
    ):

        verify_generated_script_permissions(
            root,
            interpreter,
            script,
        )


@pytest.mark.parametrize(
    "tamper",
    [
        "modified",
        "missing",
        "symlink",
        "hardlink",
        "directory",
        "fifo",
        "bin_symlink",
        "bin_writable",
        "root_writable",
    ],
)
def test_generated_script_permission_tamper(
    generated_permission_fixture,
    tmp_path,
    tamper,
):

    import os

    from installer.wheel_entry_points import (
        WheelEntryPointError,
        verify_generated_script_permissions,
    )

    root, interpreter, script, content = (
        generated_permission_fixture
    )

    destination = script.destination

    if tamper == "modified":

        changed = content.replace(
            b"import re\n",
            b"import os\n",
            1,
        )

        assert changed != content
        assert len(changed) == len(content)

        destination.write_bytes(changed)

    elif tamper == "missing":

        destination.unlink()

    elif tamper == "symlink":

        other = tmp_path / "other"
        other.write_bytes(content)
        other.chmod(0o755)

        destination.unlink()
        destination.symlink_to(other)

    elif tamper == "hardlink":

        os.link(
            destination,
            tmp_path / "hardlink",
        )

    elif tamper == "directory":

        destination.unlink()
        destination.mkdir()

    elif tamper == "fifo":

        destination.unlink()
        os.mkfifo(destination)

    elif tamper == "bin_symlink":

        scripts = root / "bin"
        other = tmp_path / "foreign-bin"

        scripts.rename(other)

        scripts.symlink_to(
            other,
            target_is_directory=True,
        )

    elif tamper == "bin_writable":

        (root / "bin").chmod(0o777)

    elif tamper == "root_writable":

        root.chmod(0o777)

    with pytest.raises(WheelEntryPointError):

        verify_generated_script_permissions(
            root,
            interpreter,
            script,
        )


def test_generated_script_permission_foreign_owner(
    generated_permission_fixture,
    monkeypatch,
):

    import os

    from installer.wheel_entry_points import (
        WheelEntryPointError,
        verify_generated_script_permissions,
    )

    root, interpreter, script, content = (
        generated_permission_fixture
    )

    original_uid = os.geteuid()

    monkeypatch.setattr(
        os,
        "geteuid",
        lambda: original_uid + 1,
    )

    with pytest.raises(
        WheelEntryPointError,
        match="owner mismatch",
    ):

        verify_generated_script_permissions(
            root,
            interpreter,
            script,
        )

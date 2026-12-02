"""Fixed runtime probe command regression tests."""

import ast
import json
import sys
import sysconfig

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from installer.bootstrap_target import BootstrapTargets

from installer.runtime_scheme_probe import (
    PROBE_SOURCE,
    RuntimeSchemeProbeError,
    prepare_runtime_scheme_probe,
)

from installer.runtime_scheme_report import (
    decode_runtime_scheme_report,
)


@pytest.fixture
def targets(tmp_path):
    root = tmp_path / "program" / ".venv"
    site = root / "lib/python3.14/site-packages"

    return BootstrapTargets(
        environment_root=root,
        purelib=site,
        platlib=site,
        scripts=root / "bin",
        data=root,
        headers_root=root / "include",
        python_version=(3, 14, 4),
    )


def test_fixed_command(targets):
    command = prepare_runtime_scheme_probe(targets)

    assert type(command) is tuple

    assert command == (
        str(targets.environment_root / "bin/python"),
        "-I",
        "-B",
        "-c",
        PROBE_SOURCE,
    )

    assert "-S" not in command
    assert "-m" not in command


def test_command_is_repeatable(targets):
    assert (
        prepare_runtime_scheme_probe(targets)
        == prepare_runtime_scheme_probe(targets)
    )


@pytest.mark.parametrize(
    "value",
    [None, {}, object(), True, "targets"],
)
def test_invalid_targets(value):
    with pytest.raises(RuntimeSchemeProbeError):
        prepare_runtime_scheme_probe(value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("static_paths_verified", False),
        ("static_paths_verified", 1),
        ("installation_authorized", True),
        ("installation_authorized", 0),
    ],
)
def test_invalid_flags(targets, field, value):
    with pytest.raises(RuntimeSchemeProbeError):
        prepare_runtime_scheme_probe(
            replace(targets, **{field: value})
        )


@pytest.mark.parametrize(
    "root",
    [
        Path("/"),
        Path("relative/.venv"),
        Path("/tmp/not-venv"),
        Path("/tmp/../escape/.venv"),
        Path("//tmp/.venv"),
        Path("/tmp/bad\x00/.venv"),
        Path("/tmp/bad\n/.venv"),
        Path("/tmp/bad\r/.venv"),
        Path("/tmp/bad\x7f/.venv"),
        "/tmp/.venv",
        None,
    ],
)
def test_invalid_root(targets, root):
    with pytest.raises(RuntimeSchemeProbeError):
        prepare_runtime_scheme_probe(
            replace(targets, environment_root=root)
        )


@pytest.mark.parametrize(
    "version",
    [
        None,
        [],
        [3, 14, 4],
        (),
        (3, 14),
        (3, 14, 4, 0),
        (3, 10, 0),
        (4, 0, 0),
        (True, 14, 4),
        (3, 14, -1),
        (3, 14, 4.0),
    ],
)
def test_invalid_version(targets, version):
    with pytest.raises(RuntimeSchemeProbeError):
        prepare_runtime_scheme_probe(
            replace(targets, python_version=version)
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
@pytest.mark.parametrize(
    "destination",
    [
        Path("/usr"),
        Path("/tmp/foreign"),
        Path("relative"),
        None,
    ],
)
def test_invalid_destination(
    targets, field, destination
):
    with pytest.raises(RuntimeSchemeProbeError):
        prepare_runtime_scheme_probe(
            replace(
                targets,
                **{field: destination},
            )
        )


def test_fixed_probe_imports():
    tree = ast.parse(PROBE_SOURCE)

    imports = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }

    assert imports == {
        "json",
        "sys",
        "sysconfig",
    }

    assert not any(
        isinstance(node, ast.ImportFrom)
        for node in ast.walk(tree)
    )


@pytest.mark.parametrize(
    "scheme",
    ["venv", "posix_venv", "posix_prefix"],
)
def test_simulated_probe_output(
    targets, scheme, monkeypatch, capsys
):
    paths = {
        name: str(getattr(targets, name))
        for name in (
            "purelib",
            "platlib",
            "scripts",
            "data",
        )
    }

    paths["include"] = "/usr/include"
    paths["stdlib"] = "/usr/lib/python3.14"

    fake_sys = SimpleNamespace(
        executable=str(
            targets.environment_root / "bin/python"
        ),
        version_info=targets.python_version,
        stdout=sys.stdout,
    )

    fake_sysconfig = SimpleNamespace(
        get_paths=lambda: dict(paths),
        get_default_scheme=lambda: scheme,
    )

    import builtins

    original_import = builtins.__import__

    def simulated_import(
        name, globals=None, locals=None,
        fromlist=(), level=0,
    ):
        if name == "sys":
            return fake_sys

        if name == "sysconfig":
            return fake_sysconfig

        return original_import(
            name, globals, locals, fromlist, level
        )

    namespace = {
        "__builtins__": {
            "__import__": simulated_import,
            "list": list,
        },
    }

    exec(
        compile(
            PROBE_SOURCE,
            "<simulated-runtime-probe>",
            "exec",
        ),
        namespace,
    )

    captured = capsys.readouterr()

    assert captured.err == ""
    assert captured.out.count("\n") == 1

    report = json.loads(captured.out)

    assert report["version"] == 1
    assert report["scheme"] == scheme

    assert set(report["paths"]) == {
        "purelib",
        "platlib",
        "scripts",
        "data",
    }

    evidence = decode_runtime_scheme_report(
        captured.out.encode("utf-8"),
        targets,
    )

    assert evidence.destination_paths_match is True
    assert evidence.runtime_scheme_verified is False
    assert evidence.evidence_only is True
    assert evidence.installation_authorized is False
    assert evidence.execution_authorized is False
    assert evidence.network_authorized is False

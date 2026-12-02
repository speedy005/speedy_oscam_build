from dataclasses import replace
from pathlib import Path

import pytest

from installer.bootstrap_target import BootstrapTargets
from installer.runtime_scheme_verification import (
    RuntimeSchemeError,
    RuntimeSchemeEvidence,
    verify_reported_runtime_scheme,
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


@pytest.fixture
def report(targets):
    return {
        "interpreter": str(
            targets.environment_root / "bin/python"
        ),
        "python_version": targets.python_version,
        "scheme": "venv",
        "paths": {
            name: str(getattr(targets, name))
            for name in (
                "purelib", "platlib", "scripts", "data"
            )
        },
    }


@pytest.mark.parametrize(
    "scheme",
    ["venv", "posix_venv", "posix_prefix"],
)
def test_valid_scheme(targets, report, scheme):
    report["scheme"] = scheme

    result = verify_reported_runtime_scheme(
        targets, **report
    )

    assert type(result) is RuntimeSchemeEvidence
    assert result.destination_paths_match is True
    assert result.runtime_scheme_verified is False
    assert result.evidence_only is True
    assert result.installation_authorized is False
    assert result.execution_authorized is False
    assert result.network_authorized is False
    assert not targets.environment_root.exists()


@pytest.mark.parametrize(
    "name",
    ["purelib", "platlib", "scripts", "data"],
)
@pytest.mark.parametrize(
    "value",
    [
        None, True, False, 0, 1, "",
        "/", "/usr/lib", "/tmp/foreign",
        "relative", "/tmp/../foreign",
        "/tmp//foreign", "/tmp/foreign/",
        "//tmp/foreign", "/tmp/\x00foreign",
        "/tmp/\nforeign", "/tmp/\x7fforeign",
    ],
)
def test_invalid_destination(
    targets, report, name, value
):
    report["paths"][name] = value

    with pytest.raises(RuntimeSchemeError):
        verify_reported_runtime_scheme(
            targets, **report
        )


@pytest.mark.parametrize(
    "name",
    ["purelib", "platlib", "scripts", "data"],
)
def test_missing_destination(targets, report, name):
    del report["paths"][name]

    with pytest.raises(RuntimeSchemeError):
        verify_reported_runtime_scheme(
            targets, **report
        )


@pytest.mark.parametrize(
    "name",
    ["include", "platinclude", "stdlib", "unknown"],
)
def test_unexpected_destination(
    targets, report, name
):
    report["paths"][name] = "/usr/include"

    with pytest.raises(RuntimeSchemeError):
        verify_reported_runtime_scheme(
            targets, **report
        )


@pytest.mark.parametrize(
    "scheme",
    [
        None, True, False, 0, 1, "",
        "posix_user", "posix_local",
        "deb_system", "nt", "unknown",
    ],
)
def test_invalid_scheme(targets, report, scheme):
    report["scheme"] = scheme

    with pytest.raises(RuntimeSchemeError):
        verify_reported_runtime_scheme(
            targets, **report
        )


@pytest.mark.parametrize(
    "version",
    [
        None, True, "3.14.4",
        (3, 14), (3, 14, 5),
        (3, 10, 0), (2, 7, 0),
        (3, 14, True), (3, 14, -1),
        [3, 14, 4],
    ],
)
def test_invalid_version(targets, report, version):
    report["python_version"] = version

    with pytest.raises(RuntimeSchemeError):
        verify_reported_runtime_scheme(
            targets, **report
        )


@pytest.mark.parametrize(
    "interpreter",
    [
        None, True, "", "python",
        "/usr/bin/python",
        "/tmp/foreign/bin/python",
        "/tmp/../usr/bin/python",
    ],
)
def test_foreign_interpreter(
    targets, report, interpreter
):
    report["interpreter"] = interpreter

    with pytest.raises(RuntimeSchemeError):
        verify_reported_runtime_scheme(
            targets, **report
        )


@pytest.mark.parametrize(
    "field",
    [
        "purelib", "platlib", "scripts",
        "data", "headers_root",
    ],
)
def test_modified_bootstrap_target(
    targets, report, field
):
    modified = replace(
        targets, **{field: Path("/tmp/foreign")}
    )

    with pytest.raises(RuntimeSchemeError):
        verify_reported_runtime_scheme(
            modified, **report
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("static_paths_verified", False),
        ("static_paths_verified", 1),
        ("installation_authorized", True),
        ("installation_authorized", 0),
    ],
)
def test_invalid_target_state(
    targets, report, field, value
):
    modified = replace(
        targets, **{field: value}
    )

    with pytest.raises(RuntimeSchemeError):
        verify_reported_runtime_scheme(
            modified, **report
        )


def test_report_not_modified(targets, report):
    original = {
        **report,
        "paths": dict(report["paths"]),
    }

    first = verify_reported_runtime_scheme(
        targets, **report
    )

    second = verify_reported_runtime_scheme(
        targets, **report
    )

    assert first == second
    assert report == original
    assert targets.runtime_scheme_verified is False
    assert first.runtime_scheme_verified is False


def test_foreign_targets(report):
    with pytest.raises(RuntimeSchemeError):
        verify_reported_runtime_scheme(
            object(), **report
        )

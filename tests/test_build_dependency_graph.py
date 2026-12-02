from dataclasses import replace
import hashlib

import pytest

from installer import dependency_graph as module

from installer.dependency_graph import (
    DependencyGraphError,
    verify_dependency_graph,
)

from installer.wheel_metadata import WheelMetadata
from installer.wheel_record import VerifiedWheelRecord


REQUIREMENTS = b"example==1.0\n"


def record(
    name, version="1.0", dependencies=(), extras=()
):
    digest = hashlib.sha256(
        (name + "==" + version).encode("ascii")
    ).hexdigest()

    metadata = WheelMetadata(
        name=name,
        version=version,
        requires_python=">=3.11",
        requires_dist=tuple(dependencies),
        tags=("py3-none-any",),
        provides_extra=tuple(sorted(extras)),
    )

    return VerifiedWheelRecord(
        metadata=metadata,
        filename=f"{name}-{version}-py3-none-any.whl",
        sha256=digest,
        verified_files=("fixture.py",),
        verified_bytes=10,
    )


def lock_for(records):
    return "".join(
        (
            f"{item.metadata.name}"
            f"=={item.metadata.version} "
            f"--hash=sha256:{item.sha256}\n"
        )
        for item in records
    ).encode("ascii")


def verify(records, requirements=REQUIREMENTS):
    records = tuple(records)

    return verify_dependency_graph(
        requirements,
        lock_for(records),
        records,
    )


def test_direct_dependency():
    result = verify([record("example")])

    assert result.direct_packages == ("example",)
    assert result.indirect_packages == ()
    assert result.packages == ("example",)

    assert result.dependency_closure_verified is True
    assert result.installation_authorized is False
    assert result.network_authorized is False


def test_indirect_dependency():
    result = verify([
        record("example", dependencies=("helper>=1.0",)),
        record("helper"),
    ])

    assert result.indirect_packages == ("helper",)
    assert len(result.edges) == 1


def test_transitive_dependencies():
    result = verify([
        record("example", dependencies=("helper",)),
        record("helper", dependencies=("leaf",)),
        record("leaf"),
    ])

    assert result.indirect_packages == (
        "helper", "leaf"
    )


def test_multiple_direct_dependencies():
    result = verify(
        [
            record("example"),
            record("helper"),
        ],
        requirements=(
            b"example==1.0\nhelper==1.0\n"
        ),
    )

    assert result.direct_packages == (
        "example", "helper"
    )


def test_missing_dependency():
    with pytest.raises(
        DependencyGraphError,
        match="Missing required dependency",
    ):
        verify([
            record(
                "example",
                dependencies=("missing",),
            ),
        ])


def test_unused_dependency():
    with pytest.raises(
        DependencyGraphError,
        match="Unreachable locked dependencies",
    ):
        verify([
            record("example"),
            record("unused"),
        ])


@pytest.mark.parametrize(
    "specifier",
    [
        ">=1.0",
        "<=1.0",
        "==1.0",
        "!=2.0",
        "~=1.0",
        ">=0.5,<2.0",
        "==1.*",
    ],
)
def test_compatible_versions(specifier):
    result = verify([
        record(
            "example",
            dependencies=("helper" + specifier,),
        ),
        record("helper"),
    ])

    assert result.dependency_closure_verified


@pytest.mark.parametrize(
    "specifier",
    [
        ">1.0",
        "<1.0",
        "==2.0",
        "!=1.0",
        "~=2.0",
        ">=2.0,<3.0",
    ],
)
def test_version_conflicts(specifier):
    with pytest.raises(
        DependencyGraphError,
        match="Dependency version conflict",
    ):
        verify([
            record(
                "example",
                dependencies=("helper" + specifier,),
            ),
            record("helper"),
        ])


@pytest.mark.parametrize(
    "marker",
    [
        'python_version < "3.0"',
        'python_version >= "99.0"',
        'sys_platform == "win32"',
        'extra == "optional"',
    ],
)
def test_inactive_markers(marker):
    result = verify([
        record(
            "example",
            dependencies=("missing; " + marker,),
        ),
    ])

    assert result.indirect_packages == ()


@pytest.mark.parametrize(
    "marker",
    [
        'python_version >= "3.11"',
        'sys_platform == "linux"',
        'os_name == "posix"',
        'extra == ""',
    ],
)
def test_active_markers(marker):
    result = verify([
        record(
            "example",
            dependencies=("helper; " + marker,),
        ),
        record("helper"),
    ])

    assert result.indirect_packages == ("helper",)


def test_requested_extra():
    result = verify([
        record(
            "example",
            dependencies=("helper[feature]",),
        ),
        record(
            "helper",
            dependencies=(
                'leaf; extra == "feature"',
            ),
            extras=("feature",),
        ),
        record("leaf"),
    ])

    assert result.active_extras == (
        ("helper", ("feature",)),
    )

    assert "leaf" in result.packages


def test_multiple_extras():
    result = verify([
        record(
            "example",
            dependencies=("helper[first,second]",),
        ),
        record(
            "helper",
            dependencies=(
                'leaf; extra == "first"',
                'other; extra == "second"',
            ),
            extras=("first", "second"),
        ),
        record("leaf"),
        record("other"),
    ])

    assert result.active_extras == (
        ("helper", ("first", "second")),
    )


def test_missing_extra_dependency():
    with pytest.raises(DependencyGraphError):
        verify([
            record(
                "example",
                dependencies=("helper[feature]",),
            ),
            record(
                "helper",
                dependencies=(
                    'missing; extra == "feature"',
                ),
                extras=("feature",),
            ),
        ])


def test_cycle():
    result = verify([
        record("example", dependencies=("helper",)),
        record("helper", dependencies=("example",)),
    ])

    assert len(result.edges) == 2


def test_self_dependency():
    result = verify([
        record(
            "example",
            dependencies=("example>=1.0",),
        ),
    ])

    assert len(result.packages) == 1


def test_extra_cycle():
    result = verify([
        record(
            "example",
            dependencies=("helper[feature]",),
        ),
        record(
            "helper",
            dependencies=(
                'example; extra == "feature"',
            ),
            extras=("feature",),
        ),
    ])

    assert len(result.packages) == 2


def test_normalized_dependency_name():
    result = verify([
        record(
            "example",
            dependencies=("Helper_Package",),
        ),
        record("helper-package"),
    ])

    assert result.indirect_packages == (
        "helper-package",
    )


@pytest.mark.parametrize(
    "requirement",
    [
        "helper @ https://example.com/file.whl",
        "helper @ file:///tmp/file.whl",
        'helper @ https://example.com/x.whl; python_version < "3"',
        "!!!",
    ],
)
def test_invalid_dependency(requirement):
    with pytest.raises(DependencyGraphError):
        verify([
            record(
                "example",
                dependencies=(requirement,),
            ),
        ])


def test_wrong_digest():
    original = record("example")

    changed = replace(
        original,
        sha256="f" * 64,
    )

    with pytest.raises(
        DependencyGraphError,
        match="digest not present",
    ):
        verify_dependency_graph(
            REQUIREMENTS,
            lock_for([original]),
            (changed,),
        )


def test_wrong_version():
    original = record("example")

    changed = replace(
        original,
        metadata=replace(
            original.metadata,
            version="2.0",
        ),
    )

    with pytest.raises(
        DependencyGraphError,
        match="Wheel version mismatch",
    ):
        verify_dependency_graph(
            REQUIREMENTS,
            lock_for([original]),
            (changed,),
        )


def test_duplicate_records():
    first = record("example")
    second = record("helper")

    with pytest.raises(
        DependencyGraphError,
        match="Duplicate wheel record",
    ):
        verify_dependency_graph(
            REQUIREMENTS,
            lock_for([first, second]),
            (first, first),
        )


def test_missing_record():
    first = record("example")
    second = record("helper")

    with pytest.raises(DependencyGraphError):
        verify_dependency_graph(
            REQUIREMENTS,
            lock_for([first, second]),
            (first,),
        )


def test_unexpected_record():
    first = record("example")

    with pytest.raises(
        DependencyGraphError,
        match="Unexpected wheel record",
    ):
        verify_dependency_graph(
            REQUIREMENTS,
            lock_for([first]),
            (record("foreign"),),
        )


def test_unverified_record():
    original = record("example")

    changed = replace(
        original,
        record_contents_verified=False,
    )

    with pytest.raises(DependencyGraphError):
        verify([changed])


@pytest.mark.parametrize(
    "field",
    [
        "metadata_verified",
        "compatibility_verified",
    ],
)
def test_unverified_metadata(field):
    original = record("example")

    changed = replace(
        original,
        metadata=replace(
            original.metadata,
            **{field: False},
        ),
    )

    with pytest.raises(DependencyGraphError):
        verify([changed])


def test_edge_limit(monkeypatch):
    monkeypatch.setattr(
        module, "MAX_DEPENDENCY_EDGES", 0
    )

    with pytest.raises(DependencyGraphError):
        verify([
            record(
                "example",
                dependencies=("helper",),
            ),
            record("helper"),
        ])


def test_state_limit(monkeypatch):
    monkeypatch.setattr(
        module, "MAX_GRAPH_STATES", 1
    )

    with pytest.raises(DependencyGraphError):
        verify([
            record(
                "example",
                dependencies=("helper",),
            ),
            record("helper"),
        ])


def test_extra_limit(monkeypatch):
    monkeypatch.setattr(
        module, "MAX_EXTRAS_PER_PACKAGE", 0
    )

    with pytest.raises(DependencyGraphError):
        verify([
            record(
                "example",
                dependencies=("helper[feature]",),
            ),
            record("helper", extras=("feature",)),
        ])


def test_deterministic_graph():
    records = [
        record(
            "example",
            dependencies=("helper", "leaf"),
        ),
        record("helper"),
        record("leaf"),
    ]

    first = verify(records)
    second = verify(reversed(records))

    assert first.packages == second.packages
    assert first.edges == second.edges
    assert first.active_extras == second.active_extras


def test_lock_digest():
    records = (record("example"),)

    result = verify(records)

    assert result.lock_sha256 == hashlib.sha256(
        lock_for(records)
    ).hexdigest()

    assert result.requirements_sha256 == (
        hashlib.sha256(REQUIREMENTS).hexdigest()
    )


def test_no_execution_or_network(monkeypatch):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(
        subprocess, "run", forbidden
    )

    monkeypatch.setattr(
        subprocess, "Popen", forbidden
    )

    monkeypatch.setattr(
        socket, "create_connection", forbidden
    )

    verify([record("example")])



def test_undeclared_requested_extra():
    with pytest.raises(
        DependencyGraphError,
        match="undeclared extra",
    ):
        verify([
            record(
                "example",
                dependencies=("helper[missing]",),
            ),
            record("helper"),
        ])


def test_declared_extra_without_dependencies():
    result = verify([
        record(
            "example",
            dependencies=("helper[feature]",),
        ),
        record("helper", extras=("feature",)),
    ])

    assert result.active_extras == (
        ("helper", ("feature",)),
    )


def test_nested_declared_extras():
    result = verify([
        record(
            "example",
            dependencies=("helper[first]",),
        ),
        record(
            "helper",
            dependencies=(
                'leaf[second]; extra == "first"',
            ),
            extras=("first",),
        ),
        record(
            "leaf",
            dependencies=(
                'other; extra == "second"',
            ),
            extras=("second",),
        ),
        record("other"),
    ])

    assert result.active_extras == (
        ("helper", ("first",)),
        ("leaf", ("second",)),
    )


def test_nested_undeclared_extra():
    with pytest.raises(
        DependencyGraphError,
        match="undeclared extra",
    ):
        verify([
            record(
                "example",
                dependencies=("helper[first]",),
            ),
            record(
                "helper",
                dependencies=(
                    'leaf[missing]; extra == "first"',
                ),
                extras=("first",),
            ),
            record("leaf"),
        ])


def test_normalized_requested_extra():
    result = verify([
        record(
            "example",
            dependencies=("helper[My_Feature]",),
        ),
        record(
            "helper",
            extras=("my-feature",),
        ),
    ])

    assert result.active_extras == (
        ("helper", ("my-feature",)),
    )


def test_inactive_undeclared_extra():
    result = verify([
        record(
            "example",
            dependencies=(
                'helper[missing]; python_version >= "99"',
            ),
        ),
    ])

    assert result.packages == ("example",)


@pytest.mark.parametrize(
    "extras",
    [
        ("feature", "feature"),
        ("Feature",),
        ("invalid extra",),
        ("second", "first"),
    ],
)
def test_invalid_declared_graph_extras(extras):
    original = record("example")

    changed = replace(
        original,
        metadata=replace(
            original.metadata,
            provides_extra=extras,
        ),
    )

    with pytest.raises(DependencyGraphError):
        verify([changed])

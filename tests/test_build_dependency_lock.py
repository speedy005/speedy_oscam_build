import hashlib

import pytest

from installer.dependency_lock import (
    DependencyLockError,
    MAX_LOCK_BYTES,
    MAX_LOCK_PACKAGES,
    MAX_PACKAGE_HASHES,
    parse_dependency_lock,
    plan_locked_dependencies,
)


HASH_A = "a" * 64
HASH_B = "b" * 64
HASH_C = "c" * 64

REQUIREMENTS = (
    b"fastapi==0.163.2\n"
    b"pydantic==2.14.3\n"
    b"uvicorn==0.54.0\n"
)


def entry(name, version, *hashes):
    return (
        name + "==" + version + " "
        + " ".join(
            "--hash=sha256:" + digest
            for digest in hashes
        )
    ).encode("ascii")


@pytest.fixture
def lock_document():
    return b"\n".join([
        entry("fastapi", "0.163.2", HASH_A),
        entry("pydantic", "2.14.3", HASH_B),
        entry("uvicorn", "0.54.0", HASH_C),
        entry("example-indirect", "1.0.0", HASH_A),
    ]) + b"\n"


def test_valid_lock(lock_document):
    result = parse_dependency_lock(lock_document)

    assert len(result.packages) == 4

    assert result.sha256 == hashlib.sha256(
        lock_document
    ).hexdigest()


def test_complete_plan(lock_document):
    result = plan_locked_dependencies(
        REQUIREMENTS,
        lock_document,
    )

    assert result.direct_dependencies_verified is True
    assert result.dependency_closure_verified is False
    assert result.package_contents_verified is False
    assert result.installation_authorized is False
    assert result.network_authorized is False


def test_indirect_dependency_retained(lock_document):
    result = plan_locked_dependencies(
        REQUIREMENTS,
        lock_document,
    )

    assert any(
        package.name == "example-indirect"
        for package in result.lock.packages
    )


def test_multiple_hashes():
    result = parse_dependency_lock(
        entry("example", "1.0", HASH_B, HASH_A)
    )

    assert result.packages[0].hashes == (
        HASH_A,
        HASH_B,
    )


def test_uppercase_hash_normalized():
    result = parse_dependency_lock(
        entry("example", "1.0", HASH_A.upper())
    )

    assert result.packages[0].hashes == (HASH_A,)


def test_package_name_normalization():
    result = parse_dependency_lock(
        entry("Example_Package.Name", "1.0", HASH_A)
    )

    assert result.packages[0].name == (
        "example-package-name"
    )


def test_comments_and_blank_lines():
    result = parse_dependency_lock(
        b"# Test comment\n\n"
        + entry("example", "1.0", HASH_A)
        + b"\n"
    )

    assert len(result.packages) == 1


def test_windows_line_endings(lock_document):
    result = parse_dependency_lock(
        lock_document.replace(b"\n", b"\r\n")
    )

    assert len(result.packages) == 4


def test_deterministic_canonical_document(lock_document):
    first = plan_locked_dependencies(
        REQUIREMENTS,
        lock_document,
    )

    second = plan_locked_dependencies(
        REQUIREMENTS,
        b"\n".join(
            reversed(lock_document.splitlines())
        ),
    )

    assert first.canonical_document == (
        second.canonical_document
    )


def test_canonical_roundtrip(lock_document):
    result = plan_locked_dependencies(
        REQUIREMENTS,
        lock_document,
    )

    parsed = parse_dependency_lock(
        result.canonical_document
    )

    assert parsed.packages == result.lock.packages


def test_requirements_digest(lock_document):
    result = plan_locked_dependencies(
        REQUIREMENTS,
        lock_document,
    )

    assert result.requirements_sha256 == (
        hashlib.sha256(REQUIREMENTS).hexdigest()
    )


@pytest.mark.parametrize(
    "name",
    ["fastapi", "pydantic", "uvicorn"],
)
def test_missing_direct_dependency(
    lock_document, name
):
    modified = b"\n".join(
        line
        for line in lock_document.splitlines()
        if not line.startswith(
            name.encode("ascii") + b"=="
        )
    )

    with pytest.raises(
        DependencyLockError,
        match="Missing locked dependency",
    ):
        plan_locked_dependencies(
            REQUIREMENTS,
            modified,
        )


@pytest.mark.parametrize(
    "old,new",
    [
        (b"fastapi==0.163.2", b"fastapi==0.163.1"),
        (b"pydantic==2.14.3", b"pydantic==2.14.4"),
        (b"uvicorn==0.54.0", b"uvicorn==0.55.0"),
    ],
)
def test_version_mismatch(lock_document, old, new):
    with pytest.raises(
        DependencyLockError,
        match="Locked version mismatch",
    ):
        plan_locked_dependencies(
            REQUIREMENTS,
            lock_document.replace(old, new),
        )


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        b"",
        b"# Comment only",
        b"x" * (MAX_LOCK_BYTES + 1),
        bytes([255]),
        b"example==1.0",
        b"example==1.0\x00",
        b"example==1.0\x7f",
        b"example>=1.0",
        b"example==1.*",
        b"example==1.0rc1",
        b"example[extra]==1.0",
        b"example @ https://example.com/file.whl",
        b"--index-url https://example.com",
        b"--extra-index-url https://example.com",
        b"--trusted-host example.com",
        b"--find-links /tmp/packages",
        b"-r other.txt",
        b"-e ./package",
        b"example==1.0 --hash=md5:1234",
        b"example==1.0 --hash=sha256:1234",
        entry("example", "1.0", "g" * 64),
        entry("example", "1.0", "0" * 64),
        entry("example", "1.0", "a" * 65),
        entry("example", "1.0", HASH_A, HASH_A),
        entry("example", "1.0", HASH_A, HASH_A.upper()),
        entry("pip", "25.0", HASH_A),
        entry("setuptools", "80.0", HASH_A),
        entry("wheel", "1.0", HASH_A),
        entry("example", "1.0", HASH_A) + b" --no-deps",
        entry("example", "1.0", HASH_A)
        + b"\n"
        + entry("Example", "2.0", HASH_B),
        entry("example_package", "1.0", HASH_A)
        + b"\n"
        + entry("example-package", "1.0", HASH_B),
    ],
)
def test_invalid_lock_documents(raw):
    with pytest.raises(DependencyLockError):
        parse_dependency_lock(raw)


def test_package_limit():
    raw = b"\n".join(
        entry(
            f"package-{index}",
            "1.0",
            HASH_A,
        )
        for index in range(MAX_LOCK_PACKAGES + 1)
    )

    with pytest.raises(DependencyLockError):
        parse_dependency_lock(raw)


def test_hash_limit():
    raw = entry(
        "example",
        "1.0",
        *(
            f"{index + 1:064x}"
            for index in range(MAX_PACKAGE_HASHES + 1)
        ),
    )

    with pytest.raises(DependencyLockError):
        parse_dependency_lock(raw)


@pytest.mark.parametrize(
    "requirements",
    [
        b"",
        b"fastapi>=1.0",
        b"--index-url https://example.com",
    ],
)
def test_invalid_direct_requirements(
    lock_document, requirements
):
    with pytest.raises(DependencyLockError):
        plan_locked_dependencies(
            requirements,
            lock_document,
        )


def test_no_execution_or_network(
    lock_document, monkeypatch
):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail(
            "Execution or network prohibited."
        )

    monkeypatch.setattr(
        subprocess, "run", forbidden
    )

    monkeypatch.setattr(
        subprocess, "Popen", forbidden
    )

    monkeypatch.setattr(
        socket, "create_connection", forbidden
    )

    result = plan_locked_dependencies(
        REQUIREMENTS,
        lock_document,
    )

    assert result.installation_authorized is False

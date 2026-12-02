from dataclasses import replace
from io import BytesIO, StringIO
import base64
import csv
import hashlib
import zipfile

import pytest

from installer import package_verification as module

from installer.package_verification import (
    PackageVerificationError,
    verify_package_set,
)


REQUIREMENTS = b"example==1.0\n"


def digest(content):
    return hashlib.sha256(content).hexdigest()


def record_digest(content):
    return (
        "sha256="
        + base64.urlsafe_b64encode(
            hashlib.sha256(content).digest()
        ).decode("ascii").rstrip("=")
    )


def create_wheel(
    root,
    name,
    *,
    version="1.0",
    dependencies=(),
    tag="py3-none-any",
    invalid_record=False,
):
    distribution = name.replace("-", "_")
    info = f"{distribution}-{version}.dist-info"

    metadata = (
        "Metadata-Version: 2.1\n"
        f"Name: {name}\n"
        f"Version: {version}\n"
        "Requires-Python: >=3.11\n"
    )

    for dependency in dependencies:
        metadata += (
            f"Requires-Dist: {dependency}\n"
        )

    files = {
        info + "/METADATA": (
            metadata + "\n"
        ).encode("ascii"),
        info + "/WHEEL": (
            "Wheel-Version: 1.0\n"
            "Root-Is-Purelib: true\n"
            f"Tag: {tag}\n\n"
        ).encode("ascii"),
        distribution + "/__init__.py": (
            b"# Synthetic test package\n"
        ),
    }

    record_name = info + "/RECORD"

    rows = [
        [
            filename,
            record_digest(content),
            str(len(content)),
        ]
        for filename, content in files.items()
    ]

    rows.append([record_name, "", ""])

    if invalid_record:
        rows[0][1] = "sha256=invalid"

    output = StringIO(newline="")

    csv.writer(
        output,
        lineterminator="\n",
    ).writerows(rows)

    files[record_name] = (
        output.getvalue().encode("utf-8")
    )

    buffer = BytesIO()

    with zipfile.ZipFile(
        buffer,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:
        for filename, content in files.items():
            archive.writestr(filename, content)

    raw = buffer.getvalue()

    path = root / (
        f"{distribution}-{version}-{tag}.whl"
    )

    path.write_bytes(raw)
    path.chmod(0o600)

    return (
        f"{name}=={version} "
        f"--hash=sha256:{digest(raw)}\n"
    ).encode("ascii")


@pytest.fixture
def storage(tmp_path):
    root = tmp_path / "wheelhouse"
    root.mkdir(mode=0o700)

    lock = create_wheel(root, "example")

    return root, lock


def verify(storage, **kwargs):
    root, lock = storage

    return verify_package_set(
        root,
        REQUIREMENTS,
        lock,
        **kwargs,
    )


def test_complete_verification(storage):
    result = verify(storage)

    assert result.package_hashes_verified is True
    assert result.wheel_metadata_verified is True
    assert result.compatibility_verified is True
    assert result.record_contents_verified is True
    assert result.dependency_closure_verified is True

    assert result.release_authentication_verified is False
    assert result.installation_authorized is False
    assert result.network_authorized is False


def test_package_identity(storage):
    result = verify(storage)

    assert result.graph.packages == ("example",)
    assert len(result.records) == 1

    assert result.records[0].sha256 == (
        result.storage.wheels[0].sha256
    )


def test_document_identity(storage):
    result = verify(storage)

    assert result.graph.lock_sha256 == (
        result.storage.lock_sha256
    )

    assert result.graph.requirements_sha256 == (
        digest(REQUIREMENTS)
    )


def test_canonical_lock(storage):
    result = verify(storage)

    assert result.canonical_lock == storage[1]


def test_python_identity(storage):
    import sys

    result = verify(storage)

    assert result.python_version == (
        tuple(sys.version_info[:3])
    )

    assert result.platform == sys.platform


def test_indirect_dependency(storage):
    root, _ = storage

    lock = create_wheel(
        root,
        "example",
        dependencies=("helper>=1.0",),
    )

    lock += create_wheel(root, "helper")

    result = verify((root, lock))

    assert result.graph.packages == (
        "example", "helper"
    )

    assert result.graph.indirect_packages == (
        "helper",
    )


def test_transitive_dependency(storage):
    root, _ = storage

    lock = create_wheel(
        root,
        "example",
        dependencies=("helper",),
    )

    lock += create_wheel(
        root,
        "helper",
        dependencies=("leaf",),
    )

    lock += create_wheel(root, "leaf")

    result = verify((root, lock))

    assert len(result.records) == 3


def test_dependency_cycle(storage):
    root, _ = storage

    lock = create_wheel(
        root,
        "example",
        dependencies=("helper",),
    )

    lock += create_wheel(
        root,
        "helper",
        dependencies=("example",),
    )

    result = verify((root, lock))

    assert len(result.graph.edges) == 2


def test_missing_dependency(storage):
    root, _ = storage

    lock = create_wheel(
        root,
        "example",
        dependencies=("missing",),
    )

    with pytest.raises(PackageVerificationError):
        verify((root, lock))


def test_unused_dependency(storage):
    root, lock = storage

    lock += create_wheel(root, "unused")

    with pytest.raises(PackageVerificationError):
        verify((root, lock))


def test_dependency_version_conflict(storage):
    root, _ = storage

    lock = create_wheel(
        root,
        "example",
        dependencies=("helper>=2.0",),
    )

    lock += create_wheel(root, "helper")

    with pytest.raises(PackageVerificationError):
        verify((root, lock))


def test_inactive_marker(storage):
    root, _ = storage

    lock = create_wheel(
        root,
        "example",
        dependencies=(
            'missing; python_version >= "99"',
        ),
    )

    assert verify(
        (root, lock)
    ).graph.packages == ("example",)


def test_invalid_record(storage):
    root, _ = storage

    lock = create_wheel(
        root,
        "example",
        invalid_record=True,
    )

    with pytest.raises(PackageVerificationError):
        verify((root, lock))


def test_incompatible_wheel(storage):
    root, _ = storage

    for path in root.iterdir():
        path.unlink()

    lock = create_wheel(
        root,
        "example",
        tag="cp299-cp299-linux_x86_64",
    )

    with pytest.raises(PackageVerificationError):
        verify((root, lock))


def test_modified_wheel(storage):
    root, _ = storage

    path = next(root.iterdir())
    path.write_bytes(b"modified")

    with pytest.raises(PackageVerificationError):
        verify(storage)


def test_missing_wheel(storage):
    root, _ = storage

    next(root.iterdir()).unlink()

    with pytest.raises(PackageVerificationError):
        verify(storage)


def test_invalid_lock(storage):
    with pytest.raises(PackageVerificationError):
        verify((storage[0], b"invalid"))


def test_wrong_direct_requirements(storage):
    root, lock = storage

    with pytest.raises(PackageVerificationError):
        verify_package_set(
            root,
            b"example==2.0\n",
            lock,
        )


@pytest.mark.parametrize(
    "callback",
    [False, 123, "invalid", []],
)
def test_invalid_callback(storage, callback):
    with pytest.raises(PackageVerificationError):
        verify(storage, progress=callback)


@pytest.mark.parametrize(
    "root",
    [None, "", "relative", 123],
)
def test_invalid_storage_path(storage, root):
    with pytest.raises(PackageVerificationError):
        verify_package_set(
            root,
            REQUIREMENTS,
            storage[1],
        )


def test_progress_sequence(storage):
    events = []

    verify(
        storage,
        progress=lambda *event: events.append(event),
    )

    assert events == [
        ("dependency_lock_verification", None, None),
        ("wheel_storage_verification", None, None),
        ("wheel_record_verification", 0, 1),
        ("wheel_record_verification", 1, 1),
        ("dependency_graph_verification", None, None),
        ("wheel_storage_revalidation", None, None),
    ]


def test_storage_revalidated(storage, monkeypatch):
    original = module.verify_wheel_storage
    calls = []

    def tracked(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(
        module,
        "verify_wheel_storage",
        tracked,
    )

    verify(storage)

    assert len(calls) == 2


def test_modified_during_progress(storage):
    root, _ = storage

    def progress(stage, current, total):
        if stage == "wheel_storage_revalidation":
            next(root.iterdir()).write_bytes(
                b"changed"
            )

    with pytest.raises(PackageVerificationError):
        verify(storage, progress=progress)


def test_changed_storage_result(
    storage, monkeypatch
):
    original = module.verify_wheel_storage
    calls = []

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(True)

        if len(calls) == 2:
            return replace(
                result,
                total_bytes=result.total_bytes + 1,
            )

        return result

    monkeypatch.setattr(
        module,
        "verify_wheel_storage",
        changed,
    )

    with pytest.raises(
        PackageVerificationError,
        match="storage changed",
    ):
        verify(storage)


def test_wrong_storage_document(
    storage, monkeypatch
):
    original = module.verify_wheel_storage

    def changed(*args, **kwargs):
        return replace(
            original(*args, **kwargs),
            lock_sha256="f" * 64,
        )

    monkeypatch.setattr(
        module,
        "verify_wheel_storage",
        changed,
    )

    with pytest.raises(
        PackageVerificationError,
        match="document identity mismatch",
    ):
        verify(storage)


def test_wrong_record_identity(
    storage, monkeypatch
):
    original = module.verify_wheel_record

    def changed(*args, **kwargs):
        return replace(
            original(*args, **kwargs),
            sha256="f" * 64,
        )

    monkeypatch.setattr(
        module,
        "verify_wheel_record",
        changed,
    )

    with pytest.raises(
        PackageVerificationError,
        match="Wheel verification identity mismatch",
    ):
        verify(storage)


def test_wrong_graph_identity(
    storage, monkeypatch
):
    original = module.verify_dependency_graph

    def changed(*args, **kwargs):
        return replace(
            original(*args, **kwargs),
            lock_sha256="f" * 64,
        )

    monkeypatch.setattr(
        module,
        "verify_dependency_graph",
        changed,
    )

    with pytest.raises(
        PackageVerificationError,
        match="graph identity mismatch",
    ):
        verify(storage)


def test_no_execution_or_network(
    storage, monkeypatch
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

    verify(storage)


def test_read_only_verification(storage):
    root, _ = storage

    path = next(root.iterdir())

    raw = path.read_bytes()
    before = path.stat()

    verify(storage)

    after = path.stat()

    assert before.st_mtime_ns == after.st_mtime_ns
    assert before.st_ctime_ns == after.st_ctime_ns
    assert path.read_bytes() == raw


def test_runtime_data_preserved(storage, tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    marker = runtime / "settings.json"
    marker.write_bytes(b"preserve")

    verify(storage)

    assert marker.read_bytes() == b"preserve"

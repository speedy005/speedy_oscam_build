import hashlib
import os

import pytest

from installer import wheel_storage as module

from installer.wheel_storage import (
    WheelStorageError,
    parse_wheel_filename,
    verify_wheel_storage,
)


REQUIREMENTS = b"example==1.2.3\n"
FILENAME = "example-1.2.3-py3-none-any.whl"
CONTENT = b"synthetic wheel verification fixture"


def digest(content):
    return hashlib.sha256(content).hexdigest()


def lock_entry(name, version, content):
    return (
        f"{name}=={version} "
        f"--hash=sha256:{digest(content)}\n"
    ).encode("ascii")


@pytest.fixture
def storage(tmp_path):
    root = tmp_path / "wheelhouse"
    root.mkdir(mode=0o700)

    path = root / FILENAME
    path.write_bytes(CONTENT)
    path.chmod(0o600)

    lock = lock_entry(
        "example", "1.2.3", CONTENT
    )

    return root, lock


def verify(storage):
    root, lock = storage

    return verify_wheel_storage(
        root, REQUIREMENTS, lock
    )


def test_complete_verification(storage):
    result = verify(storage)

    assert result.package_hashes_verified is True
    assert result.compatibility_verified is False
    assert result.wheel_metadata_verified is False
    assert result.dependency_closure_verified is False
    assert result.installation_authorized is False

    assert result.total_bytes == len(CONTENT)
    assert len(result.wheels) == 1

    assert result.wheels[0].sha256 == digest(CONTENT)


def test_lock_digest(storage):
    result = verify(storage)

    assert result.lock_sha256 == digest(storage[1])

    assert result.requirements_sha256 == (
        digest(REQUIREMENTS)
    )


@pytest.mark.parametrize(
    "filename,name,version",
    [
        (
            "example-1.2.3-py3-none-any.whl",
            "example", "1.2.3",
        ),
        (
            "example_package-1.0-py3-none-any.whl",
            "example-package", "1.0",
        ),
        (
            "example-1.0-1-py3-none-any.whl",
            "example", "1.0",
        ),
        (
            "example-1.0-cp314-cp314-manylinux_2_28_x86_64.whl",
            "example", "1.0",
        ),
        (
            "example-1.0-py2.py3-none-any.whl",
            "example", "1.0",
        ),
    ],
)
def test_valid_filenames(filename, name, version):
    result = parse_wheel_filename(filename)

    assert result.name == name
    assert result.version == version


@pytest.mark.parametrize(
    "filename",
    [
        None,
        "",
        "../example-1.0-py3-none-any.whl",
        "/tmp/example-1.0-py3-none-any.whl",
        "example.tar.gz",
        "example.zip",
        "example-1.0.whl",
        "example-1.0rc1-py3-none-any.whl",
        "example-1.0-py3-none-any.whl.exe",
        "example-1.0-py3-none-any.WHL",
        "example-1.0-py3-none-any.whl\n",
        "example-1.0-py3-none-any.whl\x00",
        "a" * 256,
        "example-1.0-py3-none-any.whl ",
    ],
)
def test_invalid_filenames(filename):
    with pytest.raises(WheelStorageError):
        parse_wheel_filename(filename)


def test_modified_wheel(storage):
    root, _ = storage

    (root / FILENAME).write_bytes(b"modified")

    with pytest.raises(
        WheelStorageError,
        match="SHA256 mismatch",
    ):
        verify(storage)


def test_missing_wheel(storage):
    root, _ = storage

    (root / FILENAME).unlink()

    with pytest.raises(WheelStorageError):
        verify(storage)


def test_unexpected_package(storage):
    root, _ = storage

    path = root / "foreign-1.0-py3-none-any.whl"
    path.write_bytes(CONTENT)
    path.chmod(0o600)

    with pytest.raises(
        WheelStorageError,
        match="Unexpected wheel package",
    ):
        verify(storage)


def test_wrong_version(storage):
    root, _ = storage

    (root / FILENAME).rename(
        root / "example-2.0-py3-none-any.whl"
    )

    with pytest.raises(
        WheelStorageError,
        match="Wheel version mismatch",
    ):
        verify(storage)


def test_duplicate_package(storage):
    root, _ = storage

    path = root / "example-1.2.3-py2-none-any.whl"
    path.write_bytes(CONTENT)
    path.chmod(0o600)

    with pytest.raises(
        WheelStorageError,
        match="Duplicate wheel package",
    ):
        verify(storage)


def test_additional_nonwheel_file(storage):
    root, _ = storage

    (root / "unexpected.txt").write_bytes(b"x")

    with pytest.raises(WheelStorageError):
        verify(storage)


def test_wheel_symlink(storage, tmp_path):
    root, _ = storage

    external = tmp_path / "external.whl"
    external.write_bytes(CONTENT)
    external.chmod(0o600)

    (root / FILENAME).unlink()
    (root / FILENAME).symlink_to(external)

    with pytest.raises(WheelStorageError):
        verify(storage)


def test_wheel_hardlink(storage, tmp_path):
    root, _ = storage

    os.link(
        root / FILENAME,
        tmp_path / "external.whl",
    )

    with pytest.raises(WheelStorageError):
        verify(storage)


def test_wheel_directory(storage):
    root, _ = storage

    (root / FILENAME).unlink()
    (root / FILENAME).mkdir()

    with pytest.raises(WheelStorageError):
        verify(storage)


def test_wheel_fifo(storage):
    root, _ = storage

    (root / FILENAME).unlink()
    os.mkfifo(root / FILENAME, 0o600)

    with pytest.raises(WheelStorageError):
        verify(storage)


@pytest.mark.parametrize(
    "mode",
    [0o644, 0o666, 0o700, 0o777],
)
def test_unsafe_wheel_permissions(storage, mode):
    root, _ = storage

    (root / FILENAME).chmod(mode)

    with pytest.raises(WheelStorageError):
        verify(storage)


def test_unsafe_storage_permissions(storage):
    root, _ = storage
    root.chmod(0o755)

    with pytest.raises(WheelStorageError):
        verify(storage)


def test_storage_symlink(storage, tmp_path):
    root, lock = storage

    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)

    with pytest.raises(WheelStorageError):
        verify((alias, lock))


def test_empty_wheel(storage):
    root, _ = storage

    (root / FILENAME).write_bytes(b"")

    with pytest.raises(WheelStorageError):
        verify(storage)


def test_wheel_size_limit(storage, monkeypatch):
    monkeypatch.setattr(
        module, "MAX_WHEEL_BYTES", 1
    )

    with pytest.raises(WheelStorageError):
        verify(storage)


def test_total_size_limit(storage, monkeypatch):
    monkeypatch.setattr(
        module, "MAX_WHEEL_STORAGE_BYTES", 1
    )

    with pytest.raises(WheelStorageError):
        verify(storage)


def test_wheel_count_limit(storage, monkeypatch):
    monkeypatch.setattr(
        module, "MAX_WHEELS", 0
    )

    with pytest.raises(WheelStorageError):
        verify(storage)


def test_indirect_dependency(storage):
    root, lock = storage

    content = b"indirect fixture"

    path = root / "indirect-1.0-py3-none-any.whl"
    path.write_bytes(content)
    path.chmod(0o600)

    lock += lock_entry(
        "indirect", "1.0", content
    )

    result = verify((root, lock))

    assert len(result.wheels) == 2

    assert result.total_bytes == (
        len(CONTENT) + len(content)
    )


def test_missing_indirect_dependency(storage):
    root, lock = storage

    lock += lock_entry(
        "indirect", "1.0", b"indirect"
    )

    with pytest.raises(
        WheelStorageError,
        match="Missing locked wheel package",
    ):
        verify((root, lock))


def test_multiple_allowed_hashes(storage):
    root, lock = storage

    lock = lock.rstrip() + (
        b" --hash=sha256:"
        + digest(b"alternative").encode("ascii")
        + b"\n"
    )

    result = verify((root, lock))

    assert result.package_hashes_verified is True


def test_invalid_lock(storage):
    root, _ = storage

    with pytest.raises(WheelStorageError):
        verify((root, b"invalid"))


def test_modified_after_verification(
    storage, monkeypatch
):
    root, _ = storage

    original = module._verify_file

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)

        (root / FILENAME).write_bytes(b"changed")

        return result

    monkeypatch.setattr(
        module, "_verify_file", changed
    )

    with pytest.raises(
        WheelStorageError,
        match="Verified wheel changed",
    ):
        verify(storage)


def test_added_file_during_verification(
    storage, monkeypatch
):
    root, _ = storage

    original = module._verify_file

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)

        (root / "unexpected.txt").write_bytes(b"x")

        return result

    monkeypatch.setattr(
        module, "_verify_file", changed
    )

    with pytest.raises(
        WheelStorageError,
        match="contents changed",
    ):
        verify(storage)


def test_no_execution_or_network(
    storage, monkeypatch
):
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

    verify(storage)


def test_read_only_verification(storage):
    root, _ = storage

    path = root / FILENAME

    before = path.stat()

    verify(storage)

    after = path.stat()

    assert before.st_mtime_ns == after.st_mtime_ns
    assert before.st_ctime_ns == after.st_ctime_ns
    assert path.read_bytes() == CONTENT


def test_existing_runtime_preserved(
    storage, tmp_path
):
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    marker = runtime / "settings.json"
    marker.write_bytes(b"preserve")

    verify(storage)

    assert marker.read_bytes() == b"preserve"

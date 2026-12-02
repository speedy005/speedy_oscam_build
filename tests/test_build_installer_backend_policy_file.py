import os
from pathlib import Path

import pytest

from installer import authenticated_backend_policy as policy
from installer.backend_policy_document import backend_policy_bytes
from installer.backend_trust_policy import BackendTrustPolicyError


RAW = backend_policy_bytes(("a" * 64,))


@pytest.fixture
def release(tmp_path):
    root = tmp_path / "release"
    directory = root / "installer"
    directory.mkdir(parents=True)
    path = directory / "backend-trust.json"
    path.write_bytes(RAW)
    return root, path


def test_read_valid_policy(release):
    root, path = release
    assert policy.read_backend_policy_file(root) == RAW
    assert path.read_bytes() == RAW


@pytest.mark.parametrize("root", [
    None, True, "", "/", Path("/"),
    Path("relative"), Path("/tmp/../tmp"),
])
def test_invalid_root(root):
    with pytest.raises(BackendTrustPolicyError):
        policy.read_backend_policy_file(root)


def test_missing_file(release):
    root, path = release
    path.unlink()

    with pytest.raises(BackendTrustPolicyError):
        policy.read_backend_policy_file(root)


def test_missing_directory(tmp_path):
    with pytest.raises(BackendTrustPolicyError):
        policy.read_backend_policy_file(
            tmp_path / "missing"
        )


@pytest.mark.parametrize("size", [0, 32769, 65536])
def test_invalid_size(release, size):
    root, path = release
    path.write_bytes(b"x" * size)

    with pytest.raises(BackendTrustPolicyError):
        policy.read_backend_policy_file(root)


@pytest.mark.parametrize("size", [1, 8192, 8193, 32768])
def test_bounded_read(release, size):
    root, path = release
    raw = b"x" * size
    path.write_bytes(raw)

    assert policy.read_backend_policy_file(root) == raw


def test_file_symlink(release):
    root, path = release
    other = root / "original.json"
    other.write_bytes(RAW)

    path.unlink()
    path.symlink_to(other)

    with pytest.raises(BackendTrustPolicyError):
        policy.read_backend_policy_file(root)

    assert other.read_bytes() == RAW


def test_root_symlink(release, tmp_path):
    root, path = release
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)

    with pytest.raises(BackendTrustPolicyError):
        policy.read_backend_policy_file(alias)


def test_parent_symlink(release, tmp_path):
    root, path = release
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)

    with pytest.raises(BackendTrustPolicyError):
        policy.read_backend_policy_file(
            alias / root.name
        )


def test_installer_symlink(release):
    root, path = release
    directory = root / "installer"
    other = root / "original"

    directory.rename(other)
    directory.symlink_to(
        other, target_is_directory=True
    )

    with pytest.raises(BackendTrustPolicyError):
        policy.read_backend_policy_file(root)


def test_hardlink(release):
    root, path = release
    os.link(path, root / "additional.json")

    with pytest.raises(BackendTrustPolicyError):
        policy.read_backend_policy_file(root)


def test_directory_instead_of_file(release):
    root, path = release
    path.unlink()
    path.mkdir()

    with pytest.raises(BackendTrustPolicyError):
        policy.read_backend_policy_file(root)


def test_fifo_instead_of_file(release):
    root, path = release
    path.unlink()
    os.mkfifo(path, 0o600)

    with pytest.raises(BackendTrustPolicyError):
        policy.read_backend_policy_file(root)


@pytest.mark.parametrize("damage", [
    "replace",
    "append",
    "truncate",
    "directory",
])
def test_changed_file(
    release, monkeypatch, damage,
):
    root, path = release
    original_read = os.read
    changed = False

    def read(descriptor, size):
        nonlocal changed

        result = original_read(descriptor, size)

        if not changed:
            changed = True

            if damage == "replace":
                replacement = root / "replacement"
                replacement.write_bytes(RAW)
                replacement.replace(path)

            elif damage == "append":
                with path.open("ab") as stream:
                    stream.write(b"x")

            elif damage == "truncate":
                path.write_bytes(b"x")

            else:
                path.parent.rename(root / "old-installer")
                path.parent.mkdir()
                path.write_bytes(RAW)

        return result

    monkeypatch.setattr(os, "read", read)

    with pytest.raises(BackendTrustPolicyError):
        policy.read_backend_policy_file(root)

    assert changed


def test_partial_reads(release, monkeypatch):
    root, path = release
    original_read = os.read

    def read(descriptor, size):
        return original_read(
            descriptor, min(size, 3)
        )

    monkeypatch.setattr(os, "read", read)

    assert policy.read_backend_policy_file(root) == RAW


def test_read_error(release, monkeypatch):
    root, path = release

    def read(*args):
        raise OSError("Simulated read failure")

    monkeypatch.setattr(os, "read", read)

    with pytest.raises(
        BackendTrustPolicyError,
        match="unavailable",
    ):
        policy.read_backend_policy_file(root)


def test_no_descriptor_leak(release):
    root, path = release

    before = set(os.listdir("/proc/self/fd"))

    for _ in range(20):
        assert policy.read_backend_policy_file(root) == RAW

    assert set(os.listdir("/proc/self/fd")) == before

    path.unlink()

    for _ in range(20):
        with pytest.raises(BackendTrustPolicyError):
            policy.read_backend_policy_file(root)

    assert set(os.listdir("/proc/self/fd")) == before


def test_descriptors_not_inheritable(
    release, monkeypatch,
):
    root, path = release
    original_open = os.open
    opened = []

    def open_file(*args, **kwargs):
        descriptor = original_open(*args, **kwargs)
        assert not os.get_inheritable(descriptor)
        opened.append(descriptor)
        return descriptor

    monkeypatch.setattr(os, "open", open_file)

    assert policy.read_backend_policy_file(root) == RAW
    assert opened

    for descriptor in set(opened):
        with pytest.raises(OSError):
            os.fstat(descriptor)


def test_read_does_not_authenticate(
    release, monkeypatch,
):
    root, path = release

    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected authentication")

    monkeypatch.setattr(
        policy.signed_release,
        "verify_authenticated_release_inventory",
        forbidden,
    )

    assert policy.read_backend_policy_file(root) == RAW

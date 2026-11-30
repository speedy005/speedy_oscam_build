"""Authenticate backend policy bytes through the release inventory.

Successful policy authentication does not authorize execution.
"""

import hashlib
import hmac

from installer import signed_release

from installer.release_manifest import (
    ReleaseManifest,
    FileRecord,
    manifest_bytes,
)

from installer.backend_policy_document import (
    POLICY_PATH,
    MAX_POLICY_BYTES,
    parse_backend_policy_document,
)

from installer.backend_trust_policy import (
    BackendTrustPolicyError,
    validate_backend_digest,
)


def _verify_policy_record(manifest, raw):
    if type(manifest) is not ReleaseManifest:
        raise BackendTrustPolicyError(
            "Exact authenticated manifest required."
        )

    records = tuple(
        record
        for record in manifest.files
        if record.path == POLICY_PATH
    )

    if (
        len(records) != 1
        or type(records[0]) is not FileRecord
    ):
        raise BackendTrustPolicyError(
            "Unique backend policy record required."
        )

    record = records[0]

    if (
        type(record.size) is not int
        or record.size != len(raw)
    ):
        raise BackendTrustPolicyError(
            "Backend policy size mismatch."
        )

    expected = validate_backend_digest(record.sha256)
    actual = hashlib.sha256(raw).hexdigest()

    if not hmac.compare_digest(expected, actual):
        raise BackendTrustPolicyError(
            "Backend policy digest mismatch."
        )

    return record


def authenticate_backend_policy(evidence, raw):
    """Return policy digests only after release authentication.

    The supplied bytes must match the authenticated manifest.
    No process execution authorization is granted.
    """

    if type(evidence) is not signed_release.SignedRelease:
        raise BackendTrustPolicyError(
            "Exact signed release required."
        )

    if evidence.installation_authorized is not False:
        raise BackendTrustPolicyError(
            "Unexpected release authorization."
        )

    if (
        type(raw) is not bytes
        or not 0 < len(raw) <= MAX_POLICY_BYTES
    ):
        raise BackendTrustPolicyError(
            "Invalid backend policy bytes."
        )

    first = signed_release.verify_authenticated_release_inventory(
        evidence
    )

    record = _verify_policy_record(first, raw)

    digests = parse_backend_policy_document(raw)

    second = signed_release.verify_authenticated_release_inventory(
        evidence
    )

    repeated = _verify_policy_record(second, raw)

    if (
        repeated != record
        or second != first
        or manifest_bytes(second) != manifest_bytes(first)
    ):
        raise BackendTrustPolicyError(
            "Authenticated backend inventory changed."
        )

    if evidence.installation_authorized is not False:
        raise BackendTrustPolicyError(
            "Release authorization changed."
        )

    return digests

def _policy_file_identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def read_backend_policy_file(release_root):
    """Read bounded policy bytes without following symlinks.

    Reading establishes no authentication or authorization.
    The returned bytes must subsequently be authenticated
    against the signed release inventory.
    """

    import os
    import stat
    from pathlib import Path

    if (
        not isinstance(release_root, Path)
        or not release_root.is_absolute()
        or release_root == Path("/")
        or release_root.anchor != "/"
        or ".." in release_root.parts
    ):
        raise BackendTrustPolicyError(
            "Invalid backend policy release root."
        )

    directory_flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    file_flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
        | os.O_NONBLOCK
    )

    descriptors = []
    directories = []

    try:
        root_fd = os.open("/", directory_flags)
        descriptors.append(root_fd)

        parent_fd = root_fd

        for component in (
            *release_root.parts[1:],
            "installer",
        ):
            child_fd = os.open(
                component,
                directory_flags,
                dir_fd=parent_fd,
            )

            descriptors.append(child_fd)

            info = os.fstat(child_fd)

            directories.append((
                parent_fd,
                component,
                child_fd,
                info.st_dev,
                info.st_ino,
            ))

            parent_fd = child_fd

        name = "backend-trust.json"

        file_fd = os.open(
            name,
            file_flags,
            dir_fd=parent_fd,
        )

        descriptors.append(file_fd)

        before = os.fstat(file_fd)

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or not 0 < before.st_size <= MAX_POLICY_BYTES
        ):
            raise BackendTrustPolicyError(
                "Invalid backend policy file."
            )

        chunks = []
        total = 0

        while True:
            chunk = os.read(
                file_fd,
                min(
                    8192,
                    MAX_POLICY_BYTES + 1 - total,
                ),
            )

            if not chunk:
                break

            chunks.append(chunk)
            total += len(chunk)

            if total > MAX_POLICY_BYTES:
                raise BackendTrustPolicyError(
                    "Backend policy file too large."
                )

        raw = b"".join(chunks)

        after = os.fstat(file_fd)

        current = os.stat(
            name,
            dir_fd=parent_fd,
            follow_symlinks=False,
        )

        if (
            len(raw) != before.st_size
            or _policy_file_identity(before)
                != _policy_file_identity(after)
            or _policy_file_identity(before)
                != _policy_file_identity(current)
        ):
            raise BackendTrustPolicyError(
                "Backend policy file changed."
            )

        for (
            parent,
            component,
            descriptor,
            device,
            inode,
        ) in directories:

            opened = os.fstat(descriptor)

            linked = os.stat(
                component,
                dir_fd=parent,
                follow_symlinks=False,
            )

            if (
                not stat.S_ISDIR(linked.st_mode)
                or (opened.st_dev, opened.st_ino)
                    != (device, inode)
                or (linked.st_dev, linked.st_ino)
                    != (device, inode)
            ):
                raise BackendTrustPolicyError(
                    "Backend policy directory changed."
                )

        return raw

    except OSError as exc:
        raise BackendTrustPolicyError(
            "Backend policy file unavailable."
        ) from exc

    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


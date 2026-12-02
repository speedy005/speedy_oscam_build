"""Persistent installation evidence without startup authorization."""

from dataclasses import asdict, dataclass
from pathlib import Path
import hashlib
import hmac
import json
import os
import re
import stat
import tempfile

from installer.foundation import installation_lock


RECEIPT_NAME = "installation-receipt.json"
MAX_RECEIPT_BYTES = 16384
INTEGRITY_NAME = "installation-integrity.json"
MAX_INTEGRITY_BYTES = 32 * 1024 * 1024
SCHEMA_VERSION = 1
LOCAL_SCHEMA_VERSION = 2
LOCAL_INTEGRITY_SCHEMA_VERSION = 3


class InstallationReceiptError(ValueError):
    """Invalid or unsafe persistent installation evidence."""


@dataclass(frozen=True)
class InstallationReceipt:
    version: str
    program_root: str
    release_manifest_sha256: str | None
    dependency_lock_sha256: str
    verified_files: int
    verified_bytes: int
    schema: int = SCHEMA_VERSION
    evidence_only: bool = True
    installation_complete: bool = False
    startup_authorized: bool = False
    production_authorized: bool = False
    integrity_sha256: str | None = None


def _validate(receipt):
    if not isinstance(receipt, InstallationReceipt):
        raise InstallationReceiptError(
            "Installation receipt required."
        )

    if (
        type(receipt.schema) is not int
        or receipt.schema not in (
            SCHEMA_VERSION,
            LOCAL_SCHEMA_VERSION,
            LOCAL_INTEGRITY_SCHEMA_VERSION,
        )
    ):
        raise InstallationReceiptError(
            "Unsupported receipt schema."
        )

    if (
        not isinstance(receipt.version, str)
        or re.fullmatch(
            r"[0-9]+(?:\.[0-9]+){1,3}"
            r"(?:[-+][A-Za-z0-9.-]+)?",
            receipt.version,
        ) is None
        or len(receipt.version) > 100
    ):
        raise InstallationReceiptError(
            "Invalid receipt version."
        )

    if (
        not isinstance(receipt.program_root, str)
        or not receipt.program_root
        or len(receipt.program_root) > 4096
        or any(
            ord(character) < 32
            for character in receipt.program_root
        )
    ):
        raise InstallationReceiptError(
            "Invalid receipt program root."
        )

    root = Path(receipt.program_root)

    if (
        not root.is_absolute()
        or root.name != "speedy_oscam_build"
        or ".." in root.parts
        or str(root) != receipt.program_root
    ):
        raise InstallationReceiptError(
            "Unsafe receipt program root."
        )

    if receipt.schema in (
        LOCAL_SCHEMA_VERSION,
        LOCAL_INTEGRITY_SCHEMA_VERSION,
    ):
        if receipt.release_manifest_sha256 is not None:
            raise InstallationReceiptError(
                "Local receipt must not contain a release digest."
            )

        if receipt.dependency_lock_sha256 == "0" * 64:
            raise InstallationReceiptError(
                "Invalid local dependency digest."
            )

        digests = (receipt.dependency_lock_sha256,)

    else:
        digests = (
            receipt.release_manifest_sha256,
            receipt.dependency_lock_sha256,
        )

    if receipt.schema == LOCAL_INTEGRITY_SCHEMA_VERSION:
        if (
            not isinstance(receipt.integrity_sha256, str)
            or receipt.integrity_sha256 == "0" * 64
        ):
            raise InstallationReceiptError(
                "Local integrity digest required."
            )

        digests += (receipt.integrity_sha256,)

    elif receipt.integrity_sha256 is not None:
        raise InstallationReceiptError(
            "Unexpected integrity digest."
        )

    for digest in digests:
        if (
            not isinstance(digest, str)
            or re.fullmatch(
                r"[0-9a-f]{64}", digest
            ) is None
        ):
            raise InstallationReceiptError(
                "Invalid receipt digest."
            )

    if (
        type(receipt.verified_files) is not int
        or not 1 <= receipt.verified_files <= 20000
        or type(receipt.verified_bytes) is not int
        or not 0 <= receipt.verified_bytes <= 2**44
    ):
        raise InstallationReceiptError(
            "Invalid receipt verification counters."
        )

    if (
        receipt.evidence_only is not True
        or receipt.installation_complete is not False
        or receipt.startup_authorized is not False
        or receipt.production_authorized is not False
    ):
        raise InstallationReceiptError(
            "Unsupported receipt authorization."
        )


def _canonical(document):
    return (
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        + b"\n"
    )


def encode_installation_receipt(receipt):
    _validate(receipt)

    payload = asdict(receipt)

    if receipt.schema != LOCAL_INTEGRITY_SCHEMA_VERSION:
        payload.pop("integrity_sha256")

    document = {
        "receipt": payload,
        "sha256": hashlib.sha256(
            _canonical(payload)
        ).hexdigest(),
    }

    raw = _canonical(document)

    if len(raw) > MAX_RECEIPT_BYTES:
        raise InstallationReceiptError(
            "Receipt size limit exceeded."
        )

    return raw


def decode_installation_receipt(raw):
    if (
        not isinstance(raw, bytes)
        or not 0 < len(raw) <= MAX_RECEIPT_BYTES
    ):
        raise InstallationReceiptError(
            "Invalid receipt document size."
        )

    try:
        document = json.loads(raw.decode("ascii"))

        if (
            not isinstance(document, dict)
            or set(document) != {"receipt", "sha256"}
            or not isinstance(document["receipt"], dict)
            or not isinstance(document["sha256"], str)
        ):
            raise InstallationReceiptError(
                "Invalid receipt document."
            )

        expected = hashlib.sha256(
            _canonical(document["receipt"])
        ).hexdigest()

        if not hmac.compare_digest(
            expected,
            document["sha256"],
        ):
            raise InstallationReceiptError(
                "Receipt checksum mismatch."
            )

        receipt = InstallationReceipt(
            **document["receipt"]
        )

        _validate(receipt)

        if encode_installation_receipt(receipt) != raw:
            raise InstallationReceiptError(
                "Noncanonical receipt document."
            )

        return receipt

    except InstallationReceiptError:
        raise

    except (
        UnicodeError,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
    ) as exc:
        raise InstallationReceiptError(
            "Malformed installation receipt."
        ) from exc


def _validate_control(control):
    if (
        not isinstance(control, Path)
        or not control.is_absolute()
        or control == Path("/")
        or ".." in control.parts
        or control.resolve() != control
    ):
        raise InstallationReceiptError(
            "Unsafe receipt control directory."
        )

    info = control.lstat()

    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise InstallationReceiptError(
            "Unsafe receipt control permissions."
        )


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def read_installation_receipt(control):
    _validate_control(control)

    path = control / RECEIPT_NAME

    try:
        descriptor = os.open(
            path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

    except FileNotFoundError:
        return None

    except OSError as exc:
        raise InstallationReceiptError(
            "Unsafe receipt file."
        ) from exc

    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != 0o600
            or not 0 < before.st_size <= MAX_RECEIPT_BYTES
        ):
            raise InstallationReceiptError(
                "Unsafe receipt file metadata."
            )

        raw = stream.read(MAX_RECEIPT_BYTES + 1)

        after = os.fstat(stream.fileno())

        if (
            len(raw) != before.st_size
            or _identity(before) != _identity(after)
            or _identity(after) != _identity(path.lstat())
        ):
            raise InstallationReceiptError(
                "Receipt changed during reading."
            )

    return decode_installation_receipt(raw)


def publish_installation_receipt(control, receipt):
    """Publish receipt evidence under the installation lock."""

    _validate_control(control)

    with installation_lock(control):
        return _publish_installation_receipt_locked(
            control, receipt
        )


def _publish_installation_receipt_locked(control, receipt):
    """Publish evidence once, without replacing existing evidence."""

    raw = encode_installation_receipt(receipt)

    _validate_control(control)

    _validate_control(control)

    destination = control / RECEIPT_NAME

    if os.path.lexists(destination):
        raise InstallationReceiptError(
            "Installation receipt already exists."
        )

    descriptor, name = tempfile.mkstemp(
        prefix=".receipt-pending-",
        dir=control,
    )

    pending = Path(name)

    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())

        # Exclusive publication: never overwrite a receipt.
        os.link(
            pending,
            destination,
            follow_symlinks=False,
        )

        pending.unlink()

        directory = os.open(
            control,
            os.O_RDONLY
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
        )

        try:
            os.fsync(directory)

        finally:
            os.close(directory)

        if read_installation_receipt(control) != receipt:
            raise InstallationReceiptError(
                "Published receipt verification failed."
            )

    finally:
        pending.unlink(missing_ok=True)


    return receipt


def receipt_from_postcheck(
    postcheck,
    *,
    version,
    release_manifest_sha256=None,
    local_installation=False,
):
    """Derive non-authorizing evidence from a postcheck.

    The release digest must subsequently be bound to
    independently authenticated release metadata.
    """

    from installer.installation_postcheck import (
        InstallationPostcheck,
    )

    from installer.installed_packages import (
        InstalledPackageComparison,
    )

    from installer.installed_file_integrity import (
        InstalledFileVerification,
    )

    if not isinstance(postcheck, InstallationPostcheck):
        raise InstallationReceiptError(
            "Installation postcheck required."
        )

    for field in (
        "package_inventory_verified",
        "unchanged_wheel_files_verified",
        "site_packages_paths_verified",
    ):
        if getattr(postcheck, field) is not True:
            raise InstallationReceiptError(
                "Incomplete postcheck evidence: " + field
            )

    for field in (
        "installation_complete",
        "startup_authorized",
        "production_authorized",
    ):
        if getattr(postcheck, field) is not False:
            raise InstallationReceiptError(
                "Unsupported postcheck authorization."
            )

    if type(local_installation) is not bool:
        raise InstallationReceiptError(
            "Invalid installation evidence mode."
        )

    if local_installation:
        if release_manifest_sha256 is not None:
            raise InstallationReceiptError(
                "Unexpected release digest for local installation."
            )

        require_complete_postcheck_evidence(
            postcheck,
            local_installation=True,
        )

    root = postcheck.program_root
    environment = postcheck.environment_root

    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root.name != "speedy_oscam_build"
        or root.resolve() != root
        or not root.is_dir()
        or not isinstance(environment, Path)
        or environment != root / ".venv"
        or environment.resolve() != environment
        or not environment.is_dir()
    ):
        raise InstallationReceiptError(
            "Postcheck installation root mismatch."
        )

    packages = postcheck.packages
    files = postcheck.files

    if (
        not isinstance(packages, InstalledPackageComparison)
        or packages.inventory_matches is not True
        or not packages.expected
        or packages.expected != packages.reported
        or packages.missing
        or packages.unexpected
        or packages.mismatched
    ):
        raise InstallationReceiptError(
            "Package inventory evidence mismatch."
        )

    if (
        not isinstance(files, InstalledFileVerification)
        or files.expected_files_verified is not True
        or files.installation_complete is not False
        or files.startup_authorized is not False
        or files.production_authorized is not False
    ):
        raise InstallationReceiptError(
            "Installed file evidence mismatch."
        )

    receipt = InstallationReceipt(
        version=version,
        program_root=str(root),
        release_manifest_sha256=release_manifest_sha256,
        dependency_lock_sha256=(
            postcheck.dependency_lock_sha256
        ),
        verified_files=files.verified_files,
        verified_bytes=files.verified_bytes,
        schema=(
            LOCAL_SCHEMA_VERSION
            if local_installation
            else SCHEMA_VERSION
        ),
    )

    _validate(receipt)

    return receipt


def publish_postcheck_receipt(
    control,
    postcheck,
    *,
    version,
    release_manifest_sha256=None,
    local_installation=False,
    expected_manifest=None,
    confirmed=False,
):
    """Publish non-authorizing postcheck evidence."""

    if confirmed is not True:
        raise InstallationReceiptError(
            "Explicit receipt confirmation required."
        )

    if type(local_installation) is not bool:
        raise InstallationReceiptError(
            "Invalid installation evidence mode."
        )

    receipt = receipt_from_postcheck(
        postcheck,
        version=version,
        release_manifest_sha256=release_manifest_sha256,
        **(
            {"local_installation": True}
            if local_installation
            else {}
        ),
    )

    if local_installation and (
        receipt.schema != LOCAL_SCHEMA_VERSION
        or receipt.release_manifest_sha256 is not None
    ):
        raise InstallationReceiptError(
            "Invalid local installation receipt."
        )

    if not local_installation and expected_manifest is not None:
        raise InstallationReceiptError(
            "Unexpected local program manifest."
        )

    if local_installation:
        if expected_manifest is None:
            raise InstallationReceiptError(
                "Original program manifest required."
            )

        return publish_local_integrity_receipt(
            control,
            receipt,
            postcheck,
            expected_manifest=expected_manifest,
            confirmed=True,
        )

    return publish_installation_receipt(
        control,
        receipt,
    )


def require_complete_postcheck_evidence(
    postcheck,
    *,
    local_installation=False,
):
    """Check evidence completeness without granting authorization.

    This is a structural prerequisite, not an independent
    authentication or execution verifier.
    """

    from installer.installation_postcheck import (
        InstallationPostcheck,
    )

    if type(postcheck) is not InstallationPostcheck:
        raise InstallationReceiptError(
            "Exact installation postcheck required."
        )

    if type(local_installation) is not bool:
        raise InstallationReceiptError(
            "Invalid installation evidence mode."
        )

    if local_installation:
        if postcheck.release_authentication_verified is not False:
            raise InstallationReceiptError(
                "Unexpected release authentication for local installation."
            )

    required_fields = (
        "package_inventory_verified",
        "unchanged_wheel_files_verified",
        "site_packages_paths_verified",
        "complete_inventory_verified",
        "generated_scripts_verified",
        "execution_verified",
    )

    if not local_installation:
        required_fields += (
            "release_authentication_verified",
        )

    for field in required_fields:
        if getattr(postcheck, field) is not True:
            raise InstallationReceiptError(
                "Incomplete postcheck evidence: " + field
            )

    for field in (
        "installation_complete",
        "startup_authorized",
        "production_authorized",
    ):
        if getattr(postcheck, field) is not False:
            raise InstallationReceiptError(
                "Unsupported postcheck authorization."
            )

    return postcheck


def _validate_integrity_bytes(raw):
    if (
        not isinstance(raw, bytes)
        or not 0 < len(raw) <= MAX_INTEGRITY_BYTES
    ):
        raise InstallationReceiptError(
            "Invalid integrity document size."
        )


def read_installation_integrity(control, expected_sha256):
    """Read protected integrity bytes without authorizing startup."""

    if (
        not isinstance(expected_sha256, str)
        or re.fullmatch(
            r"[0-9a-f]{64}", expected_sha256
        ) is None
        or expected_sha256 == "0" * 64
    ):
        raise InstallationReceiptError(
            "Invalid expected integrity digest."
        )

    _validate_control(control)

    path = control / INTEGRITY_NAME

    try:
        descriptor = os.open(
            path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.geteuid()
                or before.st_nlink != 1
                or stat.S_IMODE(before.st_mode) != 0o600
                or not 0 < before.st_size <= MAX_INTEGRITY_BYTES
            ):
                raise InstallationReceiptError(
                    "Unsafe integrity file metadata."
                )

            raw = stream.read(MAX_INTEGRITY_BYTES + 1)
            after = os.fstat(stream.fileno())

            if (
                len(raw) != before.st_size
                or _identity(before) != _identity(after)
                or _identity(after) != _identity(path.lstat())
            ):
                raise InstallationReceiptError(
                    "Integrity file changed during reading."
                )

        _validate_control(control)
        _validate_integrity_bytes(raw)

        actual = hashlib.sha256(raw).hexdigest()

        if not hmac.compare_digest(
            actual, expected_sha256
        ):
            raise InstallationReceiptError(
                "Integrity document checksum mismatch."
            )

        return raw

    except OSError as exc:
        raise InstallationReceiptError(
            "Integrity file unavailable or unsafe."
        ) from exc


def publish_installation_integrity(
    control,
    raw,
    *,
    confirmed=False,
):
    """Publish integrity evidence under the installation lock."""

    if confirmed is not True:
        raise InstallationReceiptError(
            "Explicit integrity confirmation required."
        )

    _validate_control(control)

    with installation_lock(control):
        return _publish_installation_integrity_locked(
            control, raw, confirmed=True
        )


def _publish_installation_integrity_locked(
    control,
    raw,
    *,
    confirmed=False,
):
    """Publish integrity bytes once, without replacing evidence."""

    if confirmed is not True:
        raise InstallationReceiptError(
            "Explicit integrity confirmation required."
        )

    _validate_integrity_bytes(raw)
    _validate_control(control)

    digest = hashlib.sha256(raw).hexdigest()

    _validate_control(control)

    destination = control / INTEGRITY_NAME

    if os.path.lexists(destination):
        raise InstallationReceiptError(
            "Installation integrity already exists."
        )

    descriptor, name = tempfile.mkstemp(
        prefix=".integrity-pending-",
        dir=control,
    )

    pending = Path(name)

    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())

        os.link(
            pending,
            destination,
            follow_symlinks=False,
        )

        pending.unlink()

        directory = os.open(
            control,
            os.O_RDONLY
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
        )

        try:
            os.fsync(directory)
        finally:
            os.close(directory)

        if read_installation_integrity(
            control, digest
        ) != raw:
            raise InstallationReceiptError(
                "Published integrity verification failed."
            )

    finally:
        pending.unlink(missing_ok=True)


    return digest


def encode_postcheck_integrity(postcheck):
    """Serialize verified local evidence without granting startup."""

    from installer.installed_file_integrity import (
        ExpectedInstalledFile,
        _validate_record,
        verify_installed_files,
        MAX_FILES,
    )

    require_complete_postcheck_evidence(
        postcheck,
        local_installation=True,
    )

    root = postcheck.program_root
    environment = postcheck.environment_root

    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root.name != "speedy_oscam_build"
        or root.resolve() != root
        or environment != root / ".venv"
        or environment.resolve() != environment
        or not environment.is_dir()
    ):
        raise InstallationReceiptError(
            "Invalid integrity environment binding."
        )

    expected = postcheck.expected_files
    scripts = postcheck.generated_script_records
    inventory = postcheck.environment_path_inventory

    def validate_records(records):
        if (
            type(records) is not tuple
            or not 1 <= len(records) <= MAX_FILES
        ):
            raise InstallationReceiptError(
                "Incomplete integrity file records."
            )

        names = set()

        for record in records:
            if type(record) is not ExpectedInstalledFile:
                raise InstallationReceiptError(
                    "Exact integrity file record required."
                )

            _validate_record(record)

            if record.relative_path in names:
                raise InstallationReceiptError(
                    "Duplicate integrity file record."
                )

            names.add(record.relative_path)

        return names

    expected_names = validate_records(expected)
    script_names = validate_records(scripts)

    if expected_names & script_names:
        raise InstallationReceiptError(
            "Overlapping integrity file records."
        )

    if (
        type(inventory) is not tuple
        or len(inventory) != 2
    ):
        raise InstallationReceiptError(
            "Incomplete environment inventory."
        )

    def validate_paths(paths):
        if (
            type(paths) is not tuple
            or not 1 <= len(paths) <= MAX_FILES * 4
        ):
            raise InstallationReceiptError(
                "Invalid environment inventory."
            )

        for name in paths:
            _validate_record(
                ExpectedInstalledFile(
                    relative_path=name,
                    size=0,
                    sha256="0" * 64,
                )
            )

        if len(set(paths)) != len(paths):
            raise InstallationReceiptError(
                "Duplicate environment inventory path."
            )

        return set(paths)

    files, links = inventory

    file_names = validate_paths(files)
    link_names = validate_paths(links)

    if (
        file_names & link_names
        or not (expected_names | script_names)
            <= file_names
        or "bin/python" not in link_names
        or "pyvenv.cfg" not in file_names
    ):
        raise InstallationReceiptError(
            "Environment inventory binding mismatch."
        )

    if (
        verify_installed_files(environment, expected)
        != postcheck.files
    ):
        raise InstallationReceiptError(
            "Installed file verification changed."
        )

    verify_installed_files(environment, scripts)

    additional_names = tuple(sorted(
        file_names - expected_names - script_names
    ))

    additional_records = snapshot_environment_files(
        environment,
        additional_names,
    )

    additional_verified_names = {
        record.relative_path
        for record in additional_records
    }

    if (
        additional_verified_names != set(additional_names)
        or len(additional_records) != len(additional_names)
    ):
        raise InstallationReceiptError(
            "Incomplete additional file evidence."
        )

    all_records = (
        *expected,
        *scripts,
        *additional_records,
    )

    if (
        len(all_records) > MAX_FILES
        or len(all_records) != len(file_names)
        or {
            record.relative_path
            for record in all_records
        } != file_names
    ):
        raise InstallationReceiptError(
            "Incomplete regular file integrity coverage."
        )

    combined = verify_installed_files(
        environment,
        all_records,
    )

    if combined.verified_files != len(file_names):
        raise InstallationReceiptError(
            "Combined file verification mismatch."
        )

    document = {
        "schema": 1,
        "program_root": str(root),
        "environment_root": str(environment),
        "dependency_lock_sha256": (
            postcheck.dependency_lock_sha256
        ),
        "expected_files": [
            asdict(record)
            for record in sorted(
                expected,
                key=lambda item: item.relative_path,
            )
        ],
        "generated_script_records": [
            asdict(record)
            for record in sorted(
                scripts,
                key=lambda item: item.relative_path,
            )
        ],
        "environment_files": sorted(file_names),
        "environment_links": sorted(link_names),
        "additional_file_records": [
            asdict(record)
            for record in additional_records
        ],
        "unhashed_environment_files": [],
        "regular_file_hash_coverage_complete": True,
        "verified_regular_files": combined.verified_files,
        "verified_regular_bytes": combined.verified_bytes,
        "evidence_only": True,
        "startup_authorized": False,
        "production_authorized": False,
    }

    raw = _canonical(document)
    _validate_integrity_bytes(raw)

    return raw


def snapshot_environment_files(root, names):
    """Capture additional local file hashes without authorizing startup."""

    from installer.installed_file_integrity import (
        ExpectedInstalledFile,
        _validate_record,
        verify_installed_files,
        MAX_FILES,
        MAX_FILE_BYTES,
    )

    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root == Path("/")
        or root.resolve(strict=True) != root
        or not root.is_dir()
    ):
        raise InstallationReceiptError(
            "Invalid snapshot root."
        )

    if (
        type(names) is not tuple
        or len(names) > MAX_FILES
        or len(set(names)) != len(names)
    ):
        raise InstallationReceiptError(
            "Invalid snapshot inventory."
        )

    records = []

    for name in sorted(names):
        _validate_record(
            ExpectedInstalledFile(
                relative_path=name,
                size=0,
                sha256="0" * 64,
            )
        )

        target = root / name

        if target.parent.resolve() != target.parent:
            raise InstallationReceiptError(
                "Unsafe snapshot parent."
            )

        descriptor = os.open(
            target,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or not 0 <= before.st_size <= MAX_FILE_BYTES
            ):
                raise InstallationReceiptError(
                    "Unsafe snapshot file."
                )

            digest = hashlib.sha256()
            size = 0

            while True:
                chunk = stream.read(1024 * 1024)

                if not chunk:
                    break

                size += len(chunk)

                if size > before.st_size:
                    raise InstallationReceiptError(
                        "Snapshot file size changed."
                    )

                digest.update(chunk)

            after = os.fstat(stream.fileno())

            if (
                size != before.st_size
                or _identity(before) != _identity(after)
                or _identity(after) != _identity(target.lstat())
            ):
                raise InstallationReceiptError(
                    "Snapshot file changed."
                )

        record = ExpectedInstalledFile(
            relative_path=name,
            size=size,
            sha256=digest.hexdigest(),
        )

        _validate_record(record)
        records.append(record)

    records = tuple(records)

    if records:
        verify_installed_files(root, records)

    return records


def publish_local_integrity_receipt(
    control,
    receipt,
    postcheck,
    *,
    expected_manifest=None,
    confirmed=False,
):
    """Bind local integrity evidence without authorizing startup."""

    from dataclasses import replace

    if confirmed is not True:
        raise InstallationReceiptError(
            "Explicit local integrity confirmation required."
        )

    _validate(receipt)

    if receipt.schema != LOCAL_SCHEMA_VERSION:
        raise InstallationReceiptError(
            "Local receipt required."
        )

    expected_receipt = receipt_from_postcheck(
        postcheck,
        version=receipt.version,
        local_installation=True,
    )

    if expected_receipt != receipt:
        raise InstallationReceiptError(
            "Local postcheck receipt mismatch."
        )

    _validate_control(control)

    with installation_lock(control):
        _validate_control(control)

        if os.path.lexists(control / RECEIPT_NAME):
            raise InstallationReceiptError(
                "Installation receipt already exists."
            )

        if expected_manifest is None:
            raise InstallationReceiptError(
                "Original program manifest required."
            )

        from installer.release_manifest import validate_manifest

        manifest = validate_manifest(expected_manifest)

        if manifest.version != receipt.version:
            raise InstallationReceiptError(
                "Program manifest version mismatch."
            )

        def encode_bound():
            return bind_local_program_manifest(
                encode_postcheck_integrity(postcheck),
                postcheck.program_root,
                manifest,
            )

        raw = encode_bound()
        digest = hashlib.sha256(raw).hexdigest()

        bound = replace(
            receipt,
            schema=LOCAL_INTEGRITY_SCHEMA_VERSION,
            integrity_sha256=digest,
        )

        _validate(bound)

        destination = control / INTEGRITY_NAME

        if not os.path.lexists(destination):
            _publish_installation_integrity_locked(
                control,
                raw,
                confirmed=True,
            )

        if read_installation_integrity(
            control, digest
        ) != raw:
            raise InstallationReceiptError(
                "Local integrity binding mismatch."
            )

        if encode_bound() != raw:
            raise InstallationReceiptError(
                "Local integrity evidence changed."
            )

        result = _publish_installation_receipt_locked(
            control,
            bound,
        )

        if read_installation_receipt(control) != bound:
            raise InstallationReceiptError(
                "Bound receipt verification failed."
            )

        if read_installation_integrity(
            control,
            bound.integrity_sha256,
        ) != raw:
            raise InstallationReceiptError(
                "Bound integrity verification failed."
            )

        return result


def verify_persistent_environment_integrity(
    control,
    receipt,
    environment,
):
    """Recheck persistent environment evidence without granting startup."""

    import json

    from installer.installed_file_integrity import (
        ExpectedInstalledFile,
        _validate_record,
        verify_installed_files,
        MAX_FILES,
    )

    _validate(receipt)

    if receipt.schema != LOCAL_INTEGRITY_SCHEMA_VERSION:
        raise InstallationReceiptError(
            "Persistent local integrity receipt required."
        )

    raw = read_installation_integrity(
        control,
        receipt.integrity_sha256,
    )

    document = json.loads(raw)

    if type(document) is not dict or _canonical(document) != raw:
        raise InstallationReceiptError(
            "Invalid canonical integrity document."
        )

    required = {
        "schema",
        "program_root",
        "environment_root",
        "dependency_lock_sha256",
        "expected_files",
        "generated_script_records",
        "additional_file_records",
        "environment_files",
        "environment_links",
        "unhashed_environment_files",
        "regular_file_hash_coverage_complete",
        "verified_regular_files",
        "verified_regular_bytes",
        "evidence_only",
        "startup_authorized",
        "production_authorized",
    }

    schema = document.get("schema")

    if type(schema) is not int or schema not in {1, 2}:
        raise InstallationReceiptError(
            "Unsupported persistent integrity schema."
        )

    manifest = None

    if schema == 2:
        required.update({
            "program_manifest",
            "program_manifest_sha256",
        })

    if set(document) != required:
        raise InstallationReceiptError(
            "Unexpected integrity document fields."
        )

    root = Path(receipt.program_root) / ".venv"

    if (
        type(document["schema"]) is not int
        or document["schema"] not in {1, 2}
        or document["program_root"] != receipt.program_root
        or document["environment_root"] != str(root)
        or document["dependency_lock_sha256"]
            != receipt.dependency_lock_sha256
        or environment.structure_verified is not True
        or environment.environment_root != root
        or environment.interpreter != root / "bin" / "python"
        or document["evidence_only"] is not True
        or document["startup_authorized"] is not False
        or document["production_authorized"] is not False
        or document["regular_file_hash_coverage_complete"] is not True
        or document["unhashed_environment_files"] != []
    ):
        raise InstallationReceiptError(
            "Persistent integrity binding mismatch."
        )

    if schema == 2:
        manifest = read_bound_local_program_manifest(
            raw,
            receipt,
        )

    def records_from(key):
        values = document[key]

        if type(values) is not list or len(values) > MAX_FILES:
            raise InstallationReceiptError(
                "Invalid persistent file records."
            )

        records = []

        for value in values:
            if (
                type(value) is not dict
                or set(value) != {
                    "relative_path", "size", "sha256"
                }
            ):
                raise InstallationReceiptError(
                    "Invalid persistent file record."
                )

            record = ExpectedInstalledFile(**value)
            _validate_record(record)
            records.append(record)

        return tuple(records)

    expected = records_from("expected_files")
    scripts = records_from("generated_script_records")
    additional = records_from("additional_file_records")

    if (
        not expected
        or not scripts
        or len(expected) != receipt.verified_files
        or sum(item.size for item in expected)
            != receipt.verified_bytes
    ):
        raise InstallationReceiptError(
            "Original file evidence mismatch."
        )

    records = (*expected, *scripts, *additional)

    if not 1 <= len(records) <= MAX_FILES:
        raise InstallationReceiptError(
            "Invalid combined file inventory."
        )

    names = {item.relative_path for item in records}

    if len(names) != len(records):
        raise InstallationReceiptError(
            "Duplicate persistent file records."
        )

    if document["environment_files"] != sorted(names):
        raise InstallationReceiptError(
            "Persistent file inventory mismatch."
        )

    major, minor = environment.version[:2]

    allowed_links = {
        "bin/python": environment.base_python,
        f"bin/python{major}": environment.base_python,
        f"bin/python{major}.{minor}": environment.base_python,
        "lib64": root / "lib",
    }

    import sys

    if (
        environment.version[:2] == (3, 14)
        and sys.getfilesystemencoding() == "utf-8"
    ):
        allowed_links["bin/\U0001d70bthon"] = (
            environment.base_python
        )

    links = document["environment_links"]

    if (
        type(links) is not list
        or any(type(name) is not str for name in links)
        or links != sorted(set(links))
        or "bin/python" not in links
        or not set(links) <= set(allowed_links)
        or names.intersection(links)
        or "pyvenv.cfg" not in names
    ):
        raise InstallationReceiptError(
            "Invalid persistent link inventory."
        )

    allowed_directories = {
        "bin",
        "lib",
        f"lib/python{major}.{minor}",
        f"lib/python{major}.{minor}/site-packages",
        "include",
        f"include/python{major}.{minor}",
    }

    for name in names:
        parts = name.split("/")

        for index in range(1, len(parts)):
            allowed_directories.add(
                "/".join(parts[:index])
            )

    def inspect_inventory():
        observed = set()
        observed_links = set()
        pending = [root]
        entries = 0

        while pending:
            directory = pending.pop()

            if directory.resolve(strict=True) != directory:
                raise InstallationReceiptError(
                    "Unsafe environment directory."
                )

            info = directory.lstat()

            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o022
            ):
                raise InstallationReceiptError(
                    "Unsafe environment directory permissions."
                )

            with os.scandir(directory) as iterator:
                for entry in iterator:
                    entries += 1

                    if entries > MAX_FILES * 4:
                        raise InstallationReceiptError(
                            "Environment inventory limit exceeded."
                        )

                    target = Path(entry.path)
                    name = target.relative_to(root).as_posix()
                    info = entry.stat(follow_symlinks=False)

                    if stat.S_ISLNK(info.st_mode):
                        if (
                            name not in links
                            or info.st_uid != os.geteuid()
                            or target.resolve(strict=True)
                                != allowed_links[name]
                        ):
                            raise InstallationReceiptError(
                                "Unexpected environment link."
                            )

                        observed_links.add(name)

                    elif stat.S_ISDIR(info.st_mode):
                        if name not in allowed_directories:
                            raise InstallationReceiptError(
                                "Unexpected environment directory."
                            )

                        pending.append(target)

                    elif stat.S_ISREG(info.st_mode):
                        if (
                            name not in names
                            or info.st_uid != os.geteuid()
                            or info.st_nlink != 1
                            or info.st_mode & 0o7022
                        ):
                            raise InstallationReceiptError(
                                "Unexpected or unsafe environment file."
                            )

                        observed.add(name)

                    else:
                        raise InstallationReceiptError(
                            "Unsafe environment filesystem entry."
                        )

        if observed != names or observed_links != set(links):
            raise InstallationReceiptError(
                "Actual environment inventory mismatch."
            )

    inspect_inventory()

    verified = verify_installed_files(root, records)

    if (
        type(document["verified_regular_files"]) is not int
        or type(document["verified_regular_bytes"]) is not int
        or verified.verified_files
            != document["verified_regular_files"]
        or verified.verified_bytes
            != document["verified_regular_bytes"]
    ):
        raise InstallationReceiptError(
            "Persistent verification counters mismatch."
        )

    for script in scripts:
        mode = stat.S_IMODE(
            (root / script.relative_path).lstat().st_mode
        )

        if mode not in {0o700, 0o750, 0o755}:
            raise InstallationReceiptError(
                "Unsafe generated script permissions."
            )

    inspect_inventory()

    if manifest is not None:
        from installer.release_manifest import (
            verify_local_installed_program,
        )

        program_verified = verify_local_installed_program(
            Path(receipt.program_root),
            manifest,
        )

        if (
            program_verified.expected_files_verified is not True
            or program_verified.verified_files
                != len(manifest.files)
            or program_verified.verified_bytes
                != sum(item.size for item in manifest.files)
            or program_verified.installation_complete is not False
            or program_verified.startup_authorized is not False
            or program_verified.production_authorized is not False
        ):
            raise InstallationReceiptError(
                "Incomplete persistent program verification."
            )

        inspect_inventory()

        if verify_installed_files(root, records) != verified:
            raise InstallationReceiptError(
                "Environment changed during program verification."
            )

        inspect_inventory()

    if read_installation_integrity(
        control, receipt.integrity_sha256
    ) != raw:
        raise InstallationReceiptError(
            "Persistent integrity evidence changed."
        )

    return verified


def bind_local_program_manifest(
    raw,
    program_root,
    expected_manifest,
):
    """Bind the original program manifest to local integrity evidence."""

    from installer.release_manifest import (
        validate_manifest,
        manifest_bytes,
        verify_local_installed_program,
    )

    _validate_integrity_bytes(raw)
    document = json.loads(raw)

    if (
        type(document) is not dict
        or _canonical(document) != raw
        or document.get("schema") != 1
        or document.get("program_root") != str(program_root)
        or document.get("environment_root")
            != str(program_root / ".venv")
        or document.get("evidence_only") is not True
        or document.get("startup_authorized") is not False
        or document.get("production_authorized") is not False
        or "program_manifest" in document
        or "program_manifest_sha256" in document
    ):
        raise InstallationReceiptError(
            "Invalid program manifest binding."
        )

    manifest = validate_manifest(expected_manifest)

    verified = verify_local_installed_program(
        program_root,
        manifest,
    )

    if (
        verified.expected_files_verified is not True
        or verified.verified_files != len(manifest.files)
        or verified.verified_bytes
            != sum(item.size for item in manifest.files)
        or verified.installation_complete is not False
        or verified.startup_authorized is not False
        or verified.production_authorized is not False
    ):
        raise InstallationReceiptError(
            "Incomplete program integrity evidence."
        )

    payload = manifest_bytes(manifest)

    document["schema"] = 2
    document["program_manifest"] = payload.decode("utf-8")
    document["program_manifest_sha256"] = (
        hashlib.sha256(payload).hexdigest()
    )

    result = _canonical(document)
    _validate_integrity_bytes(result)

    return result


def read_bound_local_program_manifest(raw, receipt):
    """Recover the original manifest from bound integrity evidence."""

    from installer.release_manifest import (
        parse_manifest,
        manifest_bytes,
    )

    _validate(receipt)
    _validate_integrity_bytes(raw)

    if (
        receipt.schema != LOCAL_INTEGRITY_SCHEMA_VERSION
        or not hmac.compare_digest(
            hashlib.sha256(raw).hexdigest(),
            receipt.integrity_sha256,
        )
    ):
        raise InstallationReceiptError(
            "Invalid bound integrity digest."
        )

    document = json.loads(raw)

    if (
        type(document) is not dict
        or _canonical(document) != raw
        or type(document.get("schema")) is not int
        or document["schema"] != 2
        or document.get("program_root") != receipt.program_root
        or document.get("environment_root")
            != str(Path(receipt.program_root) / ".venv")
        or document.get("dependency_lock_sha256")
            != receipt.dependency_lock_sha256
        or document.get("evidence_only") is not True
        or document.get("startup_authorized") is not False
        or document.get("production_authorized") is not False
        or type(document.get("program_manifest")) is not str
        or type(document.get("program_manifest_sha256")) is not str
    ):
        raise InstallationReceiptError(
            "Invalid bound program manifest."
        )

    payload = document["program_manifest"].encode("utf-8")

    if not hmac.compare_digest(
        hashlib.sha256(payload).hexdigest(),
        document["program_manifest_sha256"],
    ):
        raise InstallationReceiptError(
            "Program manifest digest mismatch."
        )

    manifest = parse_manifest(payload)

    if (
        manifest_bytes(manifest) != payload
        or manifest.version != receipt.version
    ):
        raise InstallationReceiptError(
            "Program manifest identity mismatch."
        )

    return manifest


def verify_persistent_installation_integrity(
    control,
    receipt,
    environment,
):
    """Require both original program and environment integrity."""

    _validate(receipt)

    if receipt.schema != LOCAL_INTEGRITY_SCHEMA_VERSION:
        raise InstallationReceiptError(
            "Persistent installation integrity required."
        )

    raw = read_installation_integrity(
        control,
        receipt.integrity_sha256,
    )

    read_bound_local_program_manifest(raw, receipt)

    verified = verify_persistent_environment_integrity(
        control,
        receipt,
        environment,
    )

    if read_installation_integrity(
        control,
        receipt.integrity_sha256,
    ) != raw:
        raise InstallationReceiptError(
            "Installation integrity evidence changed."
        )

    return verified

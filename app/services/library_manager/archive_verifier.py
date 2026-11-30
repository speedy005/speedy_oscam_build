"""Independent verification of library ZIP archives."""

from dataclasses import dataclass, asdict
from pathlib import Path
import hashlib
import json
import os
import re
import stat
import zipfile

from .library_archive import validate_name
from .safe_files import open_root


class ArchiveVerificationError(ValueError):
    """Invalid or corrupted library archive."""


@dataclass(frozen=True)
class ArchiveVerificationResult:
    filename: str
    sha256: str
    size_bytes: int
    library_count: int
    included_bytes: int
    valid: bool = True

    def to_dict(self):
        return asdict(self)


def unique_json_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise ArchiveVerificationError(
                "Duplicate JSON key."
            )

        result[key] = value

    return result


def require(condition, message):
    if not condition:
        raise ArchiveVerificationError(message)


def verify_library_archive(
    path,
    *,
    expected_sha256=None,
    max_archive_bytes=1024**3,
    max_total_bytes=512 * 1024**2,
    max_entries=1024,
):
    """Verify archive structure and content without extraction."""

    for limit in (
        max_archive_bytes,
        max_total_bytes,
        max_entries,
    ):
        require(
            type(limit) is int and limit > 0,
            "Invalid verification limit.",
        )

    if expected_sha256 is not None:
        require(
            isinstance(expected_sha256, str)
            and re.fullmatch(
                r"[0-9a-f]{64}", expected_sha256
            ) is not None,
            "Invalid expected SHA256.",
        )

    path = Path(path).absolute()

    parent_fd = open_root(path.parent)

    try:
        fd = os.open(
            path.name,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK,
            dir_fd=parent_fd,
        )
    finally:
        os.close(parent_fd)

    with os.fdopen(fd, "rb") as handle:
        before = os.fstat(handle.fileno())

        require(
            stat.S_ISREG(before.st_mode),
            "Archive is not a regular file.",
        )

        require(
            before.st_size <= max_archive_bytes,
            "Archive size limit exceeded.",
        )

        digest = hashlib.sha256()
        remaining = before.st_size

        while remaining:
            chunk = handle.read(
                min(1024 * 1024, remaining)
            )

            require(
                bool(chunk),
                "Archive truncated during reading.",
            )

            digest.update(chunk)
            remaining -= len(chunk)

        archive_sha256 = digest.hexdigest()

        if expected_sha256 is not None:
            require(
                archive_sha256 == expected_sha256,
                "Archive SHA256 mismatch.",
            )

        handle.seek(0)

        try:
            with zipfile.ZipFile(handle) as archive:
                result = verify_contents(
                    archive,
                    max_total_bytes,
                    max_entries,
                )

        except ArchiveVerificationError:
            raise

        except (
            zipfile.BadZipFile,
            ValueError,
            RuntimeError,
            NotImplementedError,
            EOFError,
            KeyError,
            TypeError,
        ) as exc:
            raise ArchiveVerificationError(
                "Invalid ZIP content: " + str(exc)
            ) from exc

        after = os.fstat(handle.fileno())

        require(
            (
                before.st_size,
                before.st_mtime_ns,
                before.st_ctime_ns,
            ) == (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ),
            "Archive changed during verification.",
        )

    return ArchiveVerificationResult(
        filename=path.name,
        sha256=archive_sha256,
        size_bytes=before.st_size,
        library_count=result[0],
        included_bytes=result[1],
    )


def verify_contents(
    archive,
    max_total_bytes,
    max_entries,
):
    infos = archive.infolist()

    require(
        len(infos) <= max_entries,
        "Archive entry limit exceeded.",
    )

    names = set()
    folded = set()
    total = 0
    metadata_limit = 4 * 1024**2

    for info in infos:
        name = info.filename

        require(
            name == info.orig_filename,
            "Invalid ZIP filename.",
        )

        require(
            name.casefold() not in folded,
            "Duplicate ZIP entry.",
        )

        names.add(name)
        folded.add(name.casefold())

        if name not in (
            "manifest.json", "SHA256SUMS"
        ):
            require(
                name.startswith("libraries/"),
                "Unexpected archive path.",
            )

            validate_name(
                name[len("libraries/"):]
            )

        else:
            require(
                info.file_size <= metadata_limit,
                "Metadata size limit exceeded.",
            )

        mode = info.external_attr >> 16

        require(
            stat.S_ISREG(mode)
            and not mode & 0o6000,
            "Unsafe ZIP file mode.",
        )

        require(
            not info.is_dir(),
            "Directory entry is not permitted.",
        )

        require(
            not info.flag_bits & 1,
            "Encrypted ZIP entry.",
        )

        require(
            info.compress_type in (
                zipfile.ZIP_STORED,
                zipfile.ZIP_DEFLATED,
            ),
            "Unsupported ZIP compression.",
        )

        total += info.file_size

        require(
            total <= max_total_bytes,
            "Uncompressed size limit exceeded.",
        )

    require(
        {"manifest.json", "SHA256SUMS"} <= names,
        "Missing archive metadata.",
    )

    checksums = {}

    for line in archive.read(
        "SHA256SUMS"
    ).decode("utf-8").splitlines():

        match = re.fullmatch(
            r"([0-9a-f]{64})  (.+)", line
        )

        require(
            match is not None,
            "Invalid checksum record.",
        )

        digest, name = match.groups()

        require(
            name not in checksums,
            "Duplicate checksum record.",
        )

        checksums[name] = digest

    require(
        set(checksums) == names - {"SHA256SUMS"},
        "Checksum entry mismatch.",
    )

    for name, expected in checksums.items():
        digest = hashlib.sha256()
        count = 0
        size = archive.getinfo(name).file_size

        with archive.open(name) as handle:
            while True:
                chunk = handle.read(1024 * 1024)

                if not chunk:
                    break

                count += len(chunk)

                require(
                    count <= size,
                    "ZIP entry size mismatch.",
                )

                digest.update(chunk)

        require(
            count == size,
            "ZIP entry size mismatch.",
        )

        require(
            digest.hexdigest() == expected,
            "Content SHA256 mismatch: " + name,
        )

    manifest = json.loads(
        archive.read("manifest.json"),
        object_pairs_hook=unique_json_object,
    )

    require(
        isinstance(manifest, dict)
        and type(manifest.get("schema_version")) is int
        and manifest["schema_version"] == 1,
        "Unsupported manifest schema.",
    )

    libraries = manifest.get("libraries")

    require(
        isinstance(libraries, list)
        and len(libraries) <= max_entries,
        "Invalid manifest library list.",
    )

    policy_documented = manifest.get(
        "policy_documented", False
    )

    require(
        type(policy_documented) is bool,
        "Invalid policy documentation flag.",
    )

    included = set()
    library_names = set()
    included_bytes = 0

    for item in libraries:
        require(
            isinstance(item, dict),
            "Invalid manifest library record.",
        )

        name = validate_name(item.get("name"))

        require(
            name.casefold() not in library_names,
            "Duplicate manifest library.",
        )

        library_names.add(name.casefold())

        require(
            type(item.get("included")) is bool,
            "Invalid inclusion flag.",
        )

        require(
            type(item.get("size_bytes")) is int
            and item["size_bytes"] >= 0,
            "Invalid manifest file size.",
        )

        require(
            isinstance(item.get("sha256"), str)
            and re.fullmatch(
                r"[0-9a-f]{64}", item["sha256"]
            ) is not None,
            "Invalid manifest SHA256.",
        )

        verify_version_record(manifest, item)

        policy = item.get("policy")

        if policy_documented:
            verify_policy_record(item, policy)
        else:
            require(
                policy is None,
                "Unexpected policy record.",
            )

        if not item["included"]:
            require(
                item.get("archive_path") is None
                and item.get("status") == "not_approved",
                "Invalid excluded library record.",
            )
            continue

        archive_path = "libraries/" + name

        require(
            item.get("archive_path") == archive_path
            and item.get("status") == "included",
            "Manifest path mismatch.",
        )

        require(
            archive_path in names,
            "Missing manifest library.",
        )

        require(
            item["sha256"] == checksums[archive_path],
            "Manifest SHA256 mismatch.",
        )

        require(
            item["size_bytes"]
            == archive.getinfo(archive_path).file_size,
            "Manifest size mismatch.",
        )

        included.add(archive_path)
        included_bytes += item["size_bytes"]

    require(
        included == names - {
            "manifest.json", "SHA256SUMS"
        },
        "Unlisted archive library.",
    )

    require(
        type(manifest.get("included_count")) is int
        and manifest["included_count"] == len(included),
        "Manifest library count mismatch.",
    )

    require(
        type(manifest.get("included_bytes")) is int
        and manifest["included_bytes"] == included_bytes,
        "Manifest total size mismatch.",
    )

    require(
        manifest.get("interpreter_included") is False,
        "Unsupported interpreter inclusion.",
    )

    complete = (
        len(included) == len(libraries)
        and manifest.get("interpreter") is None
    )

    require(
        manifest.get("all_dependencies_included")
        is complete,
        "Invalid dependency completeness flag.",
    )

    return len(included), included_bytes


def verify_policy_record(item, policy):
    from .library_policy import (
        LibraryApproval,
        LibraryDecision,
        classify_library,
        validate_approval,
    )

    require(
        isinstance(policy, dict),
        "Missing library policy record.",
    )

    require(
        set(policy) == {
            "name",
            "family",
            "category",
            "decision",
            "sha256",
            "license_expression",
            "evidence",
        },
        "Invalid library policy fields.",
    )

    require(
        policy["name"] == item["name"]
        and policy["sha256"] == item["sha256"],
        "Policy identity mismatch.",
    )

    category, family = classify_library(
        item["name"]
    )

    require(
        policy["category"] == category.value
        and policy["family"] == family,
        "Policy classification mismatch.",
    )

    require(
        policy["decision"] in {
            value.value
            for value in LibraryDecision
        },
        "Invalid policy decision.",
    )

    approved = (
        policy["decision"]
        == LibraryDecision.APPROVED.value
    )

    require(
        approved is item["included"],
        "Policy inclusion mismatch.",
    )

    if approved:
        validate_approval(
            LibraryApproval(
                name=policy["name"],
                sha256=policy["sha256"],
                license_expression=(
                    policy["license_expression"]
                ),
                evidence=policy["evidence"],
            )
        )
    else:
        require(
            policy["license_expression"] is None
            and policy["evidence"] is None,
            "Unexpected approval evidence.",
        )

    exclusions = {
        "system_excluded": "system",
        "runtime_excluded": "compiler_runtime",
    }

    expected = exclusions.get(
        policy["decision"]
    )

    require(
        expected is None
        or policy["category"] == expected,
        "Invalid policy exclusion.",
    )


def verify_version_record(manifest, item):
    from .version_resolution import (
        VersionEvidence,
        VersionSource,
        resolve_library_version,
    )

    documented = manifest.get(
        "versions_documented", False
    )

    require(
        type(documented) is bool,
        "Invalid version documentation flag.",
    )

    record = item.get("version_info")
    discovery = manifest.get("version_discovery")

    if not documented:
        require(
            record is None and discovery is None,
            "Unexpected version information.",
        )
        return

    require(
        isinstance(record, dict)
        and isinstance(discovery, dict),
        "Missing version information.",
    )

    require(
        set(discovery) == {
            "evidence",
            "issues",
            "inspected_files",
        },
        "Invalid discovery report.",
    )

    require(
        type(discovery["inspected_files"]) is int
        and discovery["inspected_files"] >= 0,
        "Invalid inspected file count.",
    )

    require(
        isinstance(discovery["evidence"], list)
        and len(discovery["evidence"]) <= 1024,
        "Invalid version evidence collection.",
    )

    require(
        isinstance(discovery["issues"], list)
        and len(discovery["issues"]) <= 1024,
        "Invalid discovery issues.",
    )

    for issue in discovery["issues"]:
        require(
            isinstance(issue, dict)
            and set(issue) == {
                "family",
                "relative_path",
                "reason",
            }
            and all(
                isinstance(value, str)
                for value in issue.values()
            ),
            "Invalid discovery issue.",
        )

    evidence = []

    for entry in discovery["evidence"]:
        require(
            isinstance(entry, dict)
            and set(entry) == {
                "family",
                "version",
                "source",
                "relative_path",
            },
            "Invalid version evidence fields.",
        )

        evidence.append(
            VersionEvidence(
                family=entry["family"],
                version=entry["version"],
                source=VersionSource(
                    entry["source"]
                ),
                relative_path=entry["relative_path"],
            )
        )

    expected = resolve_library_version(
        item["name"],
        evidence,
    ).to_dict()

    require(
        record == expected,
        "Library version information mismatch.",
    )

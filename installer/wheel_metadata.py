"""Static wheel metadata and compatibility verification."""

from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path
import hashlib
import hmac
import os
import stat
import sys
import zipfile

from installer.wheel_storage import (
    MAX_WHEEL_BYTES,
    VerifiedWheel,
    parse_wheel_filename,
)
from installer.python_dependencies import (
    normalize_package_name,
)


from installer.package_extras import (
    PackageExtraError,
    parse_declared_extras,
)


MAX_MEMBERS = 20000
MAX_MEMBER_BYTES = 128 * 1024 * 1024
MAX_EXPANDED_BYTES = 512 * 1024 * 1024
MAX_METADATA_BYTES = 1024 * 1024


class WheelMetadataError(ValueError):
    """Invalid or incompatible wheel metadata."""


@dataclass(frozen=True)
class WheelMetadata:
    name: str
    version: str
    requires_python: str | None
    requires_dist: tuple[str, ...]
    tags: tuple[str, ...]
    provides_extra: tuple[str, ...] = ()
    metadata_verified: bool = True
    compatibility_verified: bool = True
    record_contents_verified: bool = False
    dependency_closure_verified: bool = False
    installation_authorized: bool = False


def _packaging():
    """Use existing packaging support without installing it."""

    try:
        from packaging.tags import (
            parse_tag,
            sys_tags,
        )
        from packaging.specifiers import SpecifierSet
        from packaging.requirements import Requirement
        from packaging.version import Version

    except ImportError as exc:
        raise WheelMetadataError(
            "Packaging support unavailable."
        ) from exc

    return (
        parse_tag,
        sys_tags,
        SpecifierSet,
        Requirement,
        Version,
    )


def _single(message, key, *, required=True):
    values = message.get_all(key, [])

    if not values and not required:
        return None

    if len(values) != 1 or not str(values[0]).strip():
        raise WheelMetadataError(
            "Invalid metadata field: " + key
        )

    return str(values[0]).strip()


def _parse_message(raw):
    if (
        not raw
        or len(raw) > MAX_METADATA_BYTES
        or b"\x00" in raw
    ):
        raise WheelMetadataError(
            "Invalid metadata document."
        )

    message = BytesParser(
        policy=policy.default
    ).parsebytes(raw)

    if message.defects:
        raise WheelMetadataError(
            "Malformed metadata document."
        )

    return message


def _validate_member(info):
    name = info.filename

    if (
        not name
        or len(name) > 1024
        or name.startswith("/")
        or "\\" in name
        or any(
            ord(char) < 32
            or ord(char) > 126
            or char in '<>:"|?*'
            for char in name
        )
        or info.orig_filename != name
    ):
        raise WheelMetadataError(
            "Unsafe wheel archive path."
        )

    parts = name.rstrip("/").split("/")

    if any(
        not part
        or part in (".", "..")
        or part.endswith((" ", "."))
        or len(part) > 255
        for part in parts
    ):
        raise WheelMetadataError(
            "Unsafe wheel archive component."
        )

    mode = info.external_attr >> 16
    kind = stat.S_IFMT(mode)

    if (
        kind not in (
            0,
            stat.S_IFREG,
            stat.S_IFDIR,
        )
        or mode & 0o7000
        or info.flag_bits & 1
    ):
        raise WheelMetadataError(
            "Unsupported wheel archive member."
        )

    if (
        info.is_dir()
        and kind == stat.S_IFREG
    ) or (
        not info.is_dir()
        and kind == stat.S_IFDIR
    ):
        raise WheelMetadataError(
            "Wheel member type mismatch."
        )

    if (
        info.file_size < 0
        or info.file_size > MAX_MEMBER_BYTES
        or (info.is_dir() and info.file_size)
    ):
        raise WheelMetadataError(
            "Wheel member size exceeds limit."
        )

    if info.compress_type not in (
        zipfile.ZIP_STORED,
        zipfile.ZIP_DEFLATED,
    ):
        raise WheelMetadataError(
            "Unsupported wheel compression."
        )


def _read_verified_wheel(path, wheel):
    if not isinstance(wheel, VerifiedWheel):
        raise WheelMetadataError(
            "Verified wheel required."
        )

    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or ".." in path.parts
        or path.name != wheel.filename
    ):
        raise WheelMetadataError(
            "Invalid wheel path."
        )

    flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC
    )

    try:
        descriptor = os.open(path, flags)

        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.geteuid()
                or before.st_nlink != 1
                or stat.S_IMODE(before.st_mode) != 0o600
                or before.st_size != wheel.size
                or not 0 < before.st_size <= MAX_WHEEL_BYTES
            ):
                raise WheelMetadataError(
                    "Unsafe wheel file."
                )

            raw = stream.read(MAX_WHEEL_BYTES + 1)

            after = os.fstat(stream.fileno())
            current = path.lstat()

            def identity(info):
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

            if (
                identity(before) != identity(after)
                or identity(after) != identity(current)
                or len(raw) != wheel.size
            ):
                raise WheelMetadataError(
                    "Wheel changed during reading."
                )

    except OSError as exc:
        raise WheelMetadataError(
            "Wheel unavailable."
        ) from exc

    if not hmac.compare_digest(
        hashlib.sha256(raw).hexdigest(),
        wheel.sha256,
    ):
        raise WheelMetadataError(
            "Wheel SHA256 mismatch."
        )

    return raw


def inspect_wheel_metadata(path, wheel):
    """Inspect a hash-verified wheel without importing its code."""

    raw = _read_verified_wheel(path, wheel)

    identity = parse_wheel_filename(
        wheel.filename
    )

    if identity != wheel.identity:
        raise WheelMetadataError(
            "Wheel identity mismatch."
        )

    (
        parse_tag,
        sys_tags,
        SpecifierSet,
        Requirement,
        Version,
    ) = _packaging()

    try:
        filename_tags = parse_tag(
            identity.python_tag
            + "-"
            + identity.abi_tag
            + "-"
            + identity.platform_tag
        )

        if not filename_tags.intersection(
            set(sys_tags())
        ):
            raise WheelMetadataError(
                "Wheel is incompatible with current Python."
            )

        with zipfile.ZipFile(BytesIO(raw)) as archive:
            members = archive.infolist()

            if not 0 < len(members) <= MAX_MEMBERS:
                raise WheelMetadataError(
                    "Invalid wheel member count."
                )

            names = {}
            total = 0

            for info in members:
                _validate_member(info)

                key = info.filename.rstrip("/").casefold()

                if key in names:
                    raise WheelMetadataError(
                        "Duplicate wheel archive member."
                    )

                names[key] = info
                total += info.file_size

                if total > MAX_EXPANDED_BYTES:
                    raise WheelMetadataError(
                        "Expanded wheel size exceeds limit."
                    )

            for key in names:
                parts = key.split("/")

                for index in range(1, len(parts)):
                    parent = names.get(
                        "/".join(parts[:index])
                    )

                    if parent is not None and not parent.is_dir():
                        raise WheelMetadataError(
                            "Wheel file used as directory."
                        )

            roots = {
                info.filename.split("/")[0]
                for info in members
                if info.filename.split("/")[0].endswith(
                    ".dist-info"
                )
            }

            if len(roots) != 1:
                raise WheelMetadataError(
                    "Exactly one dist-info directory required."
                )

            root = next(iter(roots))

            distribution, separator, version = (
                root[:-len(".dist-info")].rpartition("-")
            )

            if (
                not separator
                or normalize_package_name(distribution)
                    != identity.name
                or Version(version) != Version(identity.version)
            ):
                raise WheelMetadataError(
                    "dist-info identity mismatch."
                )

            def read_metadata(filename):
                info = archive.getinfo(
                    root + "/" + filename
                )

                if (
                    info.is_dir()
                    or not 0 < info.file_size
                        <= MAX_METADATA_BYTES
                ):
                    raise WheelMetadataError(
                        "Invalid metadata member."
                    )

                with archive.open(info) as stream:
                    data = stream.read(
                        MAX_METADATA_BYTES + 1
                    )

                if len(data) != info.file_size:
                    raise WheelMetadataError(
                        "Metadata size mismatch."
                    )

                return data

            metadata = _parse_message(
                read_metadata("METADATA")
            )

            wheel_document = _parse_message(
                read_metadata("WHEEL")
            )

            read_metadata("RECORD")

            _single(metadata, "Metadata-Version")

            name = normalize_package_name(
                _single(metadata, "Name")
            )

            version = _single(metadata, "Version")

            if (
                name != identity.name
                or Version(version)
                    != Version(identity.version)
            ):
                raise WheelMetadataError(
                    "Wheel metadata identity mismatch."
                )

            if _single(
                wheel_document, "Wheel-Version"
            ) != "1.0":
                raise WheelMetadataError(
                    "Unsupported wheel format version."
                )

            if _single(
                wheel_document, "Root-Is-Purelib"
            ).lower() not in ("true", "false"):
                raise WheelMetadataError(
                    "Invalid wheel library type."
                )

            tags = set()

            for value in wheel_document.get_all(
                "Tag", []
            ):
                tags.update(parse_tag(str(value)))

            if tags != filename_tags:
                raise WheelMetadataError(
                    "Wheel metadata tags mismatch."
                )

            requires_python = _single(
                metadata,
                "Requires-Python",
                required=False,
            )

            if requires_python is not None:
                current = ".".join(
                    str(part)
                    for part in sys.version_info[:3]
                )

                if not SpecifierSet(
                    requires_python
                ).contains(current):
                    raise WheelMetadataError(
                        "Wheel Python requirement not satisfied."
                    )

            try:
                provides_extra = parse_declared_extras(
                    tuple(
                        str(value)
                        for value in metadata.get_all(
                            "Provides-Extra", []
                        )
                    )
                )
            except PackageExtraError as exc:
                raise WheelMetadataError(
                    "Invalid Provides-Extra metadata."
                ) from exc

            dependencies = []

            for value in metadata.get_all(
                "Requires-Dist", []
            ):
                requirement = Requirement(str(value))

                if requirement.url is not None:
                    raise WheelMetadataError(
                        "Direct URL dependency prohibited."
                    )

                dependencies.append(str(requirement))

            return WheelMetadata(
                name=name,
                version=version,
                requires_python=requires_python,
                requires_dist=tuple(dependencies),
                tags=tuple(
                    sorted(str(tag) for tag in tags)
                ),
                provides_extra=provides_extra,
            )

    except WheelMetadataError:
        raise

    except (
        ValueError,
        KeyError,
        OSError,
        RuntimeError,
        EOFError,
        zipfile.BadZipFile,
    ) as exc:
        raise WheelMetadataError(
            "Wheel metadata verification failed."
        ) from exc

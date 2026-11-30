"""Static verification of wheel entry points and script destinations."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import configparser
import re
import stat
import zipfile

from installer.wheel_metadata import (
    WheelMetadataError,
    _read_verified_wheel,
)

from installer.wheel_inventory import (
    WheelInventoryError,
    inspect_verified_inventory,
    verify_installation_inventory,
)

from installer.wheel_destinations import (
    WheelDestinationError,
    map_wheel_destination,
)


MAX_ENTRY_POINT_BYTES = 128 * 1024
MAX_ENTRY_POINTS = 512

SCRIPT_PATTERN = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}"
)

IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_]*"

REFERENCE_PATTERN = re.compile(
    rf"{IDENTIFIER}(?:\.{IDENTIFIER})*"
    rf":{IDENTIFIER}(?:\.{IDENTIFIER})*"
)

MODULE_REFERENCE_PATTERN = re.compile(
    rf"{IDENTIFIER}(?:\.{IDENTIFIER})*"
)

GROUP_PATTERN = re.compile(
    r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*"
)


class WheelEntryPointError(ValueError):
    """Unsafe or conflicting wheel entry point."""


@dataclass(frozen=True)
class WheelEntryPoint:
    package: str
    group: str
    name: str
    reference: str


@dataclass(frozen=True)
class GeneratedScript:
    package: str
    name: str
    reference: str
    destination: Path


@dataclass(frozen=True)
class VerifiedEntryPointInventory:
    entry_points: tuple[WheelEntryPoint, ...]
    scripts: tuple[GeneratedScript, ...]
    metadata_verified: bool = True
    static_script_destinations_verified: bool = True
    collisions_checked: bool = True
    generated_script_contents_verified: bool = False
    runtime_scheme_verified: bool = False
    authenticity_verified: bool = False
    installation_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def parse_entry_points(package, raw):
    """Parse restricted entry point metadata without importing it."""

    if (
        not isinstance(package, str)
        or not package
        or len(package) > 128
        or not isinstance(raw, bytes)
        or len(raw) > MAX_ENTRY_POINT_BYTES
    ):
        raise WheelEntryPointError(
            "Invalid entry point document."
        )

    try:
        content = raw.decode("utf-8")

        if any(
            ord(character) < 32
            and character not in "\r\n\t"
            or ord(character) == 127
            for character in content
        ):
            raise WheelEntryPointError(
                "Invalid entry point control character."
            )

        parser = configparser.ConfigParser(
            interpolation=None,
            strict=True,
            delimiters=("=",),
            empty_lines_in_values=False,
        )

        parser.optionxform = str

        parser.read_string(content)

        if parser.defaults() or re.search(
            r"^\s*\[DEFAULT\]\s*$",
            content,
            re.MULTILINE,
        ):
            raise WheelEntryPointError(
                "Entry point defaults prohibited."
            )

        entries = []
        seen = set()

        for group in parser.sections():
            if GROUP_PATTERN.fullmatch(group) is None:
                raise WheelEntryPointError(
                    "Invalid entry point group."
                )

            for name, reference in parser.items(
                group, raw=True
            ):
                if len(entries) >= MAX_ENTRY_POINTS:
                    raise WheelEntryPointError(
                        "Entry point limit exceeded."
                    )

                if (
                    SCRIPT_PATTERN.fullmatch(name) is None
                    or name.endswith(".")
                    or len(reference) > 1024
                    or (
                        REFERENCE_PATTERN.fullmatch(
                            reference
                        ) is None
                        and (
                            group in {
                                "console_scripts",
                                "gui_scripts",
                            }
                            or MODULE_REFERENCE_PATTERN.fullmatch(
                                reference
                            ) is None
                        )
                    )
                ):
                    raise WheelEntryPointError(
                        "Invalid entry point reference or name."
                    )

                identity = (
                    group.casefold(),
                    name.casefold(),
                )

                if identity in seen:
                    raise WheelEntryPointError(
                        "Duplicate entry point."
                    )

                seen.add(identity)

                entries.append(
                    WheelEntryPoint(
                        package=package,
                        group=group,
                        name=name,
                        reference=reference,
                    )
                )

        return tuple(
            sorted(
                entries,
                key=lambda item: (
                    item.group,
                    item.name,
                ),
            )
        )

    except WheelEntryPointError:
        raise

    except (
        UnicodeError,
        configparser.Error,
        ValueError,
    ) as exc:
        raise WheelEntryPointError(
            "Entry point parsing failed."
        ) from exc


def inspect_wheel_entry_points(path, wheel):
    """Read entry points from verified wheel bytes."""

    try:
        inventory = inspect_verified_inventory(
            path, wheel
        )

        member = (
            inventory.dist_info + "/entry_points.txt"
        )

        raw = _read_verified_wheel(path, wheel)

        with zipfile.ZipFile(BytesIO(raw)) as archive:
            candidates = [
                name
                for name in inventory.members
                if name.casefold().endswith(
                    ".dist-info/entry_points.txt"
                )
            ]

            if candidates and candidates != [member]:
                raise WheelEntryPointError(
                    "Unexpected entry point metadata location."
                )

            if not candidates:
                return inventory, ()

            info = archive.getinfo(member)

            if info.file_size > MAX_ENTRY_POINT_BYTES:
                raise WheelEntryPointError(
                    "Entry point document too large."
                )

            with archive.open(info) as stream:
                content = stream.read(
                    MAX_ENTRY_POINT_BYTES + 1
                )

            entries = parse_entry_points(
                inventory.package,
                content,
            )

        if _read_verified_wheel(path, wheel) != raw:
            raise WheelEntryPointError(
                "Entry point archive changed."
            )

        return inventory, entries

    except WheelEntryPointError:
        raise

    except (
        WheelInventoryError,
        WheelMetadataError,
        zipfile.BadZipFile,
        OSError,
        ValueError,
        RuntimeError,
        EOFError,
        KeyError,
    ) as exc:
        raise WheelEntryPointError(
            "Wheel entry point verification failed."
        ) from exc


def _check_existing_script(destination):
    """Reject existing names, including case variants."""

    parent = destination.parent

    try:
        if not stat.S_ISDIR(parent.lstat().st_mode):
            raise WheelEntryPointError(
                "Unsafe script directory."
            )

        for existing in parent.iterdir():
            if (
                existing.name.casefold()
                == destination.name.casefold()
            ):
                raise WheelEntryPointError(
                    "Generated script already exists."
                )

    except OSError as exc:
        raise WheelEntryPointError(
            "Script directory verification failed."
        ) from exc


def verify_entry_point_inventory(targets, wheels):
    """Reserve generated script paths without creating scripts."""

    try:
        installation = verify_installation_inventory(
            targets,
            wheels,
        )

        occupied = {
            tuple(
                part.casefold()
                for part in item.destination.relative_to(
                    targets.environment_root
                ).parts
            )
            for item in installation.destinations.destinations
        }

        occupied_directories = {
            path[:index]
            for path in occupied
            for index in range(1, len(path))
        }

        entries = []
        scripts = []

        for path, wheel in wheels:
            inventory, discovered = (
                inspect_wheel_entry_points(path, wheel)
            )

            if inventory not in installation.wheels:
                raise WheelEntryPointError(
                    "Entry point inventory mismatch."
                )

            entries.extend(discovered)

            if len(entries) > MAX_ENTRY_POINTS:
                raise WheelEntryPointError(
                    "Combined entry point limit exceeded."
                )

            # Normalize only versioned console aliases belonging
            # to the same verified pip wheel. Keep the original
            # metadata in the combined entry point inventory.
            pip_primary = next(
                (
                    entry for entry in discovered
                    if entry.package == "pip"
                    and entry.group == "console_scripts"
                    and entry.name == "pip"
                ),
                None,
            )

            for entry in discovered:
                if (
                    pip_primary is not None
                    and entry.package == "pip"
                    and entry.group == "console_scripts"
                    and entry.name != "pip"
                ):
                    import re

                    if re.fullmatch(
                        r"pip[0-9]+(?:[.][0-9]+)?",
                        entry.name,
                    ):
                        if entry.reference != pip_primary.reference:
                            raise WheelEntryPointError(
                                "Conflicting pip console alias."
                            )

                        # pip regenerates these versioned aliases
                        # from its primary console entry point.
                        continue

                if entry.group not in {
                    "console_scripts",
                    "gui_scripts",
                }:
                    continue

                name = entry.name

                # pip has special versioned launcher
                # generation rules. Reserve all expected
                # variants conservatively.

                names = [name]

                if (
                    entry.package == "pip"
                    and entry.group == "console_scripts"
                    and name == "pip"
                ):
                    major, minor = (
                        targets.python_version[:2]
                    )

                    names.extend([
                        f"pip{major}",
                        f"pip{major}.{minor}",
                    ])

                for script_name in names:
                    member = (
                        inventory.dist_info.removesuffix(
                            ".dist-info"
                        )
                        + ".data/scripts/"
                        + script_name
                    )

                    mapped = map_wheel_destination(
                        targets,
                        inventory.package,
                        inventory.dist_info,
                        member,
                    )

                    destination = mapped.destination

                    key = tuple(
                        part.casefold()
                        for part in destination.relative_to(
                            targets.environment_root
                        ).parts
                    )

                    if (
                        key in occupied
                        or key in occupied_directories
                        or any(
                            key[:index] in occupied
                            for index in range(
                                1, len(key)
                            )
                        )
                    ):
                        raise WheelEntryPointError(
                            "Generated script collision."
                        )

                    _check_existing_script(destination)

                    occupied.add(key)

                    scripts.append(
                        GeneratedScript(
                            package=entry.package,
                            name=script_name,
                            reference=entry.reference,
                            destination=destination,
                        )
                    )

                    if len(scripts) > MAX_ENTRY_POINTS:
                        raise WheelEntryPointError(
                            "Generated script limit exceeded."
                        )

        if verify_installation_inventory(
            targets,
            wheels,
        ) != installation:
            raise WheelEntryPointError(
                "Installation inventory changed."
            )

        for script in scripts:
            _check_existing_script(
                script.destination
            )

        return VerifiedEntryPointInventory(
            entry_points=tuple(
                sorted(
                    entries,
                    key=lambda item: (
                        item.package,
                        item.group,
                        item.name,
                    ),
                )
            ),
            scripts=tuple(
                sorted(
                    scripts,
                    key=lambda item: str(
                        item.destination
                    ),
                )
            ),
        )

    except WheelEntryPointError:
        raise

    except (
        WheelInventoryError,
        WheelDestinationError,
        OSError,
    ) as exc:
        raise WheelEntryPointError(
            "Generated script verification failed."
        ) from exc


def expected_generated_script_content(
    interpreter,
    reference,
):
    """Derive supported Linux pip launcher bytes independently.

    This helper does not execute or import installed packages.
    It does not authorize installation or startup.
    """

    import keyword
    import re

    from pathlib import Path

    if (
        type(interpreter) is not type(Path())
        or not interpreter.is_absolute()
        or interpreter.name != "python"
        or ".." in interpreter.parts
        or interpreter.parent.name != "bin"
        or interpreter.parent.parent.name != ".venv"
    ):
        raise WheelEntryPointError(
            "Invalid generated script interpreter."
        )

    executable = str(interpreter)

    # Deliberately restrict the supported shell-path grammar.
    # Unsupported paths must not produce trusted script evidence.
    if not re.fullmatch(
        r"/[A-Za-z0-9_./ +@-]+",
        executable,
    ):
        raise WheelEntryPointError(
            "Unsupported generated script interpreter path."
        )

    if (
        type(reference) is not str
        or not reference
        or len(reference) > 1024
        or reference.count(":") != 1
    ):
        raise WheelEntryPointError(
            "Invalid generated script reference."
        )

    module, function = reference.split(":", 1)

    for component in (
        module.split(".") + function.split(".")
    ):
        if (
            not re.fullmatch(
                r"[A-Za-z_][A-Za-z0-9_]*",
                component,
            )
            or keyword.iskeyword(component)
        ):
            raise WheelEntryPointError(
                "Unsafe generated script reference."
            )

    executable_bytes = executable.encode("utf-8")

    if b" " in executable_bytes:
        executable_bytes = (
            b'"' + executable_bytes + b'"'
        )

    if (
        b" " not in executable_bytes
        and len(executable_bytes) + 3 <= 127
    ):
        shebang = (
            b"#!" + executable_bytes + b"\n"
        )
    else:
        shebang = (
            b"#!/bin/sh\n"
            + b"\x27\x27\x27exec\x27 "
            + executable_bytes
            + b' "$0" "$@"\n'
            + b"\x27 \x27\x27\x27\n"
        )

    body = (
        "# -*- coding: utf-8 -*-\n"
        "import re\n"
        "import sys\n"
        f"from {module} import "
        f"{function.split('.')[0]}\n"
        "if __name__ == '__main__':\n"
        "    sys.argv[0] = re.sub("
        "r'(-script\\.pyw|\\.exe)?$', "
        "'', sys.argv[0])\n"
        f"    sys.exit({function}())\n"
    ).encode("utf-8")

    content = shebang + body

    try:
        compile(
            content,
            "<expected-generated-script>",
            "exec",
        )
    except (SyntaxError, ValueError) as exc:
        raise WheelEntryPointError(
            "Invalid generated script content."
        ) from exc

    return content


def expected_generated_script_file(
    environment_root,
    interpreter,
    script,
):
    """Build a file-integrity record from a reserved launcher."""

    import hashlib

    from pathlib import Path

    from installer.installed_file_integrity import (
        ExpectedInstalledFile,
    )

    if (
        not isinstance(environment_root, Path)
        or not environment_root.is_absolute()
        or environment_root.name != ".venv"
        or ".." in environment_root.parts
        or environment_root.resolve() != environment_root
        or interpreter != environment_root / "bin" / "python"
        or type(script) is not GeneratedScript
    ):
        raise WheelEntryPointError(
            "Generated script environment mismatch."
        )

    if (
        type(script.name) is not str
        or not script.name
        or script.name in {".", ".."}
        or "/" in script.name
        or "\\" in script.name
        or any(
            ord(character) < 32
            or ord(character) == 127
            for character in script.name
        )
        or script.destination
            != environment_root / "bin" / script.name
    ):
        raise WheelEntryPointError(
            "Generated script destination mismatch."
        )

    content = expected_generated_script_content(
        interpreter,
        script.reference,
    )

    return ExpectedInstalledFile(
        relative_path=(
            script.destination.relative_to(
                environment_root
            ).as_posix()
        ),
        size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )


def verify_generated_script_permissions(
    environment_root,
    interpreter,
    script,
):
    """Verify launcher content and restrictive Linux file metadata.

    No installed package is imported or executed.
    This verification does not authorize startup.
    """

    import hashlib
    import os
    import stat

    record = expected_generated_script_file(
        environment_root,
        interpreter,
        script,
    )

    destination = script.destination

    def identity(info):

        return (
            info.st_dev,
            info.st_ino,
            info.st_uid,
            info.st_gid,
            info.st_mode,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    def validate_metadata(info):

        if not stat.S_ISREG(info.st_mode):
            raise WheelEntryPointError(
                "Generated script is not a regular file."
            )

        if info.st_uid != os.geteuid():
            raise WheelEntryPointError(
                "Generated script owner mismatch."
            )

        if info.st_nlink != 1:
            raise WheelEntryPointError(
                "Generated script hardlink rejected."
            )

        mode = stat.S_IMODE(info.st_mode)

        if mode & 0o7000:
            raise WheelEntryPointError(
                "Generated script special permissions rejected."
            )

        if mode & 0o022:
            raise WheelEntryPointError(
                "Generated script unsafe write permissions."
            )

        if mode & 0o500 != 0o500:
            raise WheelEntryPointError(
                "Generated script owner read/execute required."
            )

        if mode not in {0o700, 0o750, 0o755}:
            raise WheelEntryPointError(
                "Unsupported generated script permissions."
            )

        if info.st_size != record.size:
            raise WheelEntryPointError(
                "Generated script size mismatch."
            )

    descriptors = []

    try:

        directory_flags = (
            os.O_RDONLY
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | os.O_CLOEXEC
        )

        root_fd = os.open(
            environment_root,
            directory_flags,
        )

        descriptors.append(root_fd)

        scripts_fd = os.open(
            "bin",
            directory_flags,
            dir_fd=root_fd,
        )

        descriptors.append(scripts_fd)

        root_info = os.fstat(root_fd)
        scripts_info = os.fstat(scripts_fd)

        for info in (root_info, scripts_info):

            if info.st_uid != os.geteuid():
                raise WheelEntryPointError(
                    "Generated script directory owner mismatch."
                )

            if stat.S_IMODE(info.st_mode) & 0o022:
                raise WheelEntryPointError(
                    "Generated script directory is writable."
                )

        before = os.stat(
            script.name,
            dir_fd=scripts_fd,
            follow_symlinks=False,
        )

        validate_metadata(before)

        file_fd = os.open(
            script.name,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=scripts_fd,
        )

        descriptors.append(file_fd)

        opened = os.fstat(file_fd)

        validate_metadata(opened)

        if identity(opened) != identity(before):
            raise WheelEntryPointError(
                "Generated script identity changed."
            )

        content = bytearray()

        while len(content) <= record.size:

            chunk = os.read(
                file_fd,
                min(
                    65536,
                    record.size + 1 - len(content),
                ),
            )

            if not chunk:
                break

            content.extend(chunk)

        if len(content) != record.size:
            raise WheelEntryPointError(
                "Generated script content size mismatch."
            )

        if hashlib.sha256(content).hexdigest() != record.sha256:
            raise WheelEntryPointError(
                "Generated script SHA256 mismatch."
            )

        after = os.fstat(file_fd)

        validate_metadata(after)

        current = os.stat(
            script.name,
            dir_fd=scripts_fd,
            follow_symlinks=False,
        )

        if not (
            identity(before)
            == identity(opened)
            == identity(after)
            == identity(current)
        ):
            raise WheelEntryPointError(
                "Generated script changed during verification."
            )

        if identity(os.lstat(destination)) != identity(after):
            raise WheelEntryPointError(
                "Generated script destination changed."
            )

        if (
            identity(os.lstat(environment_root))
            != identity(root_info)
            or identity(os.fstat(root_fd))
            != identity(root_info)
            or identity(os.lstat(environment_root / "bin"))
            != identity(scripts_info)
            or identity(os.fstat(scripts_fd))
            != identity(scripts_info)
        ):
            raise WheelEntryPointError(
                "Generated script directory changed."
            )

        return record

    except OSError as exc:

        raise WheelEntryPointError(
            "Generated script filesystem verification failed."
        ) from exc

    finally:

        for descriptor in reversed(descriptors):
            os.close(descriptor)

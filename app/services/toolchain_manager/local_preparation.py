"""Prepare local toolchain metadata inside a locked transaction."""

from contextlib import contextmanager
from pathlib import Path

from .local_archive import LocalArchiveError
from .local_transaction import stage_locked_local_toolchain
from .local_metadata import prepare_local_metadata
from .operation_scope import operation_active
from .installation_metadata import (
    METADATA_FILENAME,
    read_metadata,
    write_metadata,
)


@contextmanager
def prepare_local_toolchain(
    archive_path,
    toolchain_root,
    *,
    toolchain_id,
    version,
    expected_sha256,
    expected_size,
    strip_components=0,
):
    """Prepare a staged package without activating installation."""

    root = Path(toolchain_root)

    with stage_locked_local_toolchain(
        archive_path,
        root,
        toolchain_id=toolchain_id,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
        strip_components=strip_components,
    ) as staged:

        root = root.resolve(strict=True)

        if not operation_active(root):
            raise LocalArchiveError(
                "Toolchain operation lock unavailable."
            )

        metadata = prepare_local_metadata(
            staged, version=version
        )

        if (
            metadata.toolchain_id != toolchain_id
            or metadata.sha256 != expected_sha256.lower()
            or metadata.size_bytes != expected_size
        ):
            raise LocalArchiveError(
                "Staged metadata identity mismatch."
            )

        workspace = Path(staged["transaction_workspace"])
        target = Path(staged["directory"])

        if (
            workspace.parent != root
            or not workspace.name.startswith(
                ".speedy-local-transaction-"
            )
            or workspace.is_symlink()
            or not workspace.is_dir()
            or target != workspace / "staging" / toolchain_id
            or target.parent.is_symlink()
            or target.is_symlink()
            or not target.is_dir()
        ):
            raise LocalArchiveError(
                "Invalid transaction directory."
            )

        metadata_path = target / METADATA_FILENAME

        if metadata_path.exists() or metadata_path.is_symlink():
            raise LocalArchiveError(
                "Archive contains reserved metadata."
            )

        write_metadata(target, metadata)

        verified = read_metadata(
            target, expected_id=toolchain_id
        )

        if verified != metadata:
            raise LocalArchiveError(
                "Metadata verification failed."
            )

        if not operation_active(root):
            raise LocalArchiveError(
                "Toolchain operation lock lost."
            )

        yield {
            **staged,
            "metadata": verified,
            "metadata_verified": True,
            "prepared": True,
            "installed": False,
            "installation_authorized": False,
        }


def install_prepared_sdk_archive(
    archive_path,
    toolchain_root,
    *,
    method,
    toolchain_id,
    version,
    expected_sha256,
    expected_size,
    strip_components=0,
    confirmed=False,
    template=None,
    api_level=None,
):
    """Activate a prepared local SDK archive without overwriting."""
    import os
    import ctypes

    from .local_activation import (
        plan_local_activation,
        revalidate_local_activation,
    )

    if confirmed is not True:
        raise LocalArchiveError(
            "Explicit SDK installation confirmation required."
        )

    if method not in ("ANDK", "OESDK"):
        raise LocalArchiveError(
            "Unsupported SDK installation method."
        )

    if method == "ANDK":
        if type(template) is not dict:
            raise LocalArchiveError(
                "Android build template required."
            )

        if template.get("id") != toolchain_id:
            raise LocalArchiveError(
                "Android template and toolchain ID differ."
            )

        if template.get("method") != "ANDK":
            raise LocalArchiveError(
                "Invalid Android template method."
            )

        allowed = ANDROID_TEMPLATE_API_LEVELS.get(
            toolchain_id
        )

        if allowed is None:
            raise LocalArchiveError(
                "Unsupported Android template."
            )

        if api_level is None and len(allowed) == 1:
            api_level = allowed[0]

        if type(api_level) is not int or api_level not in allowed:
            raise LocalArchiveError(
                "Invalid Android template API level."
            )

    if method == "ANDK":
        original = parse_android_template_settings(template)

        if api_level != original["api_level"]:
            raise LocalArchiveError(
                "Original Android API level mismatch."
            )

    with prepare_local_toolchain(
        archive_path,
        toolchain_root,
        toolchain_id=toolchain_id,
        version=version,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
        strip_components=strip_components,
    ) as prepared:

        root = Path(toolchain_root).resolve(strict=True)
        staged = Path(prepared["directory"])
        target = root / toolchain_id

        if not operation_active(root):
            raise LocalArchiveError(
                "Toolchain operation lock unavailable."
            )

        if target.exists() or target.is_symlink():
            raise LocalArchiveError(
                "Existing toolchain must use the update workflow."
            )

        if prepared.get("metadata_verified") is not True:
            raise LocalArchiveError(
                "SDK metadata verification failed."
            )

        target_configuration = None

        if method == "ANDK":
            target_configuration = resolve_android_template_target(
                staged,
                template,
                api_level=api_level,
            )

            if (
                target_configuration.get(
                    "target_layout_verified"
                ) is not True
                or target_configuration.get(
                    "template_target_verified"
                ) is not True
            ):
                raise LocalArchiveError(
                    "Android target verification failed."
                )

        else:
            inspect_openembedded_sdk_layout(staged)
            if not (staged / "sysroots").is_dir():
                raise LocalArchiveError(
                    "OpenEmbedded SDK layout not recognized."
                )

            raise LocalArchiveError(
                "OpenEmbedded relocation must be verified "
                "before activation."
            )

        if method == "ANDK":
            stored_target = write_android_target_metadata(
                staged, template
            )

            if read_android_target_metadata(
                staged, template
            ) != stored_target:
                raise LocalArchiveError(
                    "Android target metadata verification failed."
                )

        plan = plan_local_activation(root, prepared)

        if (
            plan.backup_required
            or plan.destination_identity is not None
            or plan.staged_directory != staged
            or plan.destination != target
        ):
            raise LocalArchiveError(
                "Unsafe SDK activation plan."
            )

        revalidate_local_activation(root, prepared, plan)

        # Linux atomic rename with RENAME_NOREPLACE.
        # Never fall back to an overwriting rename.
        libc = ctypes.CDLL(None, use_errno=True)
        rename = getattr(libc, "renameat2", None)

        if rename is None:
            raise LocalArchiveError(
                "Atomic no-replace activation unavailable."
            )

        rename.argtypes = (
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        )
        rename.restype = ctypes.c_int

        if rename(
            -100, os.fsencode(staged),
            -100, os.fsencode(target),
            1,
        ) != 0:
            error = ctypes.get_errno()
            raise LocalArchiveError(
                "SDK activation failed: " + os.strerror(error)
            )

        return {
            "toolchain_id": toolchain_id,
            "method": method,
            "directory": str(target),
            "installed": True,
            "archive_verified": True,
            "metadata_verified": True,
            "compiler_verified": False,
            "target_layout_verified": (
                target_configuration is not None
            ),
            "api_level": api_level,
            "build_started": False,
            "checkout_started": False,
        }


def validate_android_ndk_layout(directory):
    """Validate the local Linux NDK layout without execution."""
    import os

    root = Path(directory).resolve(strict=True)

    prebuilt = (
        root / "toolchains" / "llvm"
        / "prebuilt" / "linux-x86_64"
    )

    def checked(relative, *, executable=False, directory=False):
        candidate = prebuilt / relative

        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, RuntimeError, ValueError) as exc:
            raise LocalArchiveError(
                "Missing or unsafe NDK component: " + relative
            ) from exc

        if directory:
            valid = resolved.is_dir()
        else:
            valid = (
                resolved.is_file()
                and resolved.stat().st_size > 0
            )

        if not valid:
            raise LocalArchiveError(
                "Invalid NDK component: " + relative
            )

        if executable and not os.access(resolved, os.X_OK):
            raise LocalArchiveError(
                "NDK tool is not executable: " + relative
            )

        return resolved

    tools = {}

    for name in ("clang", "clang++", "llvm-ar"):
        tools[name] = str(
            checked("bin/" + name, executable=True)
        )

    checked("sysroot/usr/include", directory=True)
    checked("sysroot/usr/lib", directory=True)

    return {
        "layout_verified": True,
        "compiler_files_verified": True,
        "compiler_execution_verified": False,
        "tools": tools,
        "sysroot": str(prebuilt / "sysroot"),
    }


def resolve_android_ndk_target(directory, *, api_level):
    """Resolve an ARMv7 Android compiler without execution."""
    import os

    if type(api_level) is not int or not 16 <= api_level <= 100:
        raise LocalArchiveError("Invalid Android API level.")

    layout = validate_android_ndk_layout(directory)
    root = Path(directory).resolve(strict=True)

    prebuilt = (
        root / "toolchains" / "llvm"
        / "prebuilt" / "linux-x86_64"
    )

    target = "armv7a-linux-androideabi"
    prefix = target + str(api_level)

    def checked(candidate, *, directory=False):
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, RuntimeError, ValueError) as exc:
            raise LocalArchiveError(
                "Missing or unsafe Android target component."
            ) from exc

        if directory:
            valid = resolved.is_dir()
        else:
            valid = (
                resolved.is_file()
                and resolved.stat().st_size > 0
                and os.access(resolved, os.X_OK)
            )

        if not valid:
            raise LocalArchiveError(
                "Invalid Android target component."
            )

        # Preserve wrapper names: the compiler may derive
        # its target from the invoked filename.
        return str(candidate)

    cc = checked(prebuilt / "bin" / (prefix + "-clang"))
    cxx = checked(prebuilt / "bin" / (prefix + "-clang++"))

    ar = checked(prebuilt / "bin" / "llvm-ar")
    ranlib = checked(prebuilt / "bin" / "llvm-ranlib")
    strip = checked(prebuilt / "bin" / "llvm-strip")

    library = checked(
        prebuilt / "sysroot" / "usr" / "lib"
        / "arm-linux-androideabi" / str(api_level),
        directory=True,
    )

    return {
        "method": "ANDK",
        "architecture": "armv7a",
        "target": target,
        "api_level": api_level,
        "sysroot": layout["sysroot"],
        "target_library_directory": library,
        "environment": {
            "CC": cc,
            "CXX": cxx,
            "AR": ar,
            "RANLIB": ranlib,
            "STRIP": strip,
        },
        "target_layout_verified": True,
        "compiler_execution_verified": False,
        "build_started": False,
        "execution_authorized": False,
    }


ANDROID_TEMPLATE_API_LEVELS = {
    "android_nougat_arm": (24,),
    "android_oreo_arm": (26,),
    "android_pie_arm": (28,),
    "android_10_arm": (29,),
    "android_11_arm": (30,),
    "android_12_arm": (31,),
    "android_13_arm": (33,),
    "android_14_arm": (34,),
    "android_15_arm": (35,),
}


def resolve_android_template_target(
    directory,
    template,
    *,
    api_level=None,
):
    """Resolve a supported Android template against a local NDK."""
    if type(template) is not dict:
        raise LocalArchiveError("Invalid Android template.")

    if template.get("method") != "ANDK":
        raise LocalArchiveError("Android template required.")

    template_id = template.get("id")

    if type(template_id) is not str:
        raise LocalArchiveError("Invalid Android template ID.")

    allowed = ANDROID_TEMPLATE_API_LEVELS.get(template_id)

    if allowed is None:
        raise LocalArchiveError("Unsupported Android template.")

    if api_level is None:
        if len(allowed) != 1:
            raise LocalArchiveError(
                "Explicit Android API selection required."
            )
        api_level = allowed[0]

    if type(api_level) is not int or api_level not in allowed:
        raise LocalArchiveError(
            "API level does not match Android template."
        )

    original = parse_android_template_settings(template)

    if api_level != original["api_level"]:
        raise LocalArchiveError(
            "API level differs from original template."
        )

    result = resolve_android_ndk_target(
        directory,
        api_level=api_level,
    )

    return {
        **result,
        "template_id": template_id,
        "supported_api_levels": list(allowed),
        "template_target_verified": True,
        "original_settings": original,
    }


def parse_android_template_settings(template):
    """Read original ANDK settings as data, never as shell code."""
    import re

    if type(template) is not dict:
        raise LocalArchiveError("Invalid Android template.")

    if template.get("method") != "ANDK":
        raise LocalArchiveError("Android template required.")

    template_id = template.get("id")

    if type(template_id) is not str:
        raise LocalArchiveError("Invalid Android template ID.")

    allowed = ANDROID_TEMPLATE_API_LEVELS.get(template_id)

    if allowed is None:
        raise LocalArchiveError("Unsupported Android template.")

    settings = template.get("settings")

    expected = {
        "ANDK_API": str(allowed[0]),
        "ANDK_ABI": "armeabi-v7a",
        "ANDK_ARCH": "arm",
        "ANDK_ARCH_BITNESS": "32",
        "ANDK_HOST": "arm-linux-androideabi",
        "ANDK_SSL_TARGET": "android-arm",
    }

    if type(settings) is not dict or set(settings) != set(expected):
        raise LocalArchiveError(
            "Incomplete Android template settings."
        )

    parsed = {}

    for key, expected_value in expected.items():
        raw = settings[key]

        if type(raw) is not str:
            raise LocalArchiveError(
                "Invalid Android setting type."
            )

        match = re.fullmatch(
            r'"([A-Za-z0-9_.-]+)"(?:[ \t]+#[^\r\n]*)?',
            raw,
        )

        if match is None or match.group(1) != expected_value:
            raise LocalArchiveError(
                "Invalid Android template setting: " + key
            )

        parsed[key] = match.group(1)

    return {
        "api_level": int(parsed["ANDK_API"]),
        "abi": parsed["ANDK_ABI"],
        "architecture": parsed["ANDK_ARCH"],
        "bitness": int(parsed["ANDK_ARCH_BITNESS"]),
        "host": parsed["ANDK_HOST"],
        "openssl_target": parsed["ANDK_SSL_TARGET"],
        "original_settings_verified": True,
    }


def write_android_target_metadata(directory, template):
    """Persist portable Android target settings in the staged SDK."""
    import json
    import os

    root = Path(directory).resolve(strict=True)
    original = parse_android_template_settings(template)

    metadata = {
        "schema_version": 1,
        "method": "ANDK",
        "template_id": template["id"],
        "api_level": original["api_level"],
        "abi": original["abi"],
        "architecture": original["architecture"],
        "bitness": original["bitness"],
        "host": original["host"],
        "openssl_target": original["openssl_target"],
    }

    destination = root / ".speedy-android-target.json"

    flags = (
        os.O_WRONLY | os.O_CREAT | os.O_EXCL
        | os.O_NOFOLLOW
    )

    try:
        fd = os.open(destination, flags, 0o600)
    except OSError as exc:
        raise LocalArchiveError(
            "Android target metadata destination unavailable."
        ) from exc

    with os.fdopen(fd, "w", encoding="utf-8") as output:
        json.dump(metadata, output, sort_keys=True, indent=2)
        output.write(chr(10))

    return metadata


def read_android_target_metadata(directory, template):
    """Validate stored target settings against the local template."""
    import json
    import os
    import stat

    root = Path(directory).resolve(strict=True)
    original = parse_android_template_settings(template)

    expected = {
        "schema_version": 1,
        "method": "ANDK",
        "template_id": template["id"],
        "api_level": original["api_level"],
        "abi": original["abi"],
        "architecture": original["architecture"],
        "bitness": original["bitness"],
        "host": original["host"],
        "openssl_target": original["openssl_target"],
    }

    def unique_pairs(pairs):
        result = {}

        for key, value in pairs:
            if key in result:
                raise LocalArchiveError(
                    "Duplicate Android metadata field."
                )
            result[key] = value

        return result

    try:
        fd = os.open(
            root / ".speedy-android-target.json",
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
        )

        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise LocalArchiveError(
                    "Invalid Android metadata file."
                )

            raw = source.read(8193)

        if len(raw) > 8192:
            raise LocalArchiveError(
                "Android metadata exceeds size limit."
            )

        actual = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique_pairs,
        )

    except (OSError, ValueError, UnicodeError) as exc:
        raise LocalArchiveError(
            "Invalid Android target metadata."
        ) from exc

    if type(actual) is not dict or set(actual) != set(expected):
        raise LocalArchiveError(
            "Invalid Android metadata fields."
        )

    for key, value in expected.items():
        if type(actual[key]) is not type(value) or actual[key] != value:
            raise LocalArchiveError(
                "Android metadata mismatch: " + key
            )

    return actual


def prepare_android_builder_configuration(
    toolchain_root,
    template,
):
    """Resolve installed Android target settings without execution."""

    original = parse_android_template_settings(template)
    root = Path(toolchain_root).resolve(strict=True)
    directory = root / template["id"]

    if directory.is_symlink() or not directory.is_dir():
        raise LocalArchiveError(
            "Android toolchain unavailable."
        )

    metadata = read_android_target_metadata(
        directory, template
    )

    target = resolve_android_template_target(
        directory, template
    )

    if (
        target.get("target_layout_verified") is not True
        or target.get("template_target_verified") is not True
        or target.get("original_settings") != original
        or target.get("api_level") != metadata["api_level"]
    ):
        raise LocalArchiveError(
            "Android builder configuration mismatch."
        )

    return {
        "toolchain_id": template["id"],
        "method": "ANDK",
        "directory": str(directory),
        "api_level": metadata["api_level"],
        "abi": metadata["abi"],
        "architecture": metadata["architecture"],
        "bitness": metadata["bitness"],
        "host": metadata["host"],
        "openssl_target": metadata["openssl_target"],
        "sysroot": target["sysroot"],
        "environment": dict(target["environment"]),
        "metadata_verified": True,
        "target_layout_verified": True,
        "compiler_execution_verified": False,
        "planning_only": True,
        "execution_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def inspect_openembedded_sdk_layout(directory):
    """Inspect an extracted OpenEmbedded SDK without execution."""
    root = Path(directory).resolve(strict=True)

    def checked(candidate, *, directory=False):
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, RuntimeError, ValueError) as exc:
            raise LocalArchiveError(
                "Missing or unsafe OpenEmbedded SDK component."
            ) from exc

        if directory:
            valid = resolved.is_dir()
        else:
            valid = (
                resolved.is_file()
                and 0 < resolved.stat().st_size <= 1048576
            )

        if not valid:
            raise LocalArchiveError(
                "Invalid OpenEmbedded SDK component."
            )

        return resolved

    sysroots = checked(
        root / "sysroots",
        directory=True,
    )

    environments = sorted(
        root.glob("environment-setup-*")
    )

    if not environments or len(environments) > 32:
        raise LocalArchiveError(
            "Invalid OpenEmbedded environment count."
        )

    targets = []

    for environment in environments:
        if environment.is_symlink():
            raise LocalArchiveError(
                "SDK environment script is a symbolic link."
            )

        checked(environment)

        target = environment.name.removeprefix(
            "environment-setup-"
        )

        if not target or any(
            not (
                c.isascii()
                and (c.isalnum() or c in "_.-")
            )
            for c in target
        ):
            raise LocalArchiveError(
                "Invalid OpenEmbedded target name."
            )

        targets.append({
            "target": target,
            "environment_file": environment.name,
        })

    entries = []

    for candidate in sysroots.iterdir():
        if len(entries) >= 128:
            raise LocalArchiveError(
                "Too many OpenEmbedded sysroot entries."
            )

        if candidate.is_symlink():
            raise LocalArchiveError(
                "SDK sysroot entry is a symbolic link."
            )

        if candidate.is_dir():
            checked(candidate, directory=True)
            entries.append(candidate.name)

    if len(entries) < 2:
        raise LocalArchiveError(
            "Native and target sysroots required."
        )

    return {
        "method": "OESDK",
        "targets": targets,
        "sysroot_candidates": sorted(entries),
        "layout_verified": True,
        "target_sysroot_verified": False,
        "native_sysroot_verified": False,
        "relocation_required": True,
        "relocation_verified": False,
        "compiler_execution_verified": False,
        "installation_authorized": False,
        "execution_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def parse_openembedded_template_settings(
    template,
    *,
    machine=None,
):
    """Resolve original OpenEmbedded settings without shell evaluation."""
    import re

    def reject():
        raise LocalArchiveError(
            "Invalid OpenEmbedded template settings."
        )

    if (
        type(template) is not dict
        or template.get("method") != "OESDK"
    ):
        reject()

    tid = template.get("id")

    if (
        type(tid) is not str
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", tid)
    ):
        reject()

    settings = template.get("settings")

    required = {
        "OESDK_MACHINE",
        "OESDK_OEM",
        "OESDK_DISTRO",
        "OESDK_REPO_URL",
        "OESDK_REPO_BRANCH",
        "OESDK_REPO_LOCATION",
        "OESDK_SDK_EXTRAS",
    }

    if (
        type(settings) is not dict
        or not required <= set(settings)
        or set(settings) - required - {"OESDK_MACHINES"}
    ):
        reject()

    values = {}

    for key, value in settings.items():
        if (
            type(value) is not str
            or len(value) > 32768
            or not value.startswith('"')
            or not value.endswith('"')
            or len(value) < 2
        ):
            reject()

        inner = value[1:-1]

        if any(
            not c.isascii()
            or ord(c) < 32
            or ord(c) == 127
            or c in ('"', chr(92), chr(96))
            for c in inner
        ):
            reject()

        values[key] = inner

    distro = values["OESDK_DISTRO"]
    branch = values["OESDK_REPO_BRANCH"]
    repository = values["OESDK_REPO_URL"]

    providers = {
        "openatv": (
            "https://github.com/oe-alliance/build-enviroment.git",
            {"5.6", "6.0"},
            "oealliance",
        ),
        "openpli": (
            "https://github.com/OpenPLi/openpli-oe-core.git",
            {"scarthgap"},
            "openpli",
        ),
        "opendreambox": (
            "https://github.com/WXbet/opendreambox.git",
            {"krogoth", "pyro"},
            "opendreambox",
        ),
    }

    if distro not in providers:
        reject()

    expected_repository, branches, family = providers[distro]

    if repository != expected_repository or branch not in branches:
        reject()

    default_machine = values["OESDK_MACHINE"]

    machines = values.get(
        "OESDK_MACHINES", default_machine
    ).split()

    if (
        not machines
        or len(machines) > 1024
        or default_machine not in machines
        or len(set(machines)) != len(machines)
        or any(
            not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", item)
            for item in machines
        )
    ):
        reject()

    selected_machine = (
        default_machine if machine is None else machine
    )

    if (
        type(selected_machine) is not str
        or selected_machine not in machines
    ):
        reject()

    oem = values["OESDK_OEM"]

    if oem and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", oem):
        reject()

    location = values["OESDK_REPO_LOCATION"]

    allowed_locations = {
        "oe-sdk_" + family + "_${OESDK_REPO_BRANCH}",
        "oe-sdk_${OESDK_DISTRO}_${OESDK_REPO_BRANCH}",
    }

    if location not in allowed_locations:
        reject()

    location = location.replace(
        "${OESDK_DISTRO}", distro
    ).replace(
        "${OESDK_REPO_BRANCH}", branch
    )

    extras = values["OESDK_SDK_EXTRAS"].split()

    required_packages = {
        "openssl-dev",
        "openssl-staticdev",
        "libusb1-dev",
        "libusb1-staticdev",
        "libdvbcsa-dev",
        "libdvbcsa-staticdev",
        "pcsc-lite-dev",
        "curl-dev",
        "curl-staticdev",
    }

    if (
        not required_packages <= set(extras)
        or set(extras) - required_packages - {"pcsc-lite-staticdev"}
        or len(extras) != len(set(extras))
    ):
        reject()

    return {
        "template_id": tid,
        "method": "OESDK",
        "machine": selected_machine,
        "default_machine": default_machine,
        "machines": machines,
        "oem": oem,
        "distribution": distro,
        "repository": repository,
        "branch": branch,
        "repository_location": location,
        "sdk_packages": extras,
        "original_settings": dict(settings),
        "planning_only": True,
        "execution_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def prepare_openembedded_build_plan(
    source_root,
    template,
    *,
    machine=None,
    image_recipe=None,
):
    """Prepare an offline SDK build plan without executing commands."""
    configuration = parse_openembedded_template_settings(
        template,
        machine=machine,
    )

    try:
        root = Path(source_root).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise LocalArchiveError(
            "Local OpenEmbedded source directory unavailable."
        ) from exc

    if not root.is_dir():
        raise LocalArchiveError(
            "Local OpenEmbedded source directory required."
        )

    source = root / configuration["repository_location"]

    if source.is_symlink() or not source.is_dir():
        raise LocalArchiveError(
            "Prepared local OpenEmbedded sources required."
        )

    try:
        source.resolve(strict=True).relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise LocalArchiveError(
            "Unsafe OpenEmbedded source directory."
        ) from exc

    import re

    if image_recipe is not None:
        if (
            type(image_recipe) is not str
            or not re.fullmatch(
                r"[a-zA-Z0-9][a-zA-Z0-9+_.-]{0,127}",
                image_recipe,
            )
        ):
            raise LocalArchiveError(
                "Invalid OpenEmbedded image recipe."
            )

    packages = " ".join(configuration["sdk_packages"])

    legacy_syntax = configuration["branch"] in {
        "krogoth", "pyro"
    }

    append_key = (
        "TOOLCHAIN_TARGET_TASK_append"
        if legacy_syntax
        else "TOOLCHAIN_TARGET_TASK:append"
    )

    arguments = ["-c", "populate_sdk"]

    if image_recipe is not None:
        arguments.append(image_recipe)

    return {
        "template_id": configuration["template_id"],
        "method": "OESDK",
        "source_directory": str(source),
        "machine": configuration["machine"],
        "distribution": configuration["distribution"],
        "repository": configuration["repository"],
        "branch": configuration["branch"],
        "sdk_packages": configuration["sdk_packages"],
        "bitbake_task": "populate_sdk",
        "bitbake_arguments": arguments,
        "image_recipe": image_recipe,
        "command": (
            ["bitbake", *arguments]
            if image_recipe is not None
            else None
        ),
        "command_complete": image_recipe is not None,
        "override_syntax": (
            "legacy" if legacy_syntax else "modern"
        ),
        "bitbake_settings": {
            "MACHINE": configuration["machine"],
            "DISTRO": configuration["distribution"],
            append_key: " " + packages,
            "BB_NO_NETWORK": "1",
        },
        "local_sources_required": True,
        "source_revision_verified": False,
        "source_layout_verified": False,
        "image_recipe_required": True,
        "image_recipe_verified": False,
        "build_environment_verified": False,
        "relocation_required": True,
        "relocation_verified": False,
        "planning_only": True,
        "network_authorized": False,
        "execution_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def write_openembedded_build_configuration(
    source_root,
    configuration_directory,
    template,
    *,
    machine=None,
    image_recipe,
):
    """Write a separate BitBake configuration without running a build."""
    import os

    plan = prepare_openembedded_build_plan(
        source_root,
        template,
        machine=machine,
        image_recipe=image_recipe,
    )

    if plan["command_complete"] is not True:
        raise LocalArchiveError(
            "Complete OpenEmbedded build command required."
        )

    directory = Path(configuration_directory)

    if directory.is_symlink() or not directory.is_dir():
        raise LocalArchiveError(
            "Invalid configuration directory."
        )

    directory = directory.resolve(strict=True)

    destination = directory / (
        "speedy-" + plan["template_id"] + ".conf"
    )

    settings = plan["bitbake_settings"]

    content = [
        "# Speedy OSCam Build - OpenEmbedded SDK",
        "# Generated configuration; existing local.conf unchanged.",
    ]

    for key, value in settings.items():
        content.append(
            key + ' = "' + value + '"'
        )

    payload = chr(10).join(content) + chr(10)

    try:
        fd = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
    except OSError as exc:
        raise LocalArchiveError(
            "OpenEmbedded configuration destination unavailable."
        ) from exc

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
    except BaseException:
        destination.unlink(missing_ok=True)
        raise

    return {
        **plan,
        "configuration_file": str(destination),
        "configuration_written": True,
        "command": [
            "bitbake",
            "-R",
            str(destination),
            "-c",
            "populate_sdk",
            image_recipe,
        ],
        "configuration_syntax_verified": False,
        "execution_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def prepare_openembedded_build_environment(
    source_root,
    build_directory,
    bitbake_executable,
    template,
    *,
    machine=None,
    image_recipe,
):
    """Bind a prepared local BitBake environment without execution."""
    import os

    plan = prepare_openembedded_build_plan(
        source_root,
        template,
        machine=machine,
        image_recipe=image_recipe,
    )

    if plan["command_complete"] is not True:
        raise LocalArchiveError(
            "OpenEmbedded image recipe required."
        )

    source = Path(plan["source_directory"]).resolve(strict=True)

    def checked(candidate, *, executable=False, directory=False):
        candidate = Path(candidate)

        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(source)
        except (OSError, RuntimeError, ValueError) as exc:
            raise LocalArchiveError(
                "Missing or unsafe OpenEmbedded build component."
            ) from exc

        if candidate.is_symlink():
            raise LocalArchiveError(
                "Symbolic link not permitted for build component."
            )

        if directory:
            valid = resolved.is_dir()
        else:
            valid = (
                resolved.is_file()
                and resolved.stat().st_size > 0
            )

        if executable:
            valid = valid and os.access(resolved, os.X_OK)

        if not valid:
            raise LocalArchiveError(
                "Invalid OpenEmbedded build component."
            )

        return resolved

    build = checked(
        build_directory,
        directory=True,
    )

    bitbake = checked(
        bitbake_executable,
        executable=True,
    )

    if bitbake.name != "bitbake":
        raise LocalArchiveError(
            "Invalid BitBake executable name."
        )

    conf = checked(
        build / "conf",
        directory=True,
    )

    local_conf = checked(conf / "local.conf")
    layers_conf = checked(conf / "bblayers.conf")

    result = write_openembedded_build_configuration(
        source_root,
        conf,
        template,
        machine=machine,
        image_recipe=image_recipe,
    )

    command = list(result["command"])
    command[0] = str(bitbake)

    return {
        **result,
        "command": command,
        "working_directory": str(build),
        "bitbake_executable": str(bitbake),
        "local_conf": str(local_conf),
        "bblayers_conf": str(layers_conf),
        "environment": {
            "BUILDDIR": str(build),
            "BBPATH": str(build),
            "PATH": str(bitbake.parent) + ":/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        },
        "build_environment_layout_verified": True,
        "build_environment_verified": False,
        "source_revision_verified": False,
        "compiler_execution_verified": False,
        "execution_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def inspect_openembedded_sdk_archive(
    archive_path,
    template,
    *,
    machine=None,
    expected_sha256,
    expected_size,
):
    """Verify and inspect a local SDK archive without activation."""
    from tempfile import TemporaryDirectory
    from .local_extraction import extract_verified_local_archive

    configuration = parse_openembedded_template_settings(
        template,
        machine=machine,
    )

    archive = Path(archive_path)

    if archive.is_symlink() or not archive.is_file():
        raise LocalArchiveError(
            "Local SDK archive required."
        )

    if not archive.name.endswith((".tar.xz", ".tar.bz2")):
        raise LocalArchiveError(
            "Unsupported OpenEmbedded SDK archive format."
        )

    with TemporaryDirectory(
        prefix="speedy-oesdk-inspection-"
    ) as temporary:

        root = Path(temporary)

        result = extract_verified_local_archive(
            archive,
            root,
            toolchain_id="sdk",
            expected_sha256=expected_sha256,
            expected_size=expected_size,
            strip_components=0,
        )

        directory = root / "sdk"

        if (
            type(result) is not dict
            or result.get("archive_verified") is not True
            or result.get("extraction_verified") is not True
            or result.get("directory") != str(directory)
            or result.get("sha256") != expected_sha256
            or result.get("size_bytes") != expected_size
        ):
            raise LocalArchiveError(
                "SDK archive extraction verification failed."
            )

        if not directory.is_dir():
            raise LocalArchiveError(
                "Extracted SDK directory unavailable."
            )

        layout = inspect_openembedded_sdk_layout(
            directory
        )

        if layout["layout_verified"] is not True:
            raise LocalArchiveError(
                "OpenEmbedded SDK layout verification failed."
            )

        return {
            "template_id": configuration["template_id"],
            "machine": configuration["machine"],
            "distribution": configuration["distribution"],
            "branch": configuration["branch"],
            "method": "OESDK",
            "archive_sha256": expected_sha256,
            "archive_size": expected_size,
            "archive_verified": True,
            "sdk_layout": portable_openembedded_layout(
                directory, layout
            ),
            "sdk_layout_paths_relative": True,
            "inspection_only": True,
            "extracted_directory_retained": False,
            "machine_compatibility_verified": False,
            "relocation_required": True,
            "relocation_verified": False,
            "compiler_execution_verified": False,
            "installation_authorized": False,
            "execution_authorized": False,
            "installed": False,
            "build_started": False,
            "checkout_started": False,
        }


def portable_openembedded_layout(directory, layout):
    """Remove temporary extraction paths from SDK inspection results."""
    root = Path(directory).resolve(strict=True)

    if type(layout) is not dict:
        raise LocalArchiveError(
            "Invalid SDK layout result."
        )

    def convert(value):
        if isinstance(value, (str, Path)):
            value = str(value)

            if Path(value).is_absolute():
                try:
                    relative = Path(value).resolve(
                        strict=True
                    ).relative_to(root)
                except (OSError, RuntimeError, ValueError) as exc:
                    raise LocalArchiveError(
                        "SDK layout path outside extraction directory."
                    ) from exc

                return relative.as_posix()

            return value

        if type(value) is dict:
            return {
                key: convert(item)
                for key, item in value.items()
            }

        if type(value) in (list, tuple):
            return [convert(item) for item in value]

        if value is None or type(value) in (bool, int):
            return value

        raise LocalArchiveError(
            "Unsupported SDK layout metadata."
        )

    return convert(layout)


def resolve_ctng_template_configuration(template):
    """Read original CTNG settings without evaluating shell expressions."""
    import re

    if type(template) is not dict:
        raise LocalArchiveError("Invalid CTNG template.")

    if template.get("method") != "CTNG":
        raise LocalArchiveError("Invalid CTNG method.")

    tid = template.get("id")

    if type(tid) is not str or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", tid
    ):
        raise LocalArchiveError("Invalid CTNG template ID.")

    settings = template.get("settings")

    if type(settings) is not dict or not settings:
        raise LocalArchiveError("Missing CTNG settings.")

    if len(settings) > 4096:
        raise LocalArchiveError("Too many CTNG settings.")

    original = {}

    for key, value in settings.items():
        if type(key) is not str or not re.fullmatch(
            r"CT_[A-Za-z0-9_]+", key
        ):
            raise LocalArchiveError("Invalid CTNG setting name.")

        if type(value) is not str or len(value) > 8192:
            raise LocalArchiveError("Invalid CTNG setting value.")

        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise LocalArchiveError("Invalid CTNG control character.")

        if not (
            re.fullmatch(r"[ymn]|-?[0-9]+", value)
            or (
                len(value) >= 2
                and value.startswith('"')
                and value.endswith('"')
            )
        ):
            raise LocalArchiveError("Invalid CTNG setting format.")

        original[key] = value

    def read(key, allowed=None, optional=False):
        if key not in original:
            if optional:
                return None
            raise LocalArchiveError("Missing CTNG setting: " + key)

        value = original[key]

        if value.startswith('"') and value.endswith('"'):
            value = value[1:-1]

        if allowed is not None and value not in allowed:
            raise LocalArchiveError("Unsupported CTNG setting: " + key)

        return value

    architecture = read(
        "CT_ARCH", {"arm", "mips", "powerpc", "sh", "x86"}
    )

    bitness = int(read("CT_ARCH_BITNESS", {"32", "64"}))

    endian = read(
        "CT_ARCH_ENDIAN",
        {"little", "big", "little,big"},
        optional=True,
    )

    libc = read(
        "CT_LIBC", {"glibc", "musl", "uClibc-ng"}
    )

    compiler = read("CT_CC", {"gcc"})
    kernel = read("CT_KERNEL", {"linux"})

    libc_key = {
        "glibc": "CT_GLIBC_VERSION",
        "musl": "CT_MUSL_VERSION",
        "uClibc-ng": "CT_UCLIBC_NG_VERSION",
    }[libc]

    versions = {
        "gcc": read("CT_GCC_VERSION"),
        "binutils": read("CT_BINUTILS_VERSION"),
        "linux": read("CT_LINUX_VERSION"),
        "libc": read(libc_key),
        "crosstool_ng": read("CT_VERSION"),
    }

    for name, version in versions.items():
        if not re.fullmatch(
            r"[0-9][A-Za-z0-9._+-]{0,127}", version
        ):
            raise LocalArchiveError(
                "Invalid CTNG component version: " + name
            )

    vendor = read("CT_TARGET_VENDOR")

    if not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}", vendor
    ):
        raise LocalArchiveError("Invalid CTNG target vendor.")

    return {
        "template_id": tid,
        "method": "CTNG",
        "architecture": architecture,
        "bitness": bitness,
        "endian": endian,
        "vendor": vendor,
        "libc": libc,
        "compiler": compiler,
        "kernel": kernel,
        "versions": versions,
        "original_settings": original,
        "settings_count": len(original),
        "original_settings_preserved": True,
        "shell_evaluated": False,
        "configuration_only": True,
        "configuration_execution_verified": False,
        "local_sources_required": True,
        "build_started": False,
        "checkout_started": False,
        "execution_authorized": False,
        "nitro_required": False,
        "github_release_required": False,
    }


def prepare_ctng_build_configuration(
    template,
    *,
    workspace,
    source_directory,
    ctng_program,
    jobs=1,
):
    """Prepare a local CTNG configuration without running CTNG."""
    import os
    import re

    configuration = resolve_ctng_template_configuration(
        template
    )

    def checked_directory(value):
        candidate = Path(value)

        if candidate.is_symlink():
            raise LocalArchiveError(
                "CTNG directory is a symbolic link."
            )

        try:
            candidate = candidate.resolve(strict=True)
        except OSError as exc:
            raise LocalArchiveError(
                "CTNG directory missing."
            ) from exc

        if not candidate.is_dir():
            raise LocalArchiveError(
                "Invalid CTNG directory."
            )

        if not re.fullmatch(
            r"/[A-Za-z0-9_./+-]+", str(candidate)
        ):
            raise LocalArchiveError(
                "Unsupported CTNG directory path."
            )

        return candidate

    root = checked_directory(workspace)
    sources = checked_directory(source_directory)

    if root == sources:
        raise LocalArchiveError(
            "CTNG workspace and sources must differ."
        )

    if type(jobs) is not int or not 1 <= jobs <= 256:
        raise LocalArchiveError(
            "Invalid CTNG parallel job count."
        )

    program = Path(ctng_program)

    if program.is_symlink():
        raise LocalArchiveError(
            "CTNG program is a symbolic link."
        )

    try:
        program = program.resolve(strict=True)
    except OSError as exc:
        raise LocalArchiveError(
            "CTNG program missing."
        ) from exc

    if (
        program.name != "ct-ng"
        or not program.is_file()
        or program.stat().st_size == 0
        or not os.access(program, os.X_OK)
    ):
        raise LocalArchiveError(
            "Invalid local CTNG program."
        )

    config_file = root / ".config"
    prefix = root / "toolchain"
    work = root / ".build"

    for candidate in (config_file, prefix, work):
        if candidate.exists() or candidate.is_symlink():
            raise LocalArchiveError(
                "CTNG destination already exists."
            )

    settings = dict(configuration["original_settings"])

    overrides = {
        "CT_LOCAL_TARBALLS_DIR": '"' + str(sources) + '"',
        "CT_WORK_DIR": '"' + str(work) + '"',
        "CT_PREFIX_DIR": '"' + str(prefix) + '"',
        "CT_RM_RF_PREFIX_DIR": "n",
        "CT_PARALLEL_JOBS": str(jobs),
        "CT_FORBID_DOWNLOAD": "y",
        "CT_FORCE_DOWNLOAD": "n",
    }

    settings.update(overrides)

    lines = [
        "# Speedy OSCam Build - local CTNG configuration",
        "# Template: " + configuration["template_id"],
    ]

    for key, value in settings.items():
        if value == "n":
            lines.append("# " + key + " is not set")
        else:
            lines.append(key + "=" + value)

    content = chr(10).join(lines) + chr(10)

    if len(content.encode("utf-8")) > 4 * 1024 * 1024:
        raise LocalArchiveError(
            "CTNG configuration too large."
        )

    try:
        with config_file.open("x", encoding="utf-8") as output:
            output.write(content)
    except OSError as exc:
        raise LocalArchiveError(
            "Cannot create CTNG configuration."
        ) from exc

    return {
        "template_id": configuration["template_id"],
        "method": "CTNG",
        "workspace": str(root),
        "source_directory": str(sources),
        "configuration_file": str(config_file),
        "configuration_written": True,
        "prefix_directory": str(prefix),
        "work_directory": str(work),
        "ctng_program": str(program),
        "original_versions": configuration["versions"],
        "overridden_settings": overrides,
        "commands": [
            [str(program), "olddefconfig"],
            [str(program), "build"],
        ],
        "shell": False,
        "automatic_download_requested": False,
        "offline_configuration_requested": True,
        "network_isolation_verified": False,
        "source_archives_verified": False,
        "ctng_version_verified": False,
        "configuration_execution_verified": False,
        "compiler_execution_verified": False,
        "build_started": False,
        "checkout_started": False,
        "execution_authorized": False,
        "installation_authorized": False,
        "nitro_required": False,
        "github_release_required": False,
    }


def resolve_freetz_template_configuration(template):
    """Preserve the five original Freetz-NG configurations."""

    profiles = {
        "fos_m72x_mips": ("7590", "07_2X"),
        "fos_u69x_mips": ("7590", "06_9X"),
        "fos_u71x_arm": ("7530", "07_1X"),
        "fos_u71x_mips": ("7590", "07_1X"),
        "fos_u71x_puma": ("6430", "07_1X"),
    }

    if type(template) is not dict:
        raise LocalArchiveError("Invalid Freetz template.")

    if template.get("method") != "FREETZ":
        raise LocalArchiveError("Invalid Freetz method.")

    tid = template.get("id")

    if type(tid) is not str or tid not in profiles:
        raise LocalArchiveError("Unknown Freetz template.")

    model, firmware = profiles[tid]

    expected = {
        "FREETZ_USER_LEVEL_EXPERT": "y",
        "FREETZ_SHOW_ADVANCED": "y",
        "FREETZ_SHOW_EXPERT": "y",
        "FREETZ_TYPE_" + model: "y",
        "FREETZ_TYPE_FIRMWARE_" + firmware: "y",
        "FREETZ_TYPE_FIRMWARE_FINAL": "y",
        "FREETZ_BUILD_TOOLCHAIN": "y",
        "FREETZ_TOOLCHAIN_CCACHE": "n",
    }

    settings = template.get("settings")

    if type(settings) is not dict or settings != expected:
        raise LocalArchiveError(
            "Freetz original settings do not match."
        )

    return {
        "template_id": tid,
        "method": "FREETZ",
        "device_model": model,
        "firmware_branch": firmware,
        "original_settings": dict(settings),
        "original_settings_preserved": True,
        "settings_count": len(settings),
        "toolchain_builder_enabled": True,
        "ccache_enabled": False,
        "architecture_verified": False,
        "compiler_version_verified": False,
        "libc_version_verified": False,
        "configuration_only": True,
        "local_sources_required": True,
        "build_started": False,
        "checkout_started": False,
        "execution_authorized": False,
        "nitro_required": False,
        "github_release_required": False,
    }


def prepare_freetz_build_configuration(
    template,
    *,
    source_directory,
    make_program,
    jobs=1,
):
    """Prepare an existing local Freetz tree without running make."""
    import os

    configuration = resolve_freetz_template_configuration(
        template
    )

    if type(jobs) is not int or not 1 <= jobs <= 256:
        raise LocalArchiveError("Invalid Freetz job count.")

    source = Path(source_directory)
    program = Path(make_program)

    if source.is_symlink() or program.is_symlink():
        raise LocalArchiveError("Symbolic link not allowed.")

    try:
        source = source.resolve(strict=True)
        program = program.resolve(strict=True)
    except OSError as exc:
        raise LocalArchiveError(
            "Missing local Freetz source or make program."
        ) from exc

    if not source.is_dir():
        raise LocalArchiveError("Invalid Freetz source directory.")

    makefile = source / "Makefile"

    if (
        makefile.is_symlink()
        or not makefile.is_file()
        or makefile.stat().st_size == 0
    ):
        raise LocalArchiveError("Missing Freetz Makefile.")

    if (
        program.name != "make"
        or not program.is_file()
        or program.stat().st_size == 0
        or not os.access(program, os.X_OK)
    ):
        raise LocalArchiveError("Invalid local make program.")

    config = source / ".config"

    if config.exists() or config.is_symlink():
        raise LocalArchiveError(
            "Freetz configuration already exists."
        )

    settings = dict(configuration["original_settings"])
    settings["FREETZ_JLEVEL"] = str(jobs)

    lines = [
        "# Speedy OSCam Build - Freetz-NG",
        "# Template: " + configuration["template_id"],
    ]

    for key, value in settings.items():
        if value == "n":
            lines.append("# " + key + " is not set")
        else:
            lines.append(key + "=" + value)

    content = chr(10).join(lines) + chr(10)

    try:
        fd = os.open(
            config,
            os.O_WRONLY | os.O_CREAT |
            os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
    except OSError as exc:
        raise LocalArchiveError(
            "Cannot create Freetz configuration."
        ) from exc

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
    except Exception:
        config.unlink(missing_ok=True)
        raise

    return {
        **configuration,
        "source_directory": str(source),
        "configuration_file": str(config),
        "configuration_written": True,
        "make_program": str(program),
        "jobs": jobs,
        "configuration_command": [
            str(program), "olddefconfig"
        ],
        "working_directory": str(source),
        "build_commands": [
            [str(program), "olddefconfig"],
            [str(program), "toolchain-dirclean"],
            [str(program), "toolchain"],
        ],
        "build_commands_verified": False,
        "original_command_sequence_preserved": True,
        "cleanup_command": [
            str(program), "toolchain-dirclean"
        ],
        "cleanup_confirmation_required": True,
        "cleanup_authorized": False,
        "cleanup_started": False,
        "required_umask": "0022",
        "shell": False,
        "separate_dynamic_linker": (
            "/usr/lib/freetz/ld-uClibc.so.0"
        ),
        "separate_dynamic_linker_condition": (
            "FREETZ_AVM_PROP_UCLIBC_SEPARATE=y"
        ),
        "separate_dynamic_linker_active": None,
        "linker_flags_verified": False,
        "source_revision_verified": False,
        "source_archives_verified": False,
        "network_isolation_verified": False,
        "configuration_execution_verified": False,
        "installation_authorized": False,
    }


def resolve_freetz_linker_flags(configuration_file):
    """Read resolved Freetz configuration without executing it."""
    import os
    import stat

    path = Path(configuration_file)

    try:
        fd = os.open(
            path,
            os.O_RDONLY |
            os.O_NOFOLLOW |
            os.O_NONBLOCK,
        )
    except OSError as exc:
        raise LocalArchiveError(
            "Cannot read Freetz configuration."
        ) from exc

    try:
        info = os.fstat(fd)

        if not stat.S_ISREG(info.st_mode):
            raise LocalArchiveError(
                "Invalid Freetz configuration file."
            )

        if info.st_size > 4 * 1024 * 1024:
            raise LocalArchiveError(
                "Freetz configuration too large."
            )

        source = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise

    with source:
        data = source.read(4 * 1024 * 1024 + 1)

    if len(data) > 4 * 1024 * 1024:
        raise LocalArchiveError(
            "Freetz configuration too large."
        )

    try:
        content = data.decode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise LocalArchiveError(
            "Invalid Freetz configuration encoding."
        ) from exc

    if chr(0) in content:
        raise LocalArchiveError(
            "Invalid Freetz configuration content."
        )

    key = "FREETZ_AVM_PROP_UCLIBC_SEPARATE"
    values = []

    for line in content.splitlines():
        line = line.strip()

        if line.startswith(key + "="):
            value = line.split("=", 1)[1]

            if value not in ("y", "n"):
                raise LocalArchiveError(
                    "Invalid separate libc setting."
                )

            values.append(value == "y")

        elif line == "# " + key + " is not set":
            values.append(False)

    if len(values) > 1:
        raise LocalArchiveError(
            "Duplicate separate libc setting."
        )

    active = values[0] if values else None

    linker = (
        "/usr/lib/freetz/ld-uClibc.so.0"
        if active is True else None
    )

    flags = (
        ["-Wl,-dynamic-linker," + linker]
        if linker is not None else []
    )

    return {
        "method": "FREETZ",
        "separate_dynamic_linker_active": active,
        "dynamic_linker": linker,
        "ldflags": flags,
        "setting_present": bool(values),
        "configuration_executed": False,
        "configuration_resolution_verified": False,
        "linker_binary_verified": False,
        "compiler_execution_verified": False,
        "execution_authorized": False,
        "installation_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def inspect_local_builder_result(
    archive_path,
    template,
    *,
    expected_sha256,
    expected_size,
    strip_components=0,
    api_level=None,
    machine=None,
):
    """Inspect a local builder archive without activating it."""
    import os
    import stat

    from tempfile import TemporaryDirectory
    from app.services.toolchain_manager.local_extraction import (
        extract_verified_local_archive,
    )

    if type(template) is not dict:
        raise LocalArchiveError("Invalid builder template.")

    method = template.get("method")

    if method not in ("CTNG", "FREETZ", "ANDK", "OESDK"):
        raise LocalArchiveError("Unsupported builder method.")

    if api_level is not None and method != "ANDK":
        raise LocalArchiveError("Unexpected Android API level.")

    if machine is not None and method != "OESDK":
        raise LocalArchiveError("Unexpected SDK machine.")

    if method == "OESDK":
        if strip_components != 0:
            raise LocalArchiveError(
                "Unexpected OpenEmbedded archive layout."
            )

        return inspect_openembedded_sdk_archive(
            archive_path,
            template,
            machine=machine,
            expected_sha256=expected_sha256,
            expected_size=expected_size,
        )

    if method == "CTNG":
        configuration = resolve_ctng_template_configuration(
            template
        )
    elif method == "FREETZ":
        configuration = resolve_freetz_template_configuration(
            template
        )
    else:
        configuration = parse_android_template_settings(
            template
        )

    archive = Path(archive_path)

    if archive.is_symlink() or not archive.is_file():
        raise LocalArchiveError("Invalid local builder archive.")

    with TemporaryDirectory(
        prefix="speedy-builder-result-"
    ) as temporary:

        root = Path(temporary)

        extracted = extract_verified_local_archive(
            archive,
            root,
            toolchain_id="result",
            expected_sha256=expected_sha256,
            expected_size=expected_size,
            strip_components=strip_components,
        )

        directory = root / "result"

        if (
            type(extracted) is not dict
            or extracted.get("archive_verified") is not True
            or extracted.get("extraction_verified") is not True
            or extracted.get("directory") != str(directory)
            or extracted.get("sha256") != expected_sha256
            or extracted.get("size_bytes") != expected_size
        ):
            raise LocalArchiveError(
                "Builder extraction evidence mismatch."
            )

        if method == "ANDK":
            target = resolve_android_template_target(
                directory,
                template,
                api_level=api_level,
            )

            layout = {
                "api_level": target["api_level"],
                "target_layout_verified": (
                    target["target_layout_verified"]
                ),
                "template_target_verified": (
                    target["template_target_verified"]
                ),
            }

        else:
            bindir = directory / "bin"

            if bindir.is_symlink() or not bindir.is_dir():
                raise LocalArchiveError(
                    "Missing builder compiler directory."
                )

            compilers = []

            for index, candidate in enumerate(
                bindir.iterdir()
            ):
                if index >= 4096:
                    raise LocalArchiveError(
                        "Too many builder tool entries."
                    )

                if not candidate.name.endswith("-gcc"):
                    continue

                try:
                    resolved = candidate.resolve(strict=True)
                    resolved.relative_to(directory.resolve())
                    info = resolved.stat()
                except (OSError, RuntimeError, ValueError) as exc:
                    raise LocalArchiveError(
                        "Invalid builder compiler path."
                    ) from exc

                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_size == 0
                    or not os.access(resolved, os.X_OK)
                ):
                    raise LocalArchiveError(
                        "Invalid builder compiler file."
                    )

                compilers.append(
                    candidate.relative_to(directory).as_posix()
                )

            if not compilers:
                raise LocalArchiveError(
                    "No cross compiler candidate found."
                )

            layout = {
                "compiler_candidates": sorted(compilers),
                "compiler_files_present": True,
                "target_layout_verified": False,
                "template_target_verified": False,
            }

        return {
            "template_id": template["id"],
            "method": method,
            "archive_sha256": expected_sha256,
            "archive_size": expected_size,
            "archive_verified": True,
            "extraction_verified": True,
            "layout": layout,
            "inspection_only": True,
            "extracted_directory_retained": False,
            "compiler_execution_verified": False,
            "compiler_compatibility_verified": False,
            "installation_authorized": False,
            "execution_authorized": False,
            "installed": False,
            "build_started": False,
            "checkout_started": False,
        }


def activate_local_builder_result(
    archive_path,
    toolchain_root,
    template,
    *,
    version,
    expected_sha256,
    expected_size,
    strip_components=0,
    api_level=None,
    machine=None,
    confirmed=False,
):
    """Route supported local results through the existing installer."""

    if confirmed is not True:
        raise LocalArchiveError(
            "Explicit builder activation confirmation required."
        )

    if type(template) is not dict:
        raise LocalArchiveError("Invalid builder template.")

    method = template.get("method")

    if method not in ("CTNG", "FREETZ", "ANDK", "OESDK"):
        raise LocalArchiveError("Unsupported builder method.")

    if method == "OESDK":
        raise LocalArchiveError(
            "OpenEmbedded SDK relocation not verified."
        )

    if method in ("CTNG", "FREETZ"):
        raise LocalArchiveError(
            "Cross compiler compatibility not verified."
        )

    if machine is not None:
        raise LocalArchiveError(
            "Unexpected Android machine selection."
        )

    configuration = parse_android_template_settings(
        template
    )

    selected_api = configuration["api_level"]

    if api_level is not None and (
        type(api_level) is not int
        or api_level != selected_api
    ):
        raise LocalArchiveError(
            "Android API level does not match template."
        )

    return install_prepared_sdk_archive(
        archive_path,
        toolchain_root,
        method="ANDK",
        toolchain_id=template["id"],
        version=version,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
        strip_components=strip_components,
        confirmed=True,
        template=template,
        api_level=selected_api,
    )

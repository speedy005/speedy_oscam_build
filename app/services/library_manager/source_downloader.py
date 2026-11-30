"""Independent verified library source downloads."""

import re

from pathlib import Path
from urllib.parse import urlsplit

from app.services.download_engine.providers import (
    ProviderPolicy,
)

from app.services.download_engine.service import (
    download_verified_archive,
)

from app.services.toolchain_manager.local_archive import (
    verify_local_archive,
)


MAX_LIBRARY_SOURCE_BYTES = 512 * 1024**2

LIBRARY_ARCHIVE_SUFFIXES = (
    ".tar.gz",
    ".tar.xz",
    ".tar.bz2",
    ".zip",
)

LIBRARY_REPOSITORIES = {
    "openssl": "openssl/openssl",
    "curl": "curl/curl",
    "zlib": "madler/zlib",
    "libusb": "libusb/libusb",
    "libdvbcsa": "oe-mirrors/libdvbcsa",
}

LIBRARY_SOURCE_POLICIES = {
    "github": ProviderPolicy(
        provider="library-github",
        initial_hosts=("github.com",),
        redirect_hosts=("codeload.github.com",),
    ),
    "pcsc": ProviderPolicy(
        provider="library-pcsc",
        initial_hosts=("pcsclite.apdu.fr",),
        redirect_hosts=(),
    ),
    "ccid": ProviderPolicy(
        provider="library-ccid",
        initial_hosts=("ccid.apdu.fr",),
        redirect_hosts=(),
    ),
    "timesys": ProviderPolicy(
        provider="library-timesys",
        initial_hosts=("repository.timesys.com",),
        redirect_hosts=(),
    ),
}


def select_library_source(family, url):
    """Accept only explicitly supported upstream archive paths."""

    if not isinstance(family, str):
        raise ValueError("Invalid library family.")

    if not isinstance(url, str) or len(url) > 2048:
        raise ValueError("Invalid source URL.")

    if any(ord(char) <= 32 or ord(char) >= 127 for char in url):
        raise ValueError("Invalid URL characters.")

    parsed = urlsplit(url)

    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 443)
        or parsed.query
        or parsed.fragment
        or "%" in parsed.path
        or ".." in parsed.path
        or chr(92) in parsed.path
    ):
        raise ValueError("Unsafe library source URL.")

    host = parsed.hostname
    path = parsed.path

    if host == "github.com":
        repository = LIBRARY_REPOSITORIES.get(family)

        if repository is None:
            raise ValueError("Unsupported repository.")

        patterns = {
            "openssl": (
                r"(?:openssl-[0-9]+[.][0-9]+[.][0-9]+"
                r"|OpenSSL_[0-9]+_[0-9]+_[0-9]+[a-z]{0,2})"
            ),
            "curl": r"curl-[0-9]+_[0-9]+_[0-9]+",
            "zlib": r"v[0-9]+[.][0-9]+[.][0-9]+",
            "libusb": r"v1[.][0-9]+[.][0-9]+",
        }

        if family == "libdvbcsa":
            pattern = (
                "/" + repository
                + r"/archive/[a-f0-9]{40}[.]zip"
            )
        else:
            pattern = (
                "/" + repository
                + "/archive/refs/tags/"
                + patterns[family]
                + r"[.]tar[.]gz"
            )

        if not re.fullmatch(pattern, path):
            raise ValueError("Invalid upstream archive path.")

        policy = LIBRARY_SOURCE_POLICIES["github"]

    elif family in {"pcsc", "ccid"}:
        expected_host = {
            "pcsc": "pcsclite.apdu.fr",
            "ccid": "ccid.apdu.fr",
        }[family]

        prefix = {
            "pcsc": "pcsc-lite",
            "ccid": "ccid",
        }[family]

        if (
            host != expected_host
            or not re.fullmatch(
                "/files/" + prefix
                + r"-[0-9]+[.][0-9]+[.][0-9]+"
                + r"[.]tar[.](?:gz|xz|bz2)",
                path,
            )
        ):
            raise ValueError("Invalid upstream archive path.")

        policy = LIBRARY_SOURCE_POLICIES[family]

    elif family == "libusb":
        if (
            host != "repository.timesys.com"
            or path != (
                "/buildsources/l/libusb/libusb-0.1.12/"
                "libusb-0.1.12.tar.gz"
            )
        ):
            raise ValueError("Invalid historical library source.")

        policy = LIBRARY_SOURCE_POLICIES["timesys"]

    else:
        raise ValueError("Unsupported library source.")

    policy.authorize(url)

    filename = path.rsplit("/", 1)[-1]

    return policy, filename


def download_library_source(
    family,
    url,
    directory,
    *,
    expected_sha256,
    expected_size,
    confirmed=False,
    resolver,
    transport,
    control=None,
    on_progress=None,
):
    """Download source bytes only; never build or install."""

    if confirmed is not True:
        raise ValueError("Explicit confirmation required.")

    if (
        not isinstance(expected_sha256, str)
        or not re.fullmatch(
            r"[a-fA-F0-9]{64}", expected_sha256
        )
    ):
        raise ValueError("Expected SHA256 required.")

    if (
        type(expected_size) is not int
        or not 0 < expected_size <= MAX_LIBRARY_SOURCE_BYTES
    ):
        raise ValueError("Invalid library archive size.")

    policy, filename = select_library_source(family, url)

    result = download_verified_archive(
        url,
        directory,
        filename,
        expected_size=expected_size,
        expected_sha256=expected_sha256,
        resolver=resolver,
        transport=transport,
        provider_policy=policy,
        control=control,
        on_progress=on_progress,
    )

    evidence = verify_local_archive(
        Path(directory) / filename,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
        max_bytes=MAX_LIBRARY_SOURCE_BYTES,
        allowed_suffixes=LIBRARY_ARCHIVE_SUFFIXES,
    )

    return {
        "library_id": family,
        "filename": filename,
        "size_bytes": evidence.size_bytes,
        "sha256": evidence.sha256,
        "original_url": result.original_url,
        "final_url": result.final_url,
        "checksum_matches": True,
        "checksum_origin_verified": False,
        "archive_contents_verified": False,
        "compatibility_verified": False,
        "installation_authorized": False,
        "execution_authorized": False,
    }


def get_original_library_build_recipe(variant):
    """Return inert original recipe definitions, never shell code execution."""
    import json
    import re
    from pathlib import Path

    if (
        type(variant) is not str
        or not re.fullmatch(
            r"(?:SSL_|LIB_)[A-Za-z0-9_]{1,64}",
            variant,
        )
    ):
        raise ValueError("Invalid library recipe variant.")

    path = (
        Path(__file__).resolve().parents[2]
        / "resources"
        / "library_update_sources.json"
    )

    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("Library recipe catalog too large.")

    catalog = json.loads(
        path.read_text(encoding="utf-8")
    )

    section = catalog["original_build_recipes"]

    if (
        section.get("reference_only") is not True
        or section.get("execution_authorized") is not False
        or section.get("shell_evaluation_authorized") is not False
    ):
        raise ValueError("Invalid library recipe policy.")

    tasks = section["recipes"].get(variant)

    if type(tasks) is not list or not tasks:
        raise ValueError("Unknown library recipe variant.")

    if len(tasks) > 256:
        raise ValueError("Too many library recipe definitions.")

    for index, task in enumerate(tasks):
        if (
            type(task) is not dict
            or task.get("operation") != (
                "=" if index == 0 else "+="
            )
            or type(task.get("source_line")) is not int
            or task["source_line"] < 1
            or type(task.get("original_expression")) is not str
            or type(task.get("original_definition")) is not str
        ):
            raise ValueError("Invalid library recipe definition.")

        if any(
            len(task[key]) > 32768
            or chr(0) in task[key]
            for key in (
                "original_expression",
                "original_definition",
            )
        ):
            raise ValueError("Invalid library recipe contents.")

    return {
        "variant": variant,
        "source_sha256": section["source_sha256"],
        "original_tasks": tasks,
        "task_count": len(tasks),
        "original_parameters_preserved": True,
        "reference_only": True,
        "shell_evaluated": False,
        "execution_authorized": False,
        "installation_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def prepare_library_build_commands(
    variant,
    *,
    host,
    jobs=1,
    android=False,
    api_level=None,
    libc=None,
):
    """Prepare native argument lists without executing build commands."""
    import re

    recipe = get_original_library_build_recipe(variant)

    if variant not in (
        "LIB_ZLIB", "LIB_CURL",
        "LIB_USB", "LIB_USBB", "LIB_USB0",
        "LIB_PCSC", "LIB_PCSCB",
        "LIB_CCID", "LIB_CCIDB",
        "SSL_098", "SSL_100",
        "SSL_102", "SSL_102B",
        "SSL_110", "SSL_111",
        "SSL_300", "SSL_310", "SSL_320",
        "SSL_330", "SSL_340", "SSL_350", "SSL_360",
        "LIB_DVBCSA", "LIB_DVBC32", "LIB_DVBC64",
    ):
        raise ValueError(
            "Native library recipe not implemented."
        )

    if (
        type(host) is not str
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}",
            host,
        )
    ):
        raise ValueError("Invalid library target host.")

    if type(jobs) is not int or not 1 <= jobs <= 256:
        raise ValueError("Invalid library build job count.")

    if type(android) is not bool:
        raise ValueError("Invalid Android selection.")

    if libc not in (
        None, "glibc", "musl", "uClibc-ng", "bionic"
    ):
        raise ValueError("Invalid target libc.")

    if api_level is not None and (
        not android
        or type(api_level) is not int
        or not 16 <= api_level <= 100
    ):
        raise ValueError("Invalid Android API level.")

    install_target = "install"
    install_arguments = []
    expected_sonames = []
    optimization_required = False

    configure = [
        "./configure",
        "--prefix=/usr",
    ]

    dependencies = []
    additional_actions = []

    if variant == "LIB_ZLIB":
        family = "zlib"
        default_cflags = "-fPIC"

        if android:
            additional_actions.extend([
                "prepare_android_crt_links",
                "integrate_android_zlib_links",
                "review_android_existing_zlib",
            ])

    elif variant == "LIB_CURL":
        family = "curl"
        default_cflags = ""

        dependencies.append("openssl")

        configure.extend([
            "--host=" + host,
            "--with-openssl",
            "--without-libpsl",
        ])

        if android:
            configure.append("--disable-shared")

            additional_actions.extend([
                "prepare_android_curl_config_header",
                "integrate_android_curl_links",
            ])

    elif variant in ("LIB_USB", "LIB_USBB", "LIB_USB0"):
        family = "libusb"
        default_cflags = "-fPIC" if variant != "LIB_USB0" else ""

        configure.extend([
            "--host=" + host,
            "--disable-udev",
        ])

        if variant == "LIB_USB0":
            additional_actions.append(
                "apply_verified_local_libusb0_gcc_patch"
            )

            if android:
                additional_actions.append(
                    "review_legacy_libusb_android_compatibility"
                )
        else:
            configure.append("--enable-gcc-hardening")

            if android:
                configure.extend([
                    "--enable-static",
                    "--disable-shared",
                ])

                additional_actions.extend([
                    "prepare_android_libusb_config_header",
                    "integrate_android_libusb_links",
                ])

            if variant == "LIB_USBB":
                additional_actions.append(
                    "review_original_legacy_libusb_recipe"
                )

    elif variant in ("LIB_PCSC", "LIB_PCSCB"):
        family = "pcsc"
        default_cflags = ""

        dependencies.append("libusb")

        configure.extend([
            "--host=" + host,
            "--enable-static",
            "--disable-libudev",
            "--disable-polkit",
            "--disable-libsystemd",
            "--with-systemdsystemunitdir=/usr/lib/systemd/system",
        ])

        additional_actions.extend([
            "resolve_target_libusb_pkgconfig",
            "prepare_original_pcsc_source_adjustments",
            "validate_pcsc_headers",
            "prepare_local_pcsc_tools",
            "integrate_pcsc_pkgconfig",
        ])

        if android:
            configure.extend([
                "--disable-shared",
                "LIBS=-llog",
            ])

            additional_actions.extend([
                "resolve_android_libusb_paths",
                "integrate_android_pcsc_links",
                "package_android_pcscd",
            ])

    elif variant in ("LIB_CCID", "LIB_CCIDB"):
        family = "ccid"
        default_cflags = ""

        dependencies.extend(["libusb", "pcsc"])

        configure.extend([
            "--host=" + host,
            "--enable-static",
            "--enable-twinserial",
        ])

        additional_actions.extend([
            "resolve_target_libusb_pkgconfig",
            "resolve_target_pcsc_pkgconfig",
            "resolve_pcsc_driver_directories",
            "generate_ccid_pkgconfig",
            "package_ccid_drivers",
        ])

        if android:
            additional_actions.extend([
                "resolve_android_libusb_paths",
                "prepare_android_ccid_linker_flags",
                "package_android_ccid_drivers",
            ])

    elif variant.startswith("SSL_"):
        family = "openssl"
        default_cflags = ""

        modern = variant.startswith("SSL_3")
        intermediate = variant in ("SSL_110", "SSL_111")

        configure = [
            "./Configure",
            "--prefix=/usr",
            "linux-generic32",
            "shared",
        ]

        if modern:
            configure.extend(["no-tests", "no-threads"])
            install_target = "install_sw"
            soname = "3"

        elif intermediate:
            configure.append("no-threads")
            install_target = "install_sw"
            soname = "1.1"

        elif variant == "SSL_102":
            soname = "1.0.2"

            install_arguments.extend([
                "SHLIB_VERSION_NUMBER=1.0.2",
                "SHLIB_MINOR=0.2",
            ])

        elif variant == "SSL_098":
            soname = "0.9.8"

        else:
            soname = "1.0.0"

        expected_sonames = [
            "libcrypto.so." + soname,
            "libssl.so." + soname,
        ]

        if (modern or intermediate) and libc in (
            "musl", "uClibc-ng"
        ):
            configure.append("-DOPENSSL_NO_ASYNC")

        if variant in ("SSL_098", "SSL_100") and libc == "musl":
            additional_actions.append(
                "apply_verified_local_openssl_musl_patch"
            )

        if libc is None and not android:
            additional_actions.append(
                "resolve_target_libc"
            )

        if android:
            if modern or variant == "SSL_111":
                if api_level is None:
                    raise ValueError(
                        "Android OpenSSL API level required."
                    )

                if host != "arm-linux-androideabi":
                    raise ValueError(
                        "Unsupported Android OpenSSL host."
                    )

                configure = [
                    "./Configure",
                    "--prefix=/usr",
                    "android-arm",
                ]

                if modern:
                    configure.append("--api=3.0")

                configure.append(
                    "-D__ANDROID_API__=" + str(api_level)
                )

                additional_actions.extend([
                    "prepare_android_openssl_environment",
                    "integrate_android_openssl_links",
                ])

            else:
                raise ValueError(
                    "Legacy Android OpenSSL recipe not verified."
                )

        additional_actions.append(
            "verify_openssl_sonames"
        )

    elif variant in (
        "LIB_DVBCSA", "LIB_DVBC32", "LIB_DVBC64"
    ):
        family = "libdvbcsa"
        default_cflags = ""

        configure.append("--host=" + host)

        optimization_required = True

        additional_actions.extend([
            "resolve_dvbcsa_optimization",
            "resolve_dvbcsa_batchsize",
            "resolve_dvbcsa_bitslice",
            "update_dvbcsa_pkgconfig",
        ])

        if variant == "LIB_DVBC32":
            additional_actions.append(
                "select_original_dvbcsa_32bit_variant"
            )

        elif variant == "LIB_DVBC64":
            additional_actions.append(
                "select_original_dvbcsa_64bit_variant"
            )

        if "csky" in host:
            additional_actions.append(
                "apply_verified_local_dvbcsa_csky_patch"
            )

        if android:
            additional_actions.append(
                "integrate_android_dvbcsa_links"
            )

    commands = [
        {
            "phase": "configure",
            "argv": configure,
        },
        {
            "phase": "compile",
            "argv": ["make", "-j" + str(jobs)],
        },
        {
            "phase": "stage_install",
            "argv": [
                "make", install_target, *install_arguments
            ],
            "staging_directory_required": True,
            "destdir_required": True,
        },
    ]

    if family in ("pcsc", "ccid", "libdvbcsa"):
        commands.insert(0, {
            "phase": "bootstrap",
            "argv": ["./bootstrap"],
        })

    default_ldflags = ""

    if family == "libusb":
        default_ldflags = "-lrt"

    if family == "ccid" and android:
        default_ldflags = (
            "-Wl,--exclude-libs="
            "libclang_rt.builtins-arm-android.a"
        )

    return {
        "variant": variant,
        "library_id": family,
        "host": host,
        "android": android,
        "jobs": jobs,
        "commands": commands,
        "default_cflags": default_cflags,
        "default_ldflags": default_ldflags,
        "expected_sonames": expected_sonames,
        "optimization_required": optimization_required,
        "api_level": api_level,
        "libc": libc,
        "additional_actions_implemented": False,
        "dependency_flags_verified": False,
        "recipe_translation_complete": False,
        "dependencies": dependencies,
        "additional_actions": additional_actions,
        "original_recipe": recipe,
        "compiler_environment_required": True,
        "staging_directory_required": True,
        "android_actions_implemented": False,
        "packaging_required": True,
        "command_execution_verified": False,
        "execution_authorized": False,
        "installation_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def prepare_library_build_environment(
    variant,
    *,
    toolchain_directory,
    sysroot_directory,
    source_directory,
    staging_directory,
    compiler_tools,
    host,
    jobs=1,
    android=False,
    api_level=None,
    libc=None,
    dependency_pkgconfig=None,
    static_dependencies=False,
):
    """Bind library command plans to local paths without execution."""
    import os
    import re
    from pathlib import Path

    plan = prepare_library_build_commands(
        variant,
        host=host,
        jobs=jobs,
        android=android,
        api_level=api_level,
        libc=libc,
    )

    def checked_directory(value):
        candidate = Path(value)

        if candidate.is_symlink():
            raise ValueError("Directory symlink not permitted.")

        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise ValueError("Directory unavailable.") from exc

        if not resolved.is_dir():
            raise ValueError("Expected directory.")

        if not re.fullmatch(
            r"/[A-Za-z0-9_./+-]+", str(resolved)
        ):
            raise ValueError("Unsupported build path.")

        return resolved

    toolchain = checked_directory(toolchain_directory)
    sysroot = checked_directory(sysroot_directory)
    source = checked_directory(source_directory)
    staging = checked_directory(staging_directory)

    if not sysroot.is_relative_to(toolchain):
        raise ValueError("Sysroot outside toolchain.")

    if not (sysroot / "usr" / "include").is_dir():
        raise ValueError("Sysroot headers unavailable.")

    for first, second in (
        (toolchain, source),
        (toolchain, staging),
        (source, staging),
    ):
        if (
            first.is_relative_to(second)
            or second.is_relative_to(first)
        ):
            raise ValueError("Overlapping build directories.")

    if any(staging.iterdir()):
        raise ValueError("Staging directory must be empty.")

    required_tools = {
        "CC", "CXX", "AR", "RANLIB", "STRIP"
    }

    if (
        type(compiler_tools) is not dict
        or set(compiler_tools) != required_tools
    ):
        raise ValueError("Incomplete compiler environment.")

    environment = {}
    tool_directories = set()

    for key, value in compiler_tools.items():
        candidate = Path(value)

        if not candidate.is_absolute():
            raise ValueError("Absolute compiler path required.")

        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise ValueError("Compiler tool unavailable.") from exc

        if (
            not candidate.is_relative_to(toolchain)
            or not resolved.is_relative_to(toolchain)
            or not resolved.is_file()
            or resolved.stat().st_size == 0
            or not os.access(resolved, os.X_OK)
            or not re.fullmatch(
                r"/[A-Za-z0-9_./+-]+", str(candidate)
            )
        ):
            raise ValueError("Invalid compiler tool.")

        environment[key] = str(candidate)
        tool_directories.add(str(candidate.parent))

    pkgconfig_directories = []

    for relative in (
        "usr/lib/pkgconfig",
        "usr/lib64/pkgconfig",
        "usr/share/pkgconfig",
        "lib/pkgconfig",
        "lib64/pkgconfig",
    ):
        candidate = sysroot / relative

        if candidate.is_dir():
            resolved = candidate.resolve(strict=True)

            if not resolved.is_relative_to(sysroot):
                raise ValueError("Pkg-config path outside sysroot.")

            pkgconfig_directories.append(str(resolved))

    sysroot_flag = "--sysroot=" + str(sysroot)

    environment.update({
        "PATH": ":".join(
            sorted(tool_directories) + ["/usr/bin", "/bin"]
        ),
        "LANG": "C",
        "LC_ALL": "C",
        "CFLAGS": " ".join(filter(None, [
            sysroot_flag,
            plan["default_cflags"],
        ])),
        "CXXFLAGS": sysroot_flag,
        "CPPFLAGS": sysroot_flag,
        "LDFLAGS": " ".join(filter(None, [
            sysroot_flag,
            plan["default_ldflags"],
        ])),
        "PKG_CONFIG_SYSROOT_DIR": str(sysroot),
        "PKG_CONFIG_LIBDIR": ":".join(
            pkgconfig_directories
        ),
        "PKG_CONFIG_PATH": "",
    })

    if android:
        environment["ANDROID_NDK"] = str(toolchain)

    if dependency_pkgconfig is None:
        dependency_pkgconfig = {}

    if (
        type(dependency_pkgconfig) is not dict
        or len(dependency_pkgconfig) > 32
        or type(static_dependencies) is not bool
    ):
        raise ValueError("Invalid dependency configuration.")

    dependency_results = []
    supplied_families = set()
    dependency_cflags = []
    dependency_ldflags = []
    dependency_libs = []

    for name, content in dependency_pkgconfig.items():
        if (
            type(name) is not str
            or type(content) is not str
            or len(content) > 65536
        ):
            raise ValueError("Invalid dependency metadata.")

        result = resolve_library_dependency_flags(
            sysroot,
            name,
            content,
        )

        family = result["library_id"]

        if family not in plan["dependencies"]:
            raise ValueError("Unexpected library dependency.")

        if family in supplied_families:
            raise ValueError("Duplicate library dependency.")

        supplied_families.add(family)
        dependency_results.append(result)

        for flag in result["cflags"]:
            if flag not in dependency_cflags:
                dependency_cflags.append(flag)

        flags = list(result["ldflags"])

        if static_dependencies:
            flags.extend(result["private_ldflags"])

        for flag in flags:
            if flag.startswith("-L"):
                if flag not in dependency_ldflags:
                    dependency_ldflags.append(flag)
            else:
                dependency_libs.append(flag)

    missing_dependencies = sorted(
        set(plan["dependencies"]) - supplied_families
    )

    for key in ("CFLAGS", "CXXFLAGS", "CPPFLAGS"):
        environment[key] = " ".join(filter(None, [
            environment[key],
            *dependency_cflags,
        ]))

    environment["LDFLAGS"] = " ".join(filter(None, [
        environment["LDFLAGS"],
        *dependency_ldflags,
    ]))

    environment["LIBS"] = " ".join(dependency_libs)

    commands = []

    for original in plan["commands"]:
        command = dict(original)
        argv = list(original["argv"])

        if argv[0].startswith("./"):
            program = source / argv[0][2:]

            if (
                program.is_symlink()
                or not program.is_file()
                or program.stat().st_size == 0
                or not os.access(program, os.X_OK)
            ):
                raise ValueError("Local build script unavailable.")

            argv[0] = str(program)

        if command["phase"] == "configure":
            for argument in list(argv):
                if argument.startswith("LIBS="):
                    argv.remove(argument)

                    environment["LIBS"] = " ".join(
                        filter(None, [
                            environment["LIBS"],
                            argument[5:],
                        ])
                    )

        if command["phase"] == "stage_install":
            argv.append("DESTDIR=" + str(staging))

        command["argv"] = argv
        command["working_directory"] = str(source)
        command["shell"] = False

        commands.append(command)

    return {
        **plan,
        "commands": commands,
        "environment": environment,
        "dependency_results": dependency_results,
        "missing_dependencies": missing_dependencies,
        "dependency_metadata_complete": not missing_dependencies,
        "dependency_parameters_bound": bool(dependency_results),
        "static_dependencies": static_dependencies,
        "dependency_compatibility_verified": False,
        "recursive_dependencies_verified": False,
        "toolchain_directory": str(toolchain),
        "sysroot_directory": str(sysroot),
        "source_directory": str(source),
        "staging_directory": str(staging),
        "compiler_paths_verified": True,
        "compiler_execution_verified": False,
        "destdir_bound": True,
        "staging_directory_empty": True,
        "environment_execution_verified": False,
        "dependency_flags_verified": False,
        "filesystem_isolation_verified": False,
        "execution_authorized": False,
        "installation_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def resolve_library_build_order(
    variants,
    *,
    host,
    existing_pkgconfig=None,
    android=False,
    api_level=None,
    libc=None,
):
    """Resolve recipe dependencies without executing target programs."""
    from .pkgconfig import parse_pkgconfig
    from .catalog import identify_pkgconfig_library

    if (
        type(variants) not in (list, tuple)
        or not variants
        or len(variants) > 25
        or any(type(item) is not str for item in variants)
        or len(set(variants)) != len(variants)
    ):
        raise ValueError("Invalid library variant selection.")

    if existing_pkgconfig is None:
        existing_pkgconfig = {}

    if (
        type(existing_pkgconfig) is not dict
        or len(existing_pkgconfig) > 128
    ):
        raise ValueError("Invalid pkg-config metadata.")

    existing = {}

    for name, content in existing_pkgconfig.items():
        if (
            type(name) is not str
            or type(content) is not str
            or len(content) > 65536
        ):
            raise ValueError("Invalid pkg-config entry.")

        definition = identify_pkgconfig_library(name)

        if definition is None:
            continue

        metadata = parse_pkgconfig(content)

        existing.setdefault(
            definition.library_id, []
        ).append(name)

    plans = {}

    for variant in variants:
        plan = prepare_library_build_commands(
            variant,
            host=host,
            android=android,
            api_level=api_level,
            libc=libc,
        )

        family = plan["library_id"]

        if family in plans:
            raise ValueError(
                "Multiple variants of one library selected."
            )

        plans[family] = plan

    ordered = []
    visiting = set()
    completed = set()
    missing = set()
    metadata_candidates = set()

    def visit(family):
        if family in completed:
            return

        if family in visiting:
            raise ValueError("Cyclic library dependency.")

        visiting.add(family)

        for dependency in plans[family]["dependencies"]:
            if dependency in plans:
                visit(dependency)

            elif dependency in existing:
                metadata_candidates.add(dependency)

            else:
                missing.add(dependency)

        visiting.remove(family)
        completed.add(family)

        ordered.append({
            "library_id": family,
            "variant": plans[family]["variant"],
            "dependencies": plans[family]["dependencies"],
        })

    for family in plans:
        visit(family)

    return {
        "build_order": ordered,
        "missing_dependencies": sorted(missing),
        "existing_metadata_candidates": sorted(
            metadata_candidates
        ),
        "pkgconfig_metadata": existing,
        "dependency_order_resolved": not missing,
        "dependency_compatibility_verified": False,
        "dependency_flags_verified": False,
        "elf_dependencies_verified": False,
        "execution_authorized": False,
        "installation_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }


def resolve_library_dependency_flags(
    sysroot_directory,
    pkgconfig_name,
    pkgconfig_content,
):
    """Resolve conservative target-only pkg-config arguments."""
    import re
    import shlex
    from pathlib import Path

    from .pkgconfig import parse_pkgconfig
    from .catalog import identify_pkgconfig_library

    if type(pkgconfig_name) is not str:
        raise ValueError("Invalid pkg-config name.")

    definition = identify_pkgconfig_library(
        pkgconfig_name
    )

    if definition is None or definition.system_library:
        raise ValueError("Unsupported library dependency.")

    root = Path(sysroot_directory)

    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid target sysroot.")

    root = root.resolve(strict=True)

    if not re.fullmatch(
        r"/[A-Za-z0-9_./+-]+", str(root)
    ):
        raise ValueError("Unsupported sysroot path.")

    metadata = parse_pkgconfig(pkgconfig_content)

    def target_directory(value):
        if (
            not re.fullmatch(
                r"/[A-Za-z0-9_./+-]+", value
            )
            or ".." in Path(value).parts
        ):
            raise ValueError("Invalid target directory.")

        candidate = root / value.lstrip("/")

        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise ValueError(
                "Target directory unavailable."
            ) from exc

        if (
            not resolved.is_relative_to(root)
            or not resolved.is_dir()
        ):
            raise ValueError("Unsafe target directory.")

        return str(resolved)

    def resolve_flags(value, *, compiler):
        result = []

        for token in shlex.split(value):
            if compiler and token.startswith("-I"):
                token = "-I" + target_directory(token[2:])

            elif not compiler and token.startswith("-L"):
                token = "-L" + target_directory(token[2:])

            elif not compiler and re.fullmatch(
                r"-l[A-Za-z0-9_+.-]+", token
            ):
                pass

            elif compiler and re.fullmatch(
                r"-D[A-Za-z_][A-Za-z0-9_]*(=[A-Za-z0-9_.+-]+)?",
                token,
            ):
                pass

            elif token == "-pthread":
                pass

            else:
                raise ValueError(
                    "Unsupported pkg-config argument: " + token
                )

            if token not in result:
                result.append(token)

        return result

    cflags = resolve_flags(
        metadata.cflags, compiler=True
    )

    ldflags = resolve_flags(
        metadata.libs, compiler=False
    )

    private_ldflags = resolve_flags(
        metadata.libs_private, compiler=False
    )

    return {
        "library_id": definition.library_id,
        "pkgconfig_name": pkgconfig_name,
        "version": metadata.version,
        "sysroot": str(root),
        "cflags": cflags,
        "ldflags": ldflags,
        "private_ldflags": private_ldflags,
        "requires": metadata.requires,
        "requires_private": metadata.requires_private,
        "explicit_paths_verified": True,
        "recursive_dependencies_verified": False,
        "library_files_verified": False,
        "dependency_flags_verified": False,
        "abi_compatibility_verified": False,
        "execution_authorized": False,
        "installation_authorized": False,
        "build_started": False,
        "checkout_started": False,
    }

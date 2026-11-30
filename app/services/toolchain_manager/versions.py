"""Independent toolchain package version comparison."""

import re
from enum import Enum


class VersionRelation(str, Enum):
    OLDER = "older"
    EQUAL = "equal"
    NEWER = "newer"
    UNKNOWN = "unknown"


def parse_version(value):
    """Parse numeric package versions without executing tools."""
    if not isinstance(value, str) or len(value) > 128:
        return None

    if not re.fullmatch(
        r"[vV]?[0-9]{1,9}(?:[.][0-9]{1,9}){0,7}",
        value,
    ):
        return None

    parts = [
        int(part)
        for part in value.lstrip("vV").split(".")
    ]

    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()

    return tuple(parts)


def compare_versions(installed, available):
    """Compare installed and available package versions."""
    current = parse_version(installed)
    candidate = parse_version(available)

    if current is None or candidate is None:
        return VersionRelation.UNKNOWN

    length = max(len(current), len(candidate))

    current += (0,) * (length - len(current))
    candidate += (0,) * (length - len(candidate))

    if current < candidate:
        return VersionRelation.OLDER

    if current > candidate:
        return VersionRelation.NEWER

    return VersionRelation.EQUAL



def parse_bootlin_version(value):
    """Parse explicit Bootlin year.month-revision versions."""
    if not isinstance(value, str):
        return None

    match = re.fullmatch(
        r"([0-9]{4})[.]([0-9]{2})-([0-9]{1,9})",
        value,
    )

    if match is None:
        return None

    year, month, revision = (
        int(part) for part in match.groups()
    )

    if not 2000 <= year <= 9999:
        return None

    if not 1 <= month <= 12:
        return None

    if revision < 1:
        return None

    return year, month, revision


def compare_provider_versions(installed, available, provider):
    """Compare versions using the explicit provider format."""
    if provider != "bootlin":
        return compare_versions(installed, available)

    current = parse_bootlin_version(installed)
    candidate = parse_bootlin_version(available)

    if current is None or candidate is None:
        return VersionRelation.UNKNOWN

    if current < candidate:
        return VersionRelation.OLDER

    if current > candidate:
        return VersionRelation.NEWER

    return VersionRelation.EQUAL


def compare_library_versions(installed, available, family):
    """Compare library versions without executing external tools."""

    if family != "openssl":
        return compare_versions(installed, available)

    def parse_openssl(value):
        if not isinstance(value, str) or len(value) > 128:
            return None

        match = re.fullmatch(
            r"[vV]?([0-9]{1,9})[.]"
            r"([0-9]{1,9})[.]"
            r"([0-9]{1,9})([a-z]{0,2})",
            value,
        )

        if match is None:
            return None

        major, minor, patch, suffix = match.groups()

        numbers = (
            int(major), int(minor), int(patch)
        )

        if suffix and numbers[0] >= 3:
            return None

        return numbers + (len(suffix), suffix)

    current = parse_openssl(installed)
    candidate = parse_openssl(available)

    if current is None or candidate is None:
        return VersionRelation.UNKNOWN

    branch_length = 2 if current[0] >= 3 else 3

    if current[:branch_length] != candidate[:branch_length]:
        return VersionRelation.UNKNOWN

    if current < candidate:
        return VersionRelation.OLDER

    if current > candidate:
        return VersionRelation.NEWER

    return VersionRelation.EQUAL


def select_library_version(family, installed_version, candidates):
    """Select a newer comparable version from supplied metadata.

    This function performs no network or filesystem operations.
    Selected versions are not authenticated by this function.
    """
    import re

    if not isinstance(family, str) or not family:
        raise ValueError("Invalid library family.")

    if not isinstance(installed_version, str):
        raise ValueError("Installed version required.")

    if not isinstance(candidates, (tuple, list)):
        raise ValueError("Invalid version candidates.")

    if len(candidates) > 10000:
        raise ValueError("Too many version candidates.")

    selected = installed_version
    comparable = 0
    rejected = 0

    for candidate in candidates:
        if (
            not isinstance(candidate, str)
            or not re.fullmatch(
                r"[0-9][A-Za-z0-9_.+-]{0,127}",
                candidate,
            )
        ):
            rejected += 1
            continue

        relation = compare_library_versions(
            installed_version,
            candidate,
            family,
        )

        if relation.value == "unknown":
            rejected += 1
            continue

        comparable += 1

        if compare_library_versions(
            selected,
            candidate,
            family,
        ).value == "older":
            selected = candidate

    update_available = (
        compare_library_versions(
            installed_version,
            selected,
            family,
        ).value == "older"
    )

    return {
        "library_id": family,
        "installed_version": installed_version,
        "selected_version": (
            selected if update_available else None
        ),
        "update_candidate_available": update_available,
        "comparable_candidates": comparable,
        "rejected_candidates": rejected,
        "provider_metadata_verified": False,
        "compatibility_verified": False,
        "download_authorized": False,
        "execution_authorized": False,
    }


# Independent upstream library tag metadata.

LIBRARY_TAG_PROVIDERS = {
    "openssl": "openssl/openssl",
    "curl": "curl/curl",
    "zlib": "madler/zlib",
    "libusb": "libusb/libusb",
}


def library_tag_candidates(family, tags):
    """Parse stable upstream tag names without executing commands."""
    import re

    if family not in LIBRARY_TAG_PROVIDERS:
        raise ValueError("Unsupported library tag provider.")

    if not isinstance(tags, (list, tuple)):
        raise ValueError("Invalid tag metadata.")

    if len(tags) > 10000:
        raise ValueError("Too many library tags.")

    versions = set()
    rejected = 0

    for tag in tags:
        if (
            not isinstance(tag, str)
            or not 1 <= len(tag) <= 128
        ):
            rejected += 1
            continue

        version = None

        if family == "openssl":
            match = re.fullmatch(
                r"openssl-([0-9]+[.][0-9]+[.][0-9]+)",
                tag,
            )

            if match:
                version = match.group(1)
            else:
                match = re.fullmatch(
                    r"OpenSSL_([0-9]+)_([0-9]+)_"
                    r"([0-9]+)([a-z]{0,2})",
                    tag,
                )

                if match:
                    version = (
                        ".".join(match.groups()[:3])
                        + match.group(4)
                    )

        elif family == "curl":
            match = re.fullmatch(
                r"curl-([0-9]+)_([0-9]+)_([0-9]+)",
                tag,
            )

            if match:
                version = ".".join(match.groups())

        elif family in {"zlib", "libusb"}:
            match = re.fullmatch(
                r"v([0-9]+[.][0-9]+[.][0-9]+)",
                tag,
            )

            if match:
                version = match.group(1)

        if version is None:
            rejected += 1
            continue

        versions.add(version)

    return {
        "library_id": family,
        "repository": LIBRARY_TAG_PROVIDERS[family],
        "versions": sorted(versions),
        "rejected_tags": rejected,
        "provider_metadata_verified": False,
        "download_authorized": False,
        "execution_authorized": False,
    }


def plan_library_tag_update(family, installed_version, tags):
    """Select a candidate from supplied upstream tag metadata."""

    metadata = library_tag_candidates(family, tags)

    selection = select_library_version(
        family,
        installed_version,
        metadata["versions"],
    )

    return {
        "metadata": metadata,
        "selection": selection,
        "read_only": True,
    }


def fetch_library_tags(family, *, opener=None, max_pages=100):
    """Fetch upstream tag metadata only, never source archives."""
    import json
    import urllib.request
    from urllib.error import HTTPError

    if family not in LIBRARY_TAG_PROVIDERS:
        raise ValueError("Unsupported library provider.")

    if type(max_pages) is not int or not 1 <= max_pages <= 100:
        raise ValueError("Invalid pagination limit.")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise HTTPError(
                req.full_url,
                code,
                "Provider redirect refused.",
                headers,
                fp,
            )

    if opener is None:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            NoRedirect(),
        ).open

    repository = LIBRARY_TAG_PROVIDERS[family]

    tags = []
    complete = False
    pages = 0

    for page in range(1, max_pages + 1):
        url = (
            "https://api.github.com/repos/"
            + repository
            + "/tags?per_page=100&page="
            + str(page)
        )

        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "Speedy-OSCam-Build",
                "Accept-Encoding": "identity",
            },
            method="GET",
        )

        with opener(request, timeout=10) as response:
            if response.status != 200:
                raise ValueError("Unexpected provider status.")

            if response.geturl() != url:
                raise ValueError("Unexpected provider URL.")

            content_type = response.headers.get(
                "Content-Type", ""
            ).split(";")[0].strip().lower()

            if content_type != "application/json":
                raise ValueError("Unexpected provider content type.")

            encoding = response.headers.get(
                "Content-Encoding", "identity"
            ).lower()

            if encoding != "identity":
                raise ValueError("Unexpected content encoding.")

            payload = response.read(1048577)

        if len(payload) > 1048576:
            raise ValueError("Provider metadata too large.")

        data = json.loads(payload)

        if not isinstance(data, list) or len(data) > 100:
            raise ValueError("Invalid provider response.")

        pages += 1

        for item in data:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("name"), str)
                or not 1 <= len(item["name"]) <= 128
            ):
                raise ValueError("Invalid provider tag.")

            tags.append(item["name"])

        if len(data) < 100:
            complete = True
            break

    return {
        "library_id": family,
        "repository": repository,
        "tags": tags,
        "pages": pages,
        "metadata_complete": complete,
        "metadata_only": True,
        "download_authorized": False,
        "execution_authorized": False,
    }


def check_library_provider_version(
    family,
    installed_version,
    *,
    opener=None,
    max_pages=100,
):
    """Retrieve provider metadata and calculate a version candidate."""

    remote = fetch_library_tags(
        family,
        opener=opener,
        max_pages=max_pages,
    )

    result = plan_library_tag_update(
        family,
        installed_version,
        remote["tags"],
    )

    result["provider"] = {
        "repository": remote["repository"],
        "pages": remote["pages"],
        "metadata_complete": remote["metadata_complete"],
        "metadata_only": True,
    }

    if not remote["metadata_complete"]:
        result["selection"]["selected_version"] = None
        result["selection"]["update_candidate_available"] = False

    return result


# Independent library variant identification.

def identify_library_variant(
    family,
    version,
    *,
    sonames=(),
    configured_variant=None,
):
    """Identify a source variant without claiming ABI compatibility."""
    import re

    if not isinstance(family, str):
        raise ValueError("Invalid library family.")

    if (
        not isinstance(version, str)
        or len(version) > 128
    ):
        raise ValueError("Invalid library version.")

    if (
        not isinstance(sonames, (tuple, list))
        or len(sonames) > 128
        or any(
            not isinstance(name, str)
            or len(name) > 128
            for name in sonames
        )
    ):
        raise ValueError("Invalid SONAME evidence.")

    names = set(sonames)
    candidates = []
    fixed_version = None

    if family == "openssl":
        match = re.fullmatch(
            r"([0-9]{1,3})[.]([0-9]{1,3})[.]"
            r"([0-9]{1,9})([a-z]{0,2})",
            version,
        )

        if match:
            major, minor, patch = map(
                int, match.groups()[:3]
            )

            suffix = match.group(4)

            if major == 3 and 0 <= minor <= 6 and not suffix:
                candidates = [f"SSL_3{minor}0"]

            elif (major, minor, patch) == (1, 1, 1):
                candidates = ["SSL_111"]

            elif (major, minor, patch) == (1, 1, 0):
                candidates = ["SSL_110"]

            elif (major, minor, patch) == (1, 0, 2):
                standard = "libcrypto.so.1.0.2" in names
                fritzbox = "libcrypto.so.1.0.0" in names

                if standard and not fritzbox:
                    candidates = ["SSL_102"]
                elif fritzbox and not standard:
                    candidates = ["SSL_102B"]
                else:
                    candidates = ["SSL_102", "SSL_102B"]

            elif (major, minor, patch) == (1, 0, 0):
                candidates = ["SSL_100"]

            elif (major, minor, patch) == (0, 9, 8):
                candidates = ["SSL_098"]

    elif family in {
        "curl", "zlib", "libusb", "pcsc", "ccid"
    }:
        if re.fullmatch(
            r"[0-9]{1,9}[.][0-9]{1,9}[.][0-9]{1,9}",
            version,
        ):
            if family == "curl":
                candidates = ["LIB_CURL"]

            elif family == "zlib":
                candidates = ["LIB_ZLIB"]

            elif family == "libusb":
                if version == "0.1.12":
                    candidates = ["LIB_USB0"]
                elif version == "1.0.23":
                    candidates = ["LIB_USB", "LIB_USBB"]
                elif version.startswith("1."):
                    candidates = ["LIB_USB"]

            elif family == "pcsc":
                candidates = ["LIB_PCSC"]

                if version == "1.9.5":
                    candidates.append("LIB_PCSCB")

            elif family == "ccid":
                candidates = ["LIB_CCID"]

                if version == "1.5.5":
                    candidates.append("LIB_CCIDB")

    elif family == "libdvbcsa":
        if re.fullmatch(
            r"1[.]1[.]0(?:-[A-Za-z0-9_]+){0,2}",
            version,
        ):
            candidates = [
                "LIB_DVBCSA",
                "LIB_DVBC32",
                "LIB_DVBC64",
            ]

    if configured_variant is not None:
        if configured_variant not in candidates:
            raise ValueError("Configured variant conflicts with evidence.")

        candidates = [configured_variant]

    variant = candidates[0] if len(candidates) == 1 else None

    fixed_versions = {
        "LIB_USB0": "0.1.12",
        "LIB_USBB": "1.0.23",
        "LIB_PCSCB": "1.9.5",
        "LIB_CCIDB": "1.5.5",
    }

    fixed_version = fixed_versions.get(variant)

    if variant is None:
        status = "ambiguous" if candidates else "unknown"
    elif fixed_version is not None:
        status = "fixed_version"
    elif family == "libdvbcsa":
        status = "source_revision_required"
    else:
        status = "identified"

    return {
        "library_id": family,
        "installed_version": version,
        "variant": variant,
        "candidates": candidates,
        "status": status,
        "fixed_version": fixed_version,
        "compatibility_verified": False,
        "download_authorized": False,
        "execution_authorized": False,
    }


# Original independent PCSC and CCID metadata providers.

LIBRARY_DIRECTORY_PROVIDERS = {
    "pcsc": (
        "https://pcsclite.apdu.fr/files/",
        "pcsc-lite",
    ),
    "ccid": (
        "https://ccid.apdu.fr/files/",
        "ccid",
    ),
}


def parse_library_directory(family, html):
    """Extract stable archive names without executing HTML."""
    import re
    from html.parser import HTMLParser

    if family not in LIBRARY_DIRECTORY_PROVIDERS:
        raise ValueError("Unsupported directory provider.")

    if not isinstance(html, str) or len(html) > 1048576:
        raise ValueError("Invalid directory metadata.")

    base, prefix = LIBRARY_DIRECTORY_PROVIDERS[family]

    pattern = re.compile(
        re.escape(prefix)
        + r"-([0-9]{1,6}[.][0-9]{1,6}[.][0-9]{1,6})"
        + r"[.]tar[.](?:bz2|xz|gz)"
    )

    class DirectoryParser(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.archives = set()

        def handle_starttag(self, tag, attrs):
            if tag != "a":
                return

            links = [
                value for key, value in attrs
                if key == "href"
            ]

            if len(links) != 1:
                return

            href = links[0]

            if not isinstance(href, str):
                return

            match = pattern.fullmatch(href)

            if match is None:
                return

            self.archives.add(
                (match.group(1), href)
            )

            if len(self.archives) > 4096:
                raise ValueError("Too many archive entries.")

    parser = DirectoryParser()
    parser.feed(html)
    parser.close()

    if not parser.archives:
        raise ValueError("No recognized provider archives.")

    archives = sorted(
        parser.archives,
        key=lambda item: (
            tuple(map(int, item[0].split("."))),
            item[1],
        ),
        reverse=True,
    )

    return [
        {
            "version": version,
            "filename": filename,
            "url": base + filename,
        }
        for version, filename in archives
    ]


def fetch_library_directory(family, *, opener=None):
    """Fetch directory metadata only."""
    import urllib.request
    from urllib.error import HTTPError

    if family not in LIBRARY_DIRECTORY_PROVIDERS:
        raise ValueError("Unsupported directory provider.")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(
            self, req, fp, code, msg, headers, newurl
        ):
            raise HTTPError(
                req.full_url,
                code,
                "Provider redirect refused.",
                headers,
                fp,
            )

    if opener is None:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            NoRedirect(),
        ).open

    url, _ = LIBRARY_DIRECTORY_PROVIDERS[family]

    request = urllib.request.Request(
        url,
        headers={
            "Accept": "text/html",
            "Accept-Encoding": "identity",
            "User-Agent": "Speedy-OSCam-Build",
        },
        method="GET",
    )

    with opener(request, timeout=10) as response:
        if response.status != 200:
            raise ValueError("Unexpected provider status.")

        if response.geturl() != url:
            raise ValueError("Unexpected provider URL.")

        content_type = response.headers.get(
            "Content-Type", ""
        ).split(";")[0].strip().lower()

        if content_type != "text/html":
            raise ValueError("Unexpected provider content type.")

        if response.headers.get(
            "Content-Encoding", "identity"
        ).lower() != "identity":
            raise ValueError("Unexpected content encoding.")

        payload = response.read(1048577)

    if len(payload) > 1048576:
        raise ValueError("Provider metadata too large.")

    archives = parse_library_directory(
        family,
        payload.decode("utf-8", errors="strict"),
    )

    return {
        "library_id": family,
        "provider_url": url,
        "archives": archives,
        "metadata_only": True,
        "download_authorized": False,
        "execution_authorized": False,
    }


def check_library_directory_version(
    family,
    installed_version,
    *,
    configured_variant=None,
    opener=None,
):
    """Plan directory-based updates without authorizing installation."""

    variant = identify_library_variant(
        family,
        installed_version,
        configured_variant=configured_variant,
    )

    result = {
        "library_id": family,
        "installed_version": installed_version,
        "variant": variant,
        "available_version": None,
        "candidate_archives": [],
        "provider_checked": False,
        "status": variant["status"],
        "compatibility_verified": False,
        "download_authorized": False,
        "execution_authorized": False,
    }

    if variant["status"] != "identified":
        return result

    if family not in LIBRARY_DIRECTORY_PROVIDERS:
        raise ValueError("Unsupported directory provider.")

    remote = fetch_library_directory(
        family,
        opener=opener,
    )

    result["provider_checked"] = True

    newer = [
        item for item in remote["archives"]
        if compare_library_versions(
            installed_version,
            item["version"],
            family,
        ) == VersionRelation.OLDER
    ]

    if not newer:
        result["status"] = "no_newer_comparable_version"
        return result

    available = newer[0]["version"]

    result["available_version"] = available

    result["candidate_archives"] = [
        item for item in newer
        if item["version"] == available
    ]

    result["status"] = "compatibility_pending"

    return result


LIBRARY_UPDATE_PROVIDERS = frozenset(
    set(LIBRARY_TAG_PROVIDERS)
    | set(LIBRARY_DIRECTORY_PROVIDERS)
)


def check_library_variant_update(
    family,
    installed_version,
    *,
    sonames=(),
    configured_variant=None,
    opener=None,
):
    """Combine variant identification and upstream version checks."""

    variant = identify_library_variant(
        family,
        installed_version,
        sonames=sonames,
        configured_variant=configured_variant,
    )

    result = {
        "library_id": family,
        "installed_version": installed_version,
        "variant": variant,
        "status": variant["status"],
        "available_version": None,
        "provider_checked": False,
        "provider": None,
        "selection": None,
        "candidate_archives": [],
        "read_only": True,
        "compatibility_verified": False,
        "download_authorized": False,
        "execution_authorized": False,
    }

    if variant["status"] != "identified":
        return result

    if family not in LIBRARY_UPDATE_PROVIDERS:
        result["status"] = "provider_unsupported"
        return result

    if family in LIBRARY_TAG_PROVIDERS:
        remote = check_library_provider_version(
            family,
            installed_version,
            opener=opener,
        )

        result["provider_checked"] = True
        result["provider"] = remote["provider"]
        result["selection"] = remote["selection"]

        if remote["provider"]["metadata_complete"] is not True:
            result["status"] = "metadata_incomplete"
            return result

        available = remote["selection"]["selected_version"]

        if available is None:
            result["status"] = (
                "no_newer_comparable_version"
                if remote["selection"]["comparable_candidates"] > 0
                else "version_unknown"
            )
            return result

    else:
        remote = check_library_directory_version(
            family,
            installed_version,
            configured_variant=variant["variant"],
            opener=opener,
        )

        result["provider_checked"] = remote["provider_checked"]

        result["provider"] = {
            "url": LIBRARY_DIRECTORY_PROVIDERS[family][0],
            "metadata_only": True,
        }

        available = remote["available_version"]

        if available is None:
            result["status"] = remote["status"]
            return result

        result["candidate_archives"] = remote[
            "candidate_archives"
        ]

    try:
        available_variant = identify_library_variant(
            family,
            available,
            sonames=sonames,
            configured_variant=variant["variant"],
        )
    except ValueError:
        result["status"] = "variant_conflict"
        result["candidate_archives"] = []
        return result

    if available_variant["variant"] != variant["variant"]:
        result["status"] = "variant_conflict"
        result["candidate_archives"] = []
        return result

    if compare_library_versions(
        installed_version,
        available,
        family,
    ) != VersionRelation.OLDER:
        result["status"] = "version_conflict"
        result["candidate_archives"] = []
        return result

    result["available_version"] = available
    result["status"] = "compatibility_pending"

    return result

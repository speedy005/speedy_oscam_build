import base64
import binascii
import re
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit


ALLOWED_HOSTS = {
    "simplebuild.dedyn.io",
    "toolchains.bootlin.com",
    "files.streamboard.tv",
}

MD5_PATTERN = re.compile(r"^[a-fA-F0-9]{32}$")

SIMPLEBUILD_PLUGIN_VERSION = "0.27.0"
SIMPLEBUILD_TOOLCHAIN_BASE = "https://simplebuild.dedyn.io/toolchains/"


def parse_toolchain_metadata(config: dict[str, str]) -> dict:
    encoded_url = config.get("_toolchainfilename", "").strip()
    checksum = config.get("_md5sum", "").strip()

    if not encoded_url or not checksum:
        raise ValueError("Download-Adresse oder Prüfsumme fehlt.")

    try:
        url = base64.b64decode(encoded_url, validate=True).decode("utf-8").strip()
    except (binascii.Error, UnicodeDecodeError) as exc:
        raise ValueError("Ungültige Base64-Download-Adresse.") from exc

    if "${pversion}" in url:
        if not url.startswith(SIMPLEBUILD_TOOLCHAIN_BASE):
            raise ValueError("Versionsplatzhalter in nicht freigegebener URL.")
        if url.count("${pversion}") != 1:
            raise ValueError("Ungültiger Versionsplatzhalter.")
        url = url.replace("${pversion}", SIMPLEBUILD_PLUGIN_VERSION)

    parsed = urlsplit(url)

    if parsed.scheme != "https":
        raise ValueError("Nur HTTPS-Download-Adressen sind erlaubt.")

    if parsed.hostname not in ALLOWED_HOSTS:
        raise ValueError("Download-Domain ist nicht freigegeben.")

    if parsed.username or parsed.password or parsed.port not in (None, 443):
        raise ValueError("Unzulässige Zugangsdaten oder Port in der URL.")

    if parsed.fragment:
        raise ValueError("URL-Fragmente sind nicht erlaubt.")

    url_filename = PurePosixPath(unquote(parsed.path)).name

    if not url_filename or url_filename in (".", ".."):
        raise ValueError("Ungültiger Archivdateiname.")

    parts = checksum.split()

    if len(parts) != 2 or not MD5_PATTERN.fullmatch(parts[0]):
        raise ValueError("Ungültiges MD5-Prüfsummenformat.")

    expected_filename = parts[1]

    if (
        "/" in expected_filename
        or "\\" in expected_filename
        or expected_filename in (".", "..")
    ):
        raise ValueError("Ungültiger erwarteter Archivdateiname.")

    if url_filename != expected_filename:
        raise ValueError("Archivname in URL und Prüfsumme stimmen nicht überein.")

    return {
        "url": url,
        "host": parsed.hostname,
        "url_filename": url_filename,
        "expected_filename": expected_filename,
        "expected_md5": parts[0].lower(),
    }

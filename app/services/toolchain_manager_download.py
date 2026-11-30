import hashlib
import hmac
import os
import tempfile
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from app.services.toolchain_manager_metadata import ALLOWED_HOSTS


REDIRECT_STATUSES = {301, 302, 303, 307, 308}
CHUNK_SIZE = 1024 * 1024
DEFAULT_MAX_BYTES = 8 * 1024 * 1024 * 1024
MAX_REDIRECTS = 5


def validate_download_url(url: str) -> str:
    parsed = urlsplit(url)

    if parsed.scheme != "https":
        raise ValueError("Download und Weiterleitungen müssen HTTPS verwenden.")

    if parsed.hostname is None or parsed.hostname.lower() not in ALLOWED_HOSTS:
        raise ValueError("Nicht freigegebener Download-Host.")

    if parsed.username or parsed.password:
        raise ValueError("Zugangsdaten in Download-URLs sind nicht erlaubt.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Ungültiger URL-Port.") from exc

    if port not in (None, 443):
        raise ValueError("Nicht freigegebener URL-Port.")

    if parsed.fragment:
        raise ValueError("URL-Fragmente sind nicht erlaubt.")

    if "\\" in parsed.path or any(
        segment in (".", "..")
        for segment in parsed.path.split("/")
    ):
        raise ValueError("Unsicherer URL-Pfad.")

    return url


def download_toolchain(
    metadata: dict,
    destination_dir: Path,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> dict:
    if max_bytes <= 0:
        raise ValueError("Das Download-Limit muss größer als null sein.")

    url = validate_download_url(metadata["url"])
    filename = metadata["expected_filename"]
    expected_md5 = metadata["expected_md5"].lower()

    if (
        not filename
        or filename in (".", "..")
        or "/" in filename
        or "\\" in filename
    ):
        raise ValueError("Ungültiger Archivname.")

    destination_dir = Path(destination_dir)
    destination_dir.mkdir(parents=True, exist_ok=True)

    target = destination_dir / filename

    if target.exists():
        raise FileExistsError(f"Archiv existiert bereits: {target.name}")

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{filename}.",
        suffix=".part",
        dir=destination_dir,
    )
    temporary_path = Path(temporary_name)

    md5_hash = hashlib.md5()
    sha256_hash = hashlib.sha256()
    downloaded = 0
    redirects = 0
    current_url = url

    timeout = httpx.Timeout(
        connect=20.0,
        read=120.0,
        write=30.0,
        pool=20.0,
    )

    try:
        with os.fdopen(fd, "wb") as output:
            with httpx.Client(
                follow_redirects=False,
                timeout=timeout,
                trust_env=False,
            ) as client:
                while True:
                    validate_download_url(current_url)

                    with client.stream("GET", current_url) as response:
                        if response.status_code in REDIRECT_STATUSES:
                            if redirects >= MAX_REDIRECTS:
                                raise ValueError("Zu viele HTTP-Weiterleitungen.")

                            location = response.headers.get("location")
                            if not location:
                                raise ValueError(
                                    "Weiterleitung ohne Location-Header."
                                )

                            current_url = validate_download_url(
                                urljoin(current_url, location)
                            )
                            redirects += 1
                            continue

                        response.raise_for_status()

                        content_length = response.headers.get("content-length")
                        if content_length is not None:
                            try:
                                declared_size = int(content_length)
                            except ValueError as exc:
                                raise ValueError(
                                    "Ungültiger Content-Length-Header."
                                ) from exc

                            if declared_size < 0 or declared_size > max_bytes:
                                raise ValueError(
                                    "Download überschreitet das Größenlimit."
                                )

                        for chunk in response.iter_bytes(CHUNK_SIZE):
                            if not chunk:
                                continue

                            downloaded += len(chunk)
                            if downloaded > max_bytes:
                                raise ValueError(
                                    "Download überschreitet das Größenlimit."
                                )

                            output.write(chunk)
                            md5_hash.update(chunk)
                            sha256_hash.update(chunk)

                    break

            output.flush()
            os.fsync(output.fileno())

        actual_md5 = md5_hash.hexdigest()

        if not hmac.compare_digest(actual_md5, expected_md5):
            raise ValueError(
                f"MD5-Prüfung fehlgeschlagen: erwartet {expected_md5}, "
                f"erhalten {actual_md5}"
            )

        if downloaded == 0:
            raise ValueError("Der Server hat ein leeres Archiv geliefert.")

        # Erst nach erfolgreicher Prüfung ohne Überschreiben übernehmen.
        os.link(temporary_path, target)
        temporary_path.unlink()

        return {
            "filename": filename,
            "path": str(target),
            "size_bytes": downloaded,
            "md5": actual_md5,
            "sha256": sha256_hash.hexdigest(),
            "redirects": redirects,
            "verified": True,
        }

    finally:
        if temporary_path.exists():
            temporary_path.unlink()

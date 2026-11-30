import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path


class SourceDiscoveryError(Exception):
    pass


def _run(command: list[str], cwd: Path, timeout: int = 15) -> str:
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SourceDiscoveryError("Quellenerkennung: Zeitüberschreitung.") from exc
    except OSError as exc:
        raise SourceDiscoveryError(f"Befehl konnte nicht ausgeführt werden: {exc}") from exc

    if result.returncode != 0:
        raise SourceDiscoveryError(
            result.stderr.strip() or f"Befehl fehlgeschlagen: {command[0]}"
        )

    return result.stdout.strip()


def inspect_source(source_path: str | Path) -> dict:
    path = Path(source_path).expanduser().resolve()

    if not path.is_dir():
        raise SourceDiscoveryError(f"Quellverzeichnis existiert nicht: {path}")

    if (path / ".git").exists() and shutil.which("git"):
        return _inspect_git(path)

    if (path / ".svn").is_dir():
        if not shutil.which("svn"):
            return {
                "path": str(path),
                "type": "svn",
                "status": "svn_not_installed",
                "message": "SVN-Metadaten gefunden, aber SVN ist nicht installiert.",
            }
        return _inspect_svn(path)

    if (path / "Makefile").is_file() or (path / "config.sh").is_file():
        return {
            "path": str(path),
            "type": "local",
            "status": "recognized",
            "is_oscam_source": True,
            "revision": None,
        }

    return {
        "path": str(path),
        "type": "local",
        "status": "unrecognized",
        "is_oscam_source": False,
        "revision": None,
    }


def _inspect_git(path: Path) -> dict:
    branch = _run(["git", "branch", "--show-current"], path)
    commit = _run(["git", "rev-parse", "HEAD"], path)
    remote_result = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=path,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    tag_result = subprocess.run(
        ["git", "describe", "--tags", "--always"],
        cwd=path,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )

    status = _run(["git", "status", "--porcelain"], path)
    dirty_count = len(status.splitlines())

    return {
        "path": str(path),
        "type": "git",
        "status": "recognized",
        "is_oscam_source": (path / "Makefile").is_file()
        or (path / "config.sh").is_file(),
        "remote": remote_result.stdout.strip() if remote_result.returncode == 0 else None,
        "branch": branch or None,
        "commit": commit,
        "revision": tag_result.stdout.strip() if tag_result.returncode == 0 else None,
        "dirty": dirty_count > 0,
        "dirty_files": dirty_count,
    }


def _inspect_svn(path: Path) -> dict:
    output = _run(["svn", "info", "--xml"], path)
    root = ET.fromstring(output)
    entry = root.find("entry")

    if entry is None:
        raise SourceDiscoveryError("SVN lieferte keine Repository-Informationen.")

    url = entry.findtext("url")
    revision = entry.get("revision")
    commit = entry.find("commit")
    author = commit.findtext("author") if commit is not None else None
    date = commit.findtext("date") if commit is not None else None

    return {
        "path": str(path),
        "type": "svn",
        "status": "recognized",
        "is_oscam_source": (path / "Makefile").is_file()
        or (path / "config.sh").is_file(),
        "remote": url,
        "revision": revision,
        "last_author": author,
        "last_changed": date,
    }

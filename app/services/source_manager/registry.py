import json
import os
import tempfile
from pathlib import Path
from threading import RLock

from app.api.schemas.source import SourceCreate, SourceInfo, SourceType
from app.core.config import DATA_DIR


REGISTRY_FILE = DATA_DIR / "sources.json"
_LOCK = RLock()


class SourceRegistryError(Exception):
    pass


def _read_registry() -> list[SourceInfo]:
    if not REGISTRY_FILE.exists():
        return []

    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise SourceRegistryError("Ungültiges Format der Source Registry.")

        return [SourceInfo.model_validate(item) for item in data]

    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise SourceRegistryError(
            f"Source Registry kann nicht gelesen werden: {exc}"
        ) from exc


def _write_registry(sources: list[SourceInfo]) -> None:
    REGISTRY_FILE.parent.mkdir(parents=True, exist_ok=True)

    payload = json.dumps(
        [source.model_dump(mode="json") for source in sources],
        indent=2,
        ensure_ascii=False,
    ) + "\n"

    temporary_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=REGISTRY_FILE.parent,
            prefix=".sources-",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(payload)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())

        os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, REGISTRY_FILE)

    except OSError as exc:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise SourceRegistryError(
            f"Source Registry kann nicht gespeichert werden: {exc}"
        ) from exc


def list_sources() -> list[SourceInfo]:
    with _LOCK:
        return _read_registry()


def get_source(source_id: str) -> SourceInfo:
    with _LOCK:
        for source in _read_registry():
            if source.id == source_id:
                return source

    raise SourceRegistryError(f"Quelle '{source_id}' wurde nicht gefunden.")


def register_source(data: SourceCreate) -> SourceInfo:
    with _LOCK:
        sources = _read_registry()

        if any(source.id == data.name for source in sources):
            raise SourceRegistryError(
                f"Eine Quelle mit dem Namen '{data.name}' existiert bereits."
            )

        local_path = None

        if data.source_type == SourceType.LOCAL:
            path = Path(data.local_path or "").expanduser().resolve()

            if not path.is_dir():
                raise SourceRegistryError(
                    f"Lokales Quellverzeichnis existiert nicht: {path}"
                )

            if not (path / ".git").exists() and not (path / ".svn").exists():
                if not (path / "Makefile").is_file() and not (
                    path / "config.sh"
                ).is_file():
                    raise SourceRegistryError(
                        "Das Verzeichnis sieht nicht wie ein OSCam-Quellbaum aus."
                    )

            local_path = str(path)

        source = SourceInfo(
            id=data.name,
            name=data.name,
            source_type=data.source_type,
            url=data.url,
            local_path=local_path,
            revision=data.revision,
            source_origin=data.source_origin,
            source_key=data.source_key,
            status="registered",
        )

        sources.append(source)
        _write_registry(sources)
        return source


def remove_source(source_id: str) -> None:
    with _LOCK:
        sources = _read_registry()
        remaining = [source for source in sources if source.id != source_id]

        if len(remaining) == len(sources):
            raise SourceRegistryError(
                f"Quelle '{source_id}' wurde nicht gefunden."
            )

        # Entfernt ausschließlich den Registry-Eintrag.
        # Checkout-Verzeichnisse und Quelldateien bleiben unangetastet.
        _write_registry(remaining)


def record_source_checkout(
    source_id: str,
    checkout_path: Path,
    *,
    command_runner=None,
) -> SourceInfo:
    """Record a completed managed checkout without changing source files."""
    if command_runner is not None and not callable(command_runner):
        raise SourceRegistryError("Invalid repository command runner.")

    with _LOCK:
        sources = _read_registry()

        for index, source in enumerate(sources):
            if source.id != source_id:
                continue

            if source.source_type == SourceType.LOCAL:
                raise SourceRegistryError(
                    "Lokale Quellen besitzen keinen verwalteten Checkout."
                )

            if source.checkout_path is not None:
                raise SourceRegistryError(
                    "Für diese Quelle ist bereits ein Checkout registriert."
                )

            from app.services.source_manager.checkout import (
                managed_checkout_path,
            )

            expected = managed_checkout_path(source)
            actual = Path(checkout_path).expanduser().resolve()

            if actual != expected or not actual.is_dir():
                raise SourceRegistryError(
                    "Ungültiges oder nicht vorhandenes Checkout-Verzeichnis."
                )

            commit_hash = None
            if source.source_type == SourceType.GIT:
                from app.services.source_manager.revisions import (
                    get_git_head_commit,
                )

                head_options = {}
                if command_runner is not None:
                    head_options["command_runner"] = command_runner

                commit_hash = get_git_head_commit(
                    actual,
                    **head_options,
                )

            updated = source.model_copy(
                update={
                    "checkout_path": str(actual),
                    "commit_hash": commit_hash,
                    "status": "ready",
                }
            )

            sources[index] = updated
            _write_registry(sources)
            return updated

    raise SourceRegistryError(
        f"Quelle '{source_id}' wurde nicht gefunden."
    )


def record_source_revision(
    source_id: str,
    revision: str,
) -> SourceInfo:
    """Persist the selected revision of an existing managed Git source."""
    from app.services.source_manager.checkout import SourceCheckoutError
    from app.services.source_manager.revisions import (
        validate_git_revision_selection,
    )

    with _LOCK:
        source = get_source(source_id)

        if source.source_type != SourceType.GIT:
            raise SourceRegistryError(
                "Revisionsauswahl wird nur für Git-Quellen gespeichert."
            )

        if source.checkout_path is None or source.status != "ready":
            raise SourceRegistryError(
                "Die Quelle besitzt keinen registrierten, fertigen Checkout."
            )

        # Syntaxprüfung ohne erneuten Git-Zugriff:
        # Der tatsächliche Branch/Tag wurde zuvor beim Wechsel geprüft.
        try:
            validate_git_revision_selection(
                revision,
                {
                    "branches": [
                        revision.removeprefix("branch:")
                    ] if revision.startswith("branch:") else [],
                    "remote_branches": [
                        revision.removeprefix("remote:")
                    ] if revision.startswith("remote:") else [],
                    "tags": [
                        revision.removeprefix("tag:")
                    ] if revision.startswith("tag:") else [],
                },
            )
        except SourceCheckoutError as exc:
            raise SourceRegistryError(
                f"Ungültige Revisionsauswahl: {exc}"
            ) from exc

        from app.services.source_manager.revisions import (
            get_git_head_commit,
        )

        commit_hash = get_git_head_commit(Path(source.checkout_path))

        updated = source.model_copy(
            update={
                "revision": revision,
                "commit_hash": commit_hash,
            }
        )

        sources = list_sources()
        for index, item in enumerate(sources):
            if item.id == source_id:
                sources[index] = updated
                break
        else:
            raise SourceRegistryError(
                f"Quelle '{source_id}' wurde nicht gefunden."
            )

        _write_registry(sources)
        return updated


def record_source_fast_forward(
    source_id: str,
    previous_commit: str,
    new_commit: str,
    *,
    command_runner=None,
) -> SourceInfo:
    """Persist an explicitly applied fast-forward without changing revision."""
    from app.services.source_manager.revisions import get_git_head_commit

    def valid_commit(value: str) -> bool:
        return (
            isinstance(value, str)
            and len(value) in (40, 64)
            and all(character in "0123456789abcdef" for character in value)
        )

    if not valid_commit(previous_commit) or not valid_commit(new_commit):
        raise SourceRegistryError("Ungültiger Git-Commit für Registry-Update.")

    if previous_commit == new_commit:
        raise SourceRegistryError("Der neue Commit entspricht dem bisherigen.")

    with _LOCK:
        sources = _read_registry()

        for index, source in enumerate(sources):
            if source.id != source_id:
                continue

            if source.source_type != SourceType.GIT:
                raise SourceRegistryError(
                    "Fast-Forward-Speicherung ist nur für Git erlaubt."
                )

            if source.status != "ready" or not source.checkout_path:
                raise SourceRegistryError(
                    "Die Quelle besitzt keinen fertigen Git-Checkout."
                )

            if source.commit_hash != previous_commit:
                raise SourceRegistryError(
                    "Der registrierte Commit hat sich zwischenzeitlich geändert."
                )

            actual_commit = get_git_head_commit(Path(source.checkout_path), **({"command_runner": command_runner} if command_runner is not None else {}))
            if actual_commit != new_commit:
                raise SourceRegistryError(
                    "Git-HEAD stimmt nicht mit dem neuen Commit überein."
                )

            updated = source.model_copy(
                update={"commit_hash": new_commit}
            )
            sources[index] = updated
            _write_registry(sources)
            return updated

        raise SourceRegistryError(
            f"Quelle '{source_id}' wurde nicht gefunden."
        )


def record_source_registry_recovery(
    source_id: str,
    previous_commit: str,
    new_commit: str,
) -> SourceInfo:
    """Repair only the stored Git commit after a verified fast-forward."""
    from app.services.source_manager.checkout import SourceCheckoutError
    from app.services.source_manager.revisions import (
        inspect_git_registry_recovery,
    )

    with _LOCK:
        sources = _read_registry()

        for index, source in enumerate(sources):
            if source.id != source_id:
                continue

            if source.source_type != SourceType.GIT:
                raise SourceRegistryError(
                    "Registry-Reparatur ist nur für Git-Quellen erlaubt."
                )

            if source.status != "ready" or not source.checkout_path:
                raise SourceRegistryError(
                    "Die Quelle besitzt keinen fertigen Git-Checkout."
                )

            if source.commit_hash != previous_commit:
                raise SourceRegistryError(
                    "Der registrierte Commit wurde zwischenzeitlich geändert."
                )

            try:
                safety = inspect_git_registry_recovery(source)
            except SourceCheckoutError as exc:
                raise SourceRegistryError(
                    f"Registry-Reparatur nicht sicher: {exc}"
                ) from exc

            if (
                safety["previous_commit"] != previous_commit
                or safety["head_commit"] != new_commit
            ):
                raise SourceRegistryError(
                    "Git-HEAD oder gespeicherter Commit hat sich geändert."
                )

            updated = source.model_copy(
                update={"commit_hash": new_commit}
            )

            sources[index] = updated
            _write_registry(sources)
            return updated

        raise SourceRegistryError(
            f"Quelle '{source_id}' wurde nicht gefunden."
        )

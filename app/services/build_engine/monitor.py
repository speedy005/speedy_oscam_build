from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import json
import re
import threading
import uuid

from app.core.config import LOG_DIR


PHASES = (
    "CONFIG",
    "BUILD",
    "LINK",
    "STRIP",
    "UPX",
    "SIGN",
    "QEMU",
    "PACKAGING",
    "COMPLETE",
)

ERROR_PATTERN = re.compile(
    r"(^|[\s:])(?:fatal error|error:|undefined reference|"
    r"cannot find|no such file or directory|failed|failure)(?=$|[\s:])",
    re.IGNORECASE,
)

WARNING_PATTERN = re.compile(
    r"(^|[\s:])warning(?:\[[^\]]+\])?:",
    re.IGNORECASE,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_json_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")

    temporary.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    temporary.replace(path)


@dataclass
class BuildSession:
    build_id: str
    name: str
    toolchain: str | None
    source_id: str | None = None
    workspace_path: str | None = None
    status: str = "running"
    phase: str = "CONFIG"
    started_at: str = field(default_factory=_now)
    finished_at: str | None = None
    duration_seconds: float | None = None
    log_file: str = ""
    metadata_file: str = ""
    error_count: int = 0
    warning_count: int = 0
    last_message: str = ""
    publication_status: str = "not_requested"
    published_binary: str | None = None
    source_commit: str | None = None
    source_commit_full: str | None = None
    source_sha256: str | None = None
    patch_backup_id: str | None = None


class BuildLogMonitor:
    """Thread-safe log and status manager for independent build sessions."""

    def __init__(self, log_dir: Path | str | None = None):
        self.log_dir = Path(log_dir or LOG_DIR).expanduser().resolve()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._sessions: dict[str, BuildSession] = {}
        self._locks: dict[str, threading.RLock] = {}
        self._manager_lock = threading.RLock()
        self._load_existing_sessions()

    def _load_existing_sessions(self) -> None:
        """Restore persisted build history without touching running processes."""
        builds_dir = self.log_dir / "builds"
        if not builds_dir.is_dir():
            return

        for build_dir in builds_dir.iterdir():
            if (
                build_dir.is_symlink()
                or not build_dir.is_dir()
                or not re.fullmatch(r"[0-9a-f]{32}", build_dir.name)
            ):
                continue

            metadata_path = build_dir / "build.json"
            log_path = build_dir / "build.log"

            if (
                metadata_path.is_symlink()
                or log_path.is_symlink()
                or not metadata_path.is_file()
                or not log_path.is_file()
            ):
                continue

            try:
                data = json.loads(metadata_path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue

                if data.get("build_id") != build_dir.name:
                    continue
                if not isinstance(data.get("name"), str):
                    continue
                if data.get("status") not in {
                    "running", "success", "failed", "interrupted", "cancelled"
                }:
                    continue
                if data.get("phase") not in PHASES:
                    continue
                if data.get("toolchain") is not None and not isinstance(
                    data["toolchain"], str
                ):
                    continue
                if data.get("source_id") is not None and not isinstance(
                    data["source_id"], str
                ):
                    continue

                if data.get("workspace_path") is not None and not isinstance(
                    data["workspace_path"], str
                ):
                    continue

                source_commit = data.get("source_commit")

                if source_commit is not None and (
                    not isinstance(source_commit, str)
                    or re.fullmatch(
                        r"[0-9a-f]{8}", source_commit
                    ) is None
                    or not data.get("workspace_path")
                ):
                    continue

                source_commit_full = data.get(
                    "source_commit_full"
                )

                if source_commit_full is not None and (
                    not isinstance(source_commit_full, str)
                    or re.fullmatch(
                        r"(?:[0-9a-f]{40}|[0-9a-f]{64})",
                        source_commit_full,
                    ) is None
                    or source_commit != source_commit_full[:8]
                    or not data.get("workspace_path")
                ):
                    continue

                source_sha256 = data.get("source_sha256")

                if source_sha256 is not None and (
                    not isinstance(source_sha256, str)
                    or re.fullmatch(
                        r"[0-9a-f]{64}", source_sha256
                    ) is None
                    or not data.get("workspace_path")
                ):
                    continue

                patch_backup_id = data.get("patch_backup_id")

                if patch_backup_id is not None and (
                    not isinstance(patch_backup_id, str)
                    or re.fullmatch(
                        r"[0-9a-f]{64}", patch_backup_id
                    ) is None
                    or not data.get("workspace_path")
                    or not data.get("source_id")
                ):
                    continue

                publication_status = data.get(
                    "publication_status", "not_requested"
                )
                if publication_status not in {
                    "not_requested", "pending", "published", "failed"
                }:
                    continue

                published_binary = data.get("published_binary")
                if published_binary is not None and not isinstance(
                    published_binary, str
                ):
                    continue
                if publication_status != "published" and published_binary is not None:
                    continue
                if publication_status == "published" and not published_binary:
                    continue

                started_at = data.get("started_at")
                datetime.fromisoformat(started_at)

                session = BuildSession(
                    build_id=build_dir.name,
                    name=data["name"],
                    toolchain=data.get("toolchain"),
                    source_id=data.get("source_id"),
                    workspace_path=data.get("workspace_path"),
                    source_commit=source_commit,
                    source_commit_full=source_commit_full,
                    source_sha256=source_sha256,
                    patch_backup_id=patch_backup_id,
                    status=data["status"],
                    phase=data["phase"],
                    started_at=started_at,
                    finished_at=data.get("finished_at"),
                    duration_seconds=data.get("duration_seconds"),
                    log_file=str(log_path),
                    metadata_file=str(metadata_path),
                    error_count=max(0, int(data.get("error_count", 0))),
                    warning_count=max(0, int(data.get("warning_count", 0))),
                    last_message=str(data.get("last_message", "")),
                    publication_status=data.get(
                        "publication_status", "not_requested"
                    ),
                    published_binary=data.get("published_binary"),
                )

                if session.status == "running":
                    session.finished_at = _now()
                    finished = datetime.fromisoformat(session.finished_at)
                    started = datetime.fromisoformat(session.started_at)
                    session.duration_seconds = round(
                        max(0.0, (finished - started).total_seconds()), 3
                    )
                    session.status = "interrupted"
                    _atomic_json_write(metadata_path, asdict(session))

                if session.publication_status == "pending":
                    # No publication worker survives a process restart.
                    session.publication_status = "failed"
                    session.published_binary = None
                    _atomic_json_write(metadata_path, asdict(session))

                self._sessions[session.build_id] = session
                self._locks[session.build_id] = threading.RLock()

            except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
                continue

    def create_session(
        self,
        name: str,
        toolchain: str | None = None,
        source_id: str | None = None,
    ) -> dict:
        build_id = uuid.uuid4().hex
        build_dir = self.log_dir / "builds" / build_id
        build_dir.mkdir(parents=True, exist_ok=False)

        session = BuildSession(
            build_id=build_id,
            name=name,
            toolchain=toolchain,
            source_id=source_id,
            log_file=str(build_dir / "build.log"),
            metadata_file=str(build_dir / "build.json"),
        )

        with self._manager_lock:
            self._sessions[build_id] = session
            self._locks[build_id] = threading.RLock()

        self._save(session)
        self._append_raw(session, "Speedy OSCam Build - Build Monitor\n")
        self._append_raw(session, f"Build-ID: {build_id}\n")
        self._append_raw(session, f"Started: {session.started_at}\n")
        self._append_raw(session, f"Toolchain: {toolchain or 'not selected'}\n")
        self._append_raw(session, "-" * 64 + "\n")

        return self.get_session(build_id)

    def _get(self, build_id: str) -> BuildSession:
        with self._manager_lock:
            session = self._sessions.get(build_id)
            if session is None:
                raise KeyError(f"Unknown build ID: {build_id}")
            return session

    def _save(self, session: BuildSession) -> None:
        _atomic_json_write(
            Path(session.metadata_file),
            asdict(session),
        )

    def _append_raw(self, session: BuildSession, text: str) -> None:
        with Path(session.log_file).open("a", encoding="utf-8") as log:
            log.write(text)
            log.flush()

    def set_phase(self, build_id: str, phase: str) -> dict:
        normalized = phase.strip().upper()

        if normalized not in PHASES:
            raise ValueError(f"Unsupported build phase: {phase}")

        session = self._get(build_id)
        lock = self._locks[build_id]

        with lock:
            if session.status != "running":
                raise ValueError("Build session is no longer running.")

            session.phase = normalized
            self._append_raw(session, f"\n[PHASE] {normalized}\n")
            self._save(session)

        return self.get_session(build_id)

    def append_output(self, build_id: str, text: str) -> dict:
        if not isinstance(text, str):
            raise TypeError("Build output must be text.")

        session = self._get(build_id)
        lock = self._locks[build_id]

        with lock:
            if session.status != "running":
                raise ValueError("Build session is no longer running.")

            self._append_raw(session, text)

            for line in text.splitlines():
                session.last_message = line[-1000:]

                if ERROR_PATTERN.search(line):
                    session.error_count += 1
                elif WARNING_PATTERN.search(line):
                    session.warning_count += 1

                self._detect_phase(session, line)

            self._save(session)

        return self.get_session(build_id)

    @staticmethod
    def _detect_phase(session: BuildSession, line: str) -> None:
        text = line.lower()

        markers = (
            ("PACKAGING", ("creating archive", "packaging", "tar.gz")),
            ("QEMU", ("qemu", "smoke test")),
            ("SIGN", ("signing", "codesign")),
            ("UPX", ("upx", "compressing executable")),
            ("STRIP", ("stripping", "strip ")),
            ("LINK", ("linking", " -o oscam", "ld ")),
            ("BUILD", ("compiling", "building", "make -j")),
            ("CONFIG", ("configuring", "configuration")),
        )

        for phase, keywords in markers:
            if any(keyword in text for keyword in keywords):
                session.phase = phase
                return

    def finish(
        self,
        build_id: str,
        success: bool,
        message: str | None = None,
        *,
        cancelled: bool = False,
    ) -> dict:
        session = self._get(build_id)
        lock = self._locks[build_id]

        with lock:
            if session.status != "running":
                raise ValueError("Build session is already finished.")

            session.finished_at = _now()
            started = datetime.fromisoformat(session.started_at)
            finished = datetime.fromisoformat(session.finished_at)
            session.duration_seconds = round(
                (finished - started).total_seconds(),
                3,
            )

            if cancelled:
                session.status = "cancelled"
            else:
                session.status = (
                    "failed"
                    if not success or session.error_count
                    else "success"
                )
            session.phase = "COMPLETE" if session.status == "success" else session.phase

            if (
                session.status != "success"
                and session.publication_status == "pending"
            ):
                session.publication_status = "failed"
                session.published_binary = None

            if message:
                session.last_message = message
                self._append_raw(session, f"\n[RESULT] {message}\n")

            self._append_raw(
                session,
                f"\n[FINISHED] {session.status.upper()}\n",
            )
            self._save(session)

        return self.get_session(build_id)

    def assign_patch_backup(
        self,
        build_id: str,
        backup_id: str,
    ) -> dict:
        """Persist the original backup before patch publication."""

        if (
            not isinstance(backup_id, str)
            or re.fullmatch(
                r"[0-9a-f]{64}", backup_id
            ) is None
        ):
            raise ValueError("Invalid patch backup ID.")

        session = self._get(build_id)

        with self._locks[build_id]:
            if session.status != "running":
                raise ValueError("Build session is not running.")

            if not session.workspace_path or not session.source_id:
                raise ValueError("Build workspace is not prepared.")

            previous = session.patch_backup_id

            if previous is not None:
                if previous != backup_id:
                    raise ValueError(
                        "Different patch backup already assigned."
                    )
                return asdict(session)

            session.patch_backup_id = backup_id

            try:
                self._save(session)
            except BaseException:
                session.patch_backup_id = previous
                raise

            return asdict(session)

    def assign_workspace(
        self,
        build_id: str,
        workspace_path: str,
        *,
        source_commit: str | None = None,
        source_commit_full: str | None = None,
        source_sha256: str | None = None,
    ) -> dict:
        """Persist one prepared workspace for an active build session."""
        session = self._get(build_id)

        with self._locks[build_id]:
            if session.status != "running":
                raise ValueError("Build session is no longer running.")
            if session.workspace_path is not None:
                raise ValueError("Build workspace is already assigned.")
            if not session.source_id:
                raise ValueError("Build session has no source ID.")

            if source_commit is not None and (
                not isinstance(source_commit, str)
                or re.fullmatch(
                    r"[0-9a-f]{8}", source_commit
                ) is None
            ):
                raise ValueError("Invalid source commit.")

            if source_commit_full is not None and (
                not isinstance(source_commit_full, str)
                or re.fullmatch(
                    r"(?:[0-9a-f]{40}|[0-9a-f]{64})",
                    source_commit_full,
                ) is None
                or source_commit != source_commit_full[:8]
            ):
                raise ValueError("Invalid full source commit.")

            if source_sha256 is not None and (
                not isinstance(source_sha256, str)
                or re.fullmatch(
                    r"[0-9a-f]{64}", source_sha256
                ) is None
                or not isinstance(workspace_path, str)
                or not workspace_path
            ):
                raise ValueError("Invalid source SHA-256.")

            session.source_sha256 = source_sha256
            session.workspace_path = workspace_path
            session.source_commit_full = source_commit_full
            session.source_commit = source_commit
            try:
                self._save(session)
            except BaseException:
                session.workspace_path = None
                session.source_commit = None
                session.source_commit_full = None
                session.source_sha256 = None
                raise

        return self.get_session(build_id)


    def set_publication_status(
        self,
        build_id: str,
        status: str,
        *,
        published_binary: str | None = None,
    ) -> dict:
        """Persist publication state independently of build execution state."""
        if status not in {"pending", "published", "failed"}:
            raise ValueError("Ungültiger Veröffentlichungsstatus.")

        session = self._get(build_id)

        with self._locks[build_id]:
            if status == "pending":
                if session.status != "running":
                    raise ValueError(
                        "Veröffentlichung muss vor Buildabschluss vorgemerkt werden."
                    )
                if session.publication_status != "not_requested":
                    raise ValueError("Veröffentlichung bereits vorgemerkt.")
                if published_binary is not None:
                    raise ValueError("Noch keine Binärdatei veröffentlicht.")

            else:
                if session.status != "success":
                    raise ValueError(
                        "Veröffentlichungsabschluss nur nach erfolgreichem Build."
                    )
                if session.publication_status != "pending":
                    raise ValueError("Keine Veröffentlichung vorgemerkt.")

                if status == "published":
                    if (
                        not isinstance(published_binary, str)
                        or not published_binary
                    ):
                        raise ValueError("Veröffentlichter Dateiname fehlt.")
                elif published_binary is not None:
                    raise ValueError(
                        "Fehlgeschlagene Veröffentlichung ohne Binärdatei."
                    )

            previous_status = session.publication_status
            previous_binary = session.published_binary

            session.publication_status = status
            session.published_binary = published_binary

            try:
                self._save(session)
            except BaseException:
                session.publication_status = previous_status
                session.published_binary = previous_binary
                raise

        return self.get_session(build_id)

    def get_session(self, build_id: str) -> dict:
        session = self._get(build_id)
        with self._locks[build_id]:
            return asdict(session)

    def list_sessions(self) -> list[dict]:
        with self._manager_lock:
            ids = list(self._sessions)

        sessions = [self.get_session(build_id) for build_id in ids]
        return sorted(sessions, key=lambda item: item["started_at"], reverse=True)

    def read_log(self, build_id: str) -> str:
        session = self._get(build_id)
        with self._locks[build_id]:
            return Path(session.log_file).read_text(
                encoding="utf-8",
                errors="replace",
            )

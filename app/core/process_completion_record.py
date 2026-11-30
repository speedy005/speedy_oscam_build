"""Persistent diagnostic evidence of child completion.

All operations require the runtime instance lock.
Completion records never authorize recovery or signalling.
"""

import json
import os
import stat
from dataclasses import dataclass, asdict

from app.core.process_reservation import (
    MAX_RECORD_SIZE,
    ProcessReservationError,
    reservation_name,
    validate_record,
    read_record_at,
    open_root,
    unique_fields,
)
from app.core.process_registration import (
    ProcessRegistrationError,
    read_registration_at,
    validate_registration,
)


class CompletionRecordError(RuntimeError):
    """Completion evidence is invalid or unavailable."""


@dataclass(frozen=True)
class ProcessCompletionRecord:
    schema: int
    build_id: str
    token: str
    pid: int | None
    start_ticks: int | None
    status: str
    returncode: int | None
    descendants_verified: bool = False


def completion_name(build_id):
    reservation_name(build_id)
    return f".speedy-process-{build_id}.completed.json"


def validate_completion(record, reservation, registration):
    validate_record(reservation)

    if registration is not None:
        validate_registration(registration, reservation)

    if not isinstance(record, ProcessCompletionRecord):
        raise CompletionRecordError("Invalid completion record.")

    if (
        type(record.schema) is not int
        or record.schema != 1
        or record.build_id != reservation.build_id
        or record.token != reservation.token
        or record.descendants_verified is not False
        or record.status not in ("child_reaped", "unresolved")
    ):
        raise CompletionRecordError("Invalid completion fields.")

    if registration is None:
        if record.pid is not None or record.start_ticks is not None:
            raise CompletionRecordError("Unexpected process identity.")
    elif (
        type(record.pid) is not int
        or record.pid != registration.pid
        or type(record.start_ticks) is not int
        or record.start_ticks != registration.start_ticks
    ):
        raise CompletionRecordError("Process identity mismatch.")

    if record.status == "child_reaped":
        if (
            registration is None
            or type(record.returncode) is not int
            or not -64 <= record.returncode <= 255
        ):
            raise CompletionRecordError("Invalid child return code.")
    elif record.returncode is not None:
        raise CompletionRecordError("Unconfirmed child return code.")

    return record


def read_completion_at(directory, reservation, registration):
    name = completion_name(reservation.build_id)

    try:
        fd = os.open(
            name,
            os.O_RDONLY | os.O_NOFOLLOW
            | os.O_NONBLOCK | os.O_CLOEXEC,
            dir_fd=directory,
        )
    except FileNotFoundError:
        return None

    try:
        info = os.fstat(fd)

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or not 0 < info.st_size <= MAX_RECORD_SIZE
        ):
            raise CompletionRecordError("Unsafe completion file.")

        content = bytearray()

        while len(content) <= MAX_RECORD_SIZE:
            chunk = os.read(
                fd, MAX_RECORD_SIZE + 1 - len(content)
            )
            if not chunk:
                break
            content.extend(chunk)

        current = os.stat(
            name, dir_fd=directory, follow_symlinks=False
        )

        fields = (
            "st_dev", "st_ino", "st_nlink", "st_uid",
            "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns",
        )

        if (
            len(content) != info.st_size
            or len(content) > MAX_RECORD_SIZE
            or any(
                getattr(current, field) != getattr(info, field)
                for field in fields
            )
        ):
            raise CompletionRecordError("Completion file changed.")

        try:
            data = json.loads(
                content.decode("utf-8"),
                object_pairs_hook=unique_fields,
            )
            record = ProcessCompletionRecord(**data)
        except (ValueError, TypeError, ProcessReservationError) as exc:
            raise CompletionRecordError(
                "Invalid completion content."
            ) from exc

        return validate_completion(
            record, reservation, registration
        )

    finally:
        os.close(fd)


def load_completion(root, build_id):
    try:
        name = completion_name(build_id)
        directory = open_root(root)

        try:
            reservation = read_record_at(directory, build_id)

            if reservation is None:
                for candidate in (
                    name,
                    f".speedy-process-{build_id}.registered.json",
                ):
                    try:
                        os.stat(
                            candidate,
                            dir_fd=directory,
                            follow_symlinks=False,
                        )
                    except FileNotFoundError:
                        continue

                    raise CompletionRecordError(
                        "Process evidence without reservation."
                    )

                return None

            registration = read_registration_at(
                directory, reservation
            )

            return read_completion_at(
                directory, reservation, registration
            )

        finally:
            os.close(directory)

    except (
        OSError, ProcessReservationError, ProcessRegistrationError
    ) as exc:
        raise CompletionRecordError(
            "Completion evidence unavailable."
        ) from exc


def persist_completion(
    root, reservation, registration, *,
    status, returncode=None,
):
    """Write immutable diagnostic completion evidence."""

    try:
        validate_record(reservation)

        if registration is not None:
            validate_registration(registration, reservation)

        record = validate_completion(
            ProcessCompletionRecord(
                schema=1,
                build_id=reservation.build_id,
                token=reservation.token,
                pid=(
                    registration.pid
                    if registration is not None else None
                ),
                start_ticks=(
                    registration.start_ticks
                    if registration is not None else None
                ),
                status=status,
                returncode=returncode,
            ),
            reservation,
            registration,
        )

        directory = open_root(root)

        try:
            def verify_identity():
                if read_record_at(
                    directory, reservation.build_id
                ) != reservation:
                    raise CompletionRecordError(
                        "Persistent reservation mismatch."
                    )

                if read_registration_at(
                    directory, reservation
                ) != registration:
                    raise CompletionRecordError(
                        "Persistent registration mismatch."
                    )

            verify_identity()

            content = (
                json.dumps(
                    asdict(record),
                    sort_keys=True,
                    separators=(",", ":"),
                ) + "\n"
            ).encode("utf-8")

            fd = os.open(
                completion_name(record.build_id),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL
                | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
                dir_fd=directory,
            )

            try:
                remaining = memoryview(content)

                while remaining:
                    written = os.write(fd, remaining)

                    if written <= 0:
                        raise OSError("Incomplete completion write.")

                    remaining = remaining[written:]

                os.fsync(fd)

            finally:
                os.close(fd)

            os.fsync(directory)
            verify_identity()

            if read_completion_at(
                directory, reservation, registration
            ) != record:
                raise CompletionRecordError(
                    "Completion verification failed."
                )

            return record

        finally:
            os.close(directory)

    except (
        OSError, ProcessReservationError, ProcessRegistrationError
    ) as exc:
        raise CompletionRecordError(
            "Completion persistence failed."
        ) from exc

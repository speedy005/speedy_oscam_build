"""Persistent build launch reservations.

Callers must hold the protected runtime instance lock.
A reservation never authorizes process termination.
"""

import json
import os
import re
import stat
import secrets
from dataclasses import dataclass, asdict

from app.core.process_identity import (
    read_process_identity,
    normalize_boot_id,
)


MAX_RECORD_SIZE = 4096


class ProcessReservationError(RuntimeError):
    """Build launch reservation is unsafe or unavailable."""


@dataclass(frozen=True)
class ProcessReservation:
    schema: int
    build_id: str
    token: str
    boot_id: str
    pid_namespace: str
    owner_pid: int
    owner_start_ticks: int
    status: str


def reservation_name(build_id):
    if not isinstance(build_id, str) or not re.fullmatch(
        r"[0-9a-f]{32}", build_id
    ):
        raise ProcessReservationError(
            "Invalid build ID."
        )

    return f".speedy-process-{build_id}.json"


def validate_record(record):
    if not isinstance(record, ProcessReservation):
        raise ProcessReservationError(
            "Invalid reservation record."
        )

    reservation_name(record.build_id)

    if (
        type(record.schema) is not int
        or record.schema != 1
        or record.status != "reserved"
        or not isinstance(record.token, str)
        or not re.fullmatch(r"[0-9a-f]{64}", record.token)
        or type(record.owner_pid) is not int
        or not 1 <= record.owner_pid <= 2147483647
        or type(record.owner_start_ticks) is not int
        or record.owner_start_ticks < 0
        or not isinstance(record.pid_namespace, str)
        or not re.fullmatch(
            r"pid:\[[1-9][0-9]*\]",
            record.pid_namespace,
        )
    ):
        raise ProcessReservationError(
            "Invalid reservation fields."
        )

    try:
        normalized = normalize_boot_id(record.boot_id)
    except ValueError as exc:
        raise ProcessReservationError(
            "Invalid reservation boot ID."
        ) from exc

    if normalized != record.boot_id:
        raise ProcessReservationError(
            "Noncanonical boot ID."
        )

    return record


def make_reservation(build_id):
    reservation_name(build_id)

    owner = read_process_identity(os.getpid())

    if owner.terminated:
        raise ProcessReservationError(
            "Runtime owner is terminated."
        )

    return validate_record(
        ProcessReservation(
            schema=1,
            build_id=build_id,
            token=secrets.token_hex(32),
            boot_id=owner.boot_id,
            pid_namespace=owner.pid_namespace,
            owner_pid=owner.pid,
            owner_start_ticks=owner.start_ticks,
            status="reserved",
        )
    )


def open_root(root):
    return os.open(
        root,
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
    )


def unique_fields(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise ProcessReservationError(
                "Duplicate reservation field."
            )

        result[key] = value

    return result


def read_record_at(directory, build_id):
    name = reservation_name(build_id)

    try:
        descriptor = os.open(
            name,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )
    except FileNotFoundError:
        return None

    try:
        info = os.fstat(descriptor)

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or not 0 < info.st_size <= MAX_RECORD_SIZE
        ):
            raise ProcessReservationError(
                "Unsafe reservation file."
            )

        content = bytearray()

        while len(content) <= MAX_RECORD_SIZE:
            chunk = os.read(
                descriptor,
                MAX_RECORD_SIZE + 1 - len(content),
            )

            if not chunk:
                break

            content.extend(chunk)

        if len(content) > MAX_RECORD_SIZE:
            raise ProcessReservationError(
                "Reservation file too large."
            )

        current = os.stat(
            name,
            dir_fd=directory,
            follow_symlinks=False,
        )

        if (
            current.st_dev != info.st_dev
            or current.st_ino != info.st_ino
            or current.st_nlink != 1
            or current.st_size != info.st_size
            or current.st_mtime_ns != info.st_mtime_ns
            or current.st_ctime_ns != info.st_ctime_ns
        ):
            raise ProcessReservationError(
                "Reservation file changed."
            )

        try:
            data = json.loads(
                content.decode("utf-8"),
                object_pairs_hook=unique_fields,
            )

            record = validate_record(
                ProcessReservation(**data)
            )
        except (ValueError, TypeError) as exc:
            raise ProcessReservationError(
                "Invalid reservation content."
            ) from exc

        if record.build_id != build_id:
            raise ProcessReservationError(
                "Reservation build ID mismatch."
            )

        return record

    finally:
        os.close(descriptor)


def load_reservation(root, build_id):
    reservation_name(build_id)

    try:
        directory = open_root(root)

        try:
            return read_record_at(directory, build_id)
        finally:
            os.close(directory)

    except OSError as exc:
        raise ProcessReservationError(
            "Reservation unavailable."
        ) from exc


def reserve_process_start(root, build_id):
    """Persist a launch intent before any subprocess starts."""

    record = make_reservation(build_id)
    name = reservation_name(build_id)

    content = (
        json.dumps(
            asdict(record),
            sort_keys=True,
            separators=(",", ":"),
        ) + "\n"
    ).encode("utf-8")

    try:
        directory = open_root(root)

        try:
            descriptor = os.open(
                name,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
                0o600,
                dir_fd=directory,
            )

            try:
                remaining = memoryview(content)

                while remaining:
                    written = os.write(
                        descriptor, remaining
                    )

                    if written <= 0:
                        raise OSError(
                            "Incomplete reservation write."
                        )

                    remaining = remaining[written:]

                os.fsync(descriptor)

            finally:
                os.close(descriptor)

            os.fsync(directory)

            if read_record_at(
                directory, build_id
            ) != record:
                raise ProcessReservationError(
                    "Reservation verification failed."
                )

            return record

        finally:
            os.close(directory)

    except OSError as exc:
        # Never remove an uncertain reservation automatically.
        raise ProcessReservationError(
            "Process start reservation failed."
        ) from exc

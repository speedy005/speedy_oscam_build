"""Persistent registration of reserved build processes.

All operations require the runtime instance lock.
Registration is diagnostic evidence, not permission
to terminate a process or clear runtime recovery.
"""

import json
import os
import stat
from dataclasses import dataclass, asdict

from app.core.process_identity import (
    ProcessIdentity,
    read_process_identity,
    validate_pid,
)

from app.core.process_reservation import (
    ProcessReservationError,
    MAX_RECORD_SIZE,
    reservation_name,
    validate_record,
    read_record_at,
    open_root,
    unique_fields,
)


class ProcessRegistrationError(RuntimeError):
    """Process registration is unsafe or unavailable."""


@dataclass(frozen=True)
class ProcessRegistration:
    schema: int
    build_id: str
    token: str
    pid: int
    process_group: int
    session_id: int
    start_ticks: int
    boot_id: str
    pid_namespace: str
    status: str


def registration_name(build_id):
    reservation_name(build_id)
    return f".speedy-process-{build_id}.registered.json"


def validate_registration(record, reservation):
    validate_record(reservation)

    if not isinstance(record, ProcessRegistration):
        raise ProcessRegistrationError(
            "Invalid registration record."
        )

    if (
        type(record.schema) is not int
        or record.schema != 1
        or record.status != "registered"
        or record.build_id != reservation.build_id
        or record.token != reservation.token
        or record.boot_id != reservation.boot_id
        or record.pid_namespace != reservation.pid_namespace
        or type(record.pid) is not int
        or not 1 <= record.pid <= 2147483647
        or type(record.process_group) is not int
        or type(record.session_id) is not int
        or record.pid != record.process_group
        or record.pid != record.session_id
        or record.pid == reservation.owner_pid
        or type(record.start_ticks) is not int
        or record.start_ticks < reservation.owner_start_ticks
    ):
        raise ProcessRegistrationError(
            "Invalid registration fields."
        )

    return record


def make_registration(reservation, pid):
    validate_record(reservation)
    validate_pid(pid)

    owner = read_process_identity(os.getpid())

    if (
        owner.terminated
        or owner.pid != reservation.owner_pid
        or owner.start_ticks != reservation.owner_start_ticks
        or owner.boot_id != reservation.boot_id
        or owner.pid_namespace != reservation.pid_namespace
    ):
        raise ProcessRegistrationError(
            "Reservation owner mismatch."
        )

    process = read_process_identity(pid)

    if (
        not isinstance(process, ProcessIdentity)
        or process.pid != pid
        or process.terminated
        or not process.session_leader
        or process.parent_pid != owner.pid
    ):
        raise ProcessRegistrationError(
            "Process is not an active owned session leader."
        )

    return validate_registration(
        ProcessRegistration(
            schema=1,
            build_id=reservation.build_id,
            token=reservation.token,
            pid=process.pid,
            process_group=process.process_group,
            session_id=process.session_id,
            start_ticks=process.start_ticks,
            boot_id=process.boot_id,
            pid_namespace=process.pid_namespace,
            status="registered",
        ),
        reservation,
    )


def read_registration_at(directory, reservation):
    validate_record(reservation)

    name = registration_name(
        reservation.build_id
    )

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
            raise ProcessRegistrationError(
                "Unsafe registration file."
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
            raise ProcessRegistrationError(
                "Registration file too large."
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
            raise ProcessRegistrationError(
                "Registration file changed."
            )

        try:
            data = json.loads(
                content.decode("utf-8"),
                object_pairs_hook=unique_fields,
            )

            return validate_registration(
                ProcessRegistration(**data),
                reservation,
            )

        except (
            ValueError,
            TypeError,
            ProcessReservationError,
        ) as exc:
            raise ProcessRegistrationError(
                "Invalid registration content."
            ) from exc

    finally:
        os.close(descriptor)


def load_registration(root, build_id):
    try:
        directory = open_root(root)

        try:
            reservation = read_record_at(
                directory, build_id
            )

            if reservation is None:
                try:
                    os.stat(
                        registration_name(build_id),
                        dir_fd=directory,
                        follow_symlinks=False,
                    )
                except FileNotFoundError:
                    return None

                raise ProcessRegistrationError(
                    "Registration without reservation."
                )

            return read_registration_at(
                directory, reservation
            )

        finally:
            os.close(directory)

    except (OSError, ProcessReservationError) as exc:
        raise ProcessRegistrationError(
            "Registration unavailable."
        ) from exc


def register_started_process(root, reservation, pid):
    """Persist process identity without replacing launch intent."""

    try:
        validate_record(reservation)
        directory = open_root(root)

        try:
            if read_record_at(
                directory,
                reservation.build_id,
            ) != reservation:
                raise ProcessRegistrationError(
                    "Persistent reservation mismatch."
                )

            record = make_registration(
                reservation, pid
            )

            name = registration_name(
                record.build_id
            )

            content = (
                json.dumps(
                    asdict(record),
                    sort_keys=True,
                    separators=(",", ":"),
                ) + "\n"
            ).encode("utf-8")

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
                            "Incomplete registration write."
                        )

                    remaining = remaining[written:]

                os.fsync(descriptor)

            finally:
                os.close(descriptor)

            os.fsync(directory)

            if read_record_at(
                directory,
                reservation.build_id,
            ) != reservation:
                raise ProcessRegistrationError(
                    "Reservation changed."
                )

            if read_registration_at(
                directory, reservation
            ) != record:
                raise ProcessRegistrationError(
                    "Registration verification failed."
                )

            return record

        finally:
            os.close(directory)

    except (
        OSError,
        ValueError,
        ProcessReservationError,
    ) as exc:
        raise ProcessRegistrationError(
            "Process registration failed."
        ) from exc

"""Dedicated subprocess entry point for build supervision."""

import argparse
import json
import os
import subprocess
import sys

from app.core.process_supervisor import supervise_build


def write_report(fd, report):
    payload = (
        json.dumps(
            report,
            separators=(",", ":"),
            allow_nan=False,
        ) + "\n"
    ).encode("utf-8")

    remaining = memoryview(payload)

    while remaining:
        written = os.write(fd, remaining)

        if written <= 0:
            raise RuntimeError("Incomplete supervisor report.")

        remaining = remaining[written:]


def run_supervisor(command, *, report_fd):
    if type(report_fd) is not int or report_fd < 3:
        raise ValueError("Invalid supervisor report descriptor.")

    os.fstat(report_fd)
    os.set_inheritable(report_fd, False)

    try:
        if (
            not isinstance(command, (list, tuple))
            or not command
            or any(
                not isinstance(item, str)
                or "\x00" in item
                for item in command
            )
            or not command[0]
        ):
            raise ValueError("Invalid supervisor command.")

        def execute():
            with subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                close_fds=True,
                shell=False,
            ) as child:
                return child.wait()

        result = supervise_build(
            supervisor_pid=os.getpid(),
            execute=execute,
        )

        write_report(report_fd, {
            "version": 1,
            "status": "completed",
            "supervisor_pid": os.getpid(),
            "returncode": result.returncode,
            "reaped_children": result.reaped_children,
            "no_children_remaining": (
                result.no_children_remaining
            ),
        })

        return 0

    except Exception as exc:
        try:
            write_report(report_fd, {
                "version": 1,
                "status": "unresolved",
                "supervisor_pid": os.getpid(),
                "no_children_remaining": False,
                "error_type": type(exc).__name__,
            })
        except Exception:
            pass

        return 1

    finally:
        os.close(report_fd)


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--report-fd",
        required=True,
        type=int,
    )

    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
    )

    arguments = parser.parse_args()
    command = arguments.command

    if command and command[0] == "--":
        command = command[1:]

    if not command:
        parser.error("Build command required.")

    return run_supervisor(
        command,
        report_fd=arguments.report_fd,
    )


if __name__ == "__main__":
    sys.exit(main())

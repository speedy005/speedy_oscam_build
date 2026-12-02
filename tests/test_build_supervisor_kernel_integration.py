"""Isolated Linux supervisor kernel integration tests."""

import json
import subprocess
import sys
import textwrap

import pytest

from app.core.process_subreaper import read_subreaper_state


def run_isolated(source):
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(source)],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )

    return json.loads(result.stdout)


def test_isolated_subreaper_activation():
    before = read_subreaper_state()

    result = run_isolated("""
        import json
        import os

        from app.core.process_subreaper import (
            activate_supervisor_subreaper,
            read_subreaper_state,
        )

        activated = activate_supervisor_subreaper(
            supervisor_pid=os.getpid()
        )

        print(json.dumps({
            "activated": activated,
            "verified": read_subreaper_state(),
        }))
    """)

    assert result == {
        "activated": True,
        "verified": True,
    }

    assert read_subreaper_state() is before


def test_isolated_empty_supervisor():
    result = run_isolated("""
        import json
        import os

        from app.core.process_subreaper import (
            activate_supervisor_subreaper,
        )
        from app.core.process_supervisor_completion import (
            await_supervisor_children,
        )

        activate_supervisor_subreaper(
            supervisor_pid=os.getpid()
        )

        result = await_supervisor_children(
            supervisor_pid=os.getpid(),
            timeout_seconds=2.0,
        )

        print(json.dumps({
            "empty": result.no_children_remaining,
            "children": result.reaped_children,
        }))
    """)

    assert result == {
        "empty": True,
        "children": [],
    }


@pytest.mark.parametrize("exitcode", [0, 7, 23])
def test_adopted_descendant_collected(exitcode):
    result = run_isolated(f"""
        import json
        import os

        from app.core.process_subreaper import (
            activate_supervisor_subreaper,
        )
        from app.core.process_supervisor_completion import (
            await_supervisor_children,
        )

        activate_supervisor_subreaper(
            supervisor_pid=os.getpid()
        )

        read_fd, write_fd = os.pipe()

        leader = os.fork()

        if leader == 0:
            os.close(read_fd)

            descendant = os.fork()

            if descendant == 0:
                os.close(write_fd)
                os.setsid()
                os._exit({exitcode})

            os.write(
                write_fd,
                str(descendant).encode("ascii")
            )

            os.close(write_fd)
            os._exit(0)

        os.close(write_fd)

        try:
            descendant = int(os.read(read_fd, 64))
        finally:
            os.close(read_fd)

        pid, status = os.waitpid(leader, 0)

        assert pid == leader
        assert os.waitstatus_to_exitcode(status) == 0

        result = await_supervisor_children(
            supervisor_pid=os.getpid(),
            timeout_seconds=5.0,
        )

        print(json.dumps({{
            "descendant": descendant,
            "children": result.reaped_children,
            "empty": result.no_children_remaining,
        }}))
    """)

    assert result["empty"] is True
    assert result["children"] == [
        [result["descendant"], exitcode]
    ]

"""Standalone informational release metadata worker."""

import json
import sys

from app.services.speedy_update_parent_guard import (
    arm_parent_guard,
)


def main():
    if len(sys.argv) != 5:
        return 64

    parent, enabled, timeout, native = sys.argv[1:]

    if (
        not parent.isascii()
        or not parent.isdecimal()
        or len(parent) > 10
    ):
        return 64

    if enabled != "1" or native not in ("0", "1"):
        return 64

    if (
        not timeout.isascii()
        or not timeout.isdecimal()
        or len(timeout) > 4096
    ):
        return 64

    try:
        arm_parent_guard(int(parent))
    except (ValueError, RuntimeError, OSError):
        return 65

    # Load network-related modules only after the
    # kernel parent-death guard is active.
    from app.services.nitro_check_policy import (
        NitroCheckPolicy,
    )
    from app.services.speedy_update_check import (
        check_speedy_update,
    )

    policy = NitroCheckPolicy(
        True,
        int(timeout),
        native == "1",
    )

    result = check_speedy_update(policy=policy)

    print(
        json.dumps(
            result,
            ensure_ascii=True,
            allow_nan=False,
        ),
        flush=True,
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

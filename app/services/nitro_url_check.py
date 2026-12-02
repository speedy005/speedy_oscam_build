"""Read-only Nitro URL checks using validated download targets.

The injected probe must perform a bounded HTTPS request
against the validated target, without redirects or body
downloads. It returns an HTTP status integer.

This module does not authorize downloads, installation,
repository modification or authentication.
"""

from dataclasses import dataclass

from app.services.download_engine.network import (
    prepare_download_target,
)
from app.services.nitro_check_policy import (
    NitroCheckPolicy,
)


@dataclass(frozen=True, slots=True)
class NitroURLCheckResult:
    status: str
    attempted: bool
    http_status: int | None = None
    read_only: bool = True
    download_authorized: bool = False

    @property
    def reachable(self):
        return self.status == "reachable"

    @property
    def permits_original_precheck(self):
        return self.status in (
            "disabled",
            "skipped-at-sign",
            "reachable",
            "authentication-required",
        )


def check_nitro_url(
    url,
    *,
    policy,
    resolver,
    probe,
):
    """Evaluate one URL without modifying persistent state."""

    if type(policy) is not NitroCheckPolicy:
        raise ValueError("Invalid Nitro check policy")

    if not callable(resolver):
        raise ValueError("Invalid resolver")

    if not callable(probe):
        raise ValueError("Invalid URL probe")

    decision = policy.url_check_decision(url)

    if decision != "eligible":
        return NitroURLCheckResult(
            status=decision,
            attempted=False,
        )

    try:
        target = prepare_download_target(
            url,
            resolver=resolver,
            allow_http=False,
        )

    except Exception:
        return NitroURLCheckResult(
            status="target-rejected",
            attempted=False,
        )

    try:
        status = probe(
            target,
            timeout=policy.url_check_timeout,
        )

        classification = policy.classify_http_status(
            status
        )

    except TimeoutError:
        return NitroURLCheckResult(
            status="timed-out",
            attempted=True,
        )

    except Exception:
        return NitroURLCheckResult(
            status="check-failed",
            attempted=True,
        )

    return NitroURLCheckResult(
        status=classification,
        attempted=True,
        http_status=status,
    )

"""Bounded repository URL prechecks without checkout authority."""

from pathlib import Path

from app.api.schemas.source import SourceType
from app.services.nitro_check_policy import NitroCheckPolicy
from app.services.nitro_preferences import NitroPreferenceSnapshot
from app.services.nitro_url_persistent import (
    run_persistent_url_check,
)
from app.services.source_manager.checkout import (
    SourceCheckoutError,
    validate_git_url,
    validate_svn_url,
)


def require_repository_url_result(result):
    """Accept only explicit, internally consistent precheck outcomes."""

    status = result.status
    attempted = result.attempted
    http_status = result.http_status

    if (
        result.read_only is not True
        or result.download_authorized is not False
        or type(attempted) is not bool
    ):
        raise SourceCheckoutError(
            "Invalid repository URL check authority."
        )

    if (
        status == "disabled"
        and attempted is False
        and http_status is None
    ):
        return result

    if (
        status == "reachable"
        and attempted is True
        and type(http_status) is int
        and 200 <= http_status <= 299
    ):
        return result

    if (
        status == "authentication-required"
        and attempted is True
        and type(http_status) is int
        and http_status == 401
    ):
        return result

    raise SourceCheckoutError(
        "Repository URL precheck did not confirm reachability."
    )


def precheck_registered_repository(
    source,
    *,
    preferences,
    process_root,
    workdir,
    admission_lock,
    abort_requested=None,
):
    """Check a registered remote URL using a fixed preference snapshot.

    The caller owns repository-operation admission and lifecycle
    coordination. This function never performs a checkout, fetch,
    revision change or registry mutation.
    """

    if source.source_type == SourceType.LOCAL:
        raise SourceCheckoutError(
            "Local sources do not require a repository URL check."
        )

    if source.source_type == SourceType.GIT:
        url = validate_git_url(source.url)
    elif source.source_type == SourceType.SVN:
        url = validate_svn_url(source.url)
    else:
        raise SourceCheckoutError(
            "Unsupported repository source type."
        )

    # Existing installations without Nitro preferences retain
    # their previous repository behaviour.
    if preferences is None:
        return None

    if type(preferences) is not NitroPreferenceSnapshot:
        raise SourceCheckoutError(
            "Invalid Nitro repository preferences."
        )

    policy = NitroCheckPolicy.from_general(
        preferences.general_values()
    )

    result = run_persistent_url_check(
        url,
        policy=policy,
        process_root=Path(process_root),
        workdir=Path(workdir),
        admission_lock=admission_lock,
        abort_requested=abort_requested,
    )

    return require_repository_url_result(result)

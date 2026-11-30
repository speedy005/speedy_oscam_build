"""Local update check coordination without production network access."""

from dataclasses import dataclass
from threading import Lock

from updater.release_identity import (
    ReleaseIdentity,
    ReleaseUpdateDecision,
    compare_release_identities,
    validate_release_identity,
)


DEFAULT_CHECK_INTERVAL = 86400
MIN_CHECK_INTERVAL = 3600
MAX_CHECK_INTERVAL = 604800


class UpdateCheckError(ValueError):
    """Invalid update check configuration."""


@dataclass(frozen=True)
class UpdateCheckSettings:
    automatic_enabled: bool = True
    interval_seconds: int = DEFAULT_CHECK_INTERVAL
    channel: str = "stable"


@dataclass(frozen=True)
class UpdateCheckResult:
    trigger: str
    status: str
    checked_at: int | None = None
    decision: ReleaseUpdateDecision | None = None
    error_code: str | None = None
    simulated: bool = True
    release_authentication_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def validate_check_settings(settings):
    if not isinstance(settings, UpdateCheckSettings):
        raise UpdateCheckError(
            "Update check settings required."
        )

    if type(settings.automatic_enabled) is not bool:
        raise UpdateCheckError(
            "Invalid automatic check setting."
        )

    if (
        type(settings.interval_seconds) is not int
        or not MIN_CHECK_INTERVAL
        <= settings.interval_seconds
        <= MAX_CHECK_INTERVAL
    ):
        raise UpdateCheckError(
            "Invalid update check interval."
        )

    if settings.channel not in ("stable", "preview"):
        raise UpdateCheckError(
            "Invalid update check channel."
        )

    return settings


def _validate_timestamp(value):
    if (
        type(value) is not int
        or not 0 <= value <= 253402300799
    ):
        raise UpdateCheckError(
            "Invalid update check timestamp."
        )


class UpdateCheckController:
    """Coordinate simulated release checks in one process."""

    def __init__(
        self,
        settings=None,
        *,
        last_attempt=None,
        last_success=None,
    ):
        for value in (last_attempt, last_success):
            if value is not None:
                _validate_timestamp(value)

        if last_success is not None and (
            last_attempt is None
            or last_success > last_attempt
        ):
            raise UpdateCheckError(
                "Invalid initial check history."
            )

        if settings is None:
            settings = UpdateCheckSettings()

        self._settings = validate_check_settings(
            settings
        )

        self._lock = Lock()
        self._last_attempt = last_attempt
        self._last_success = last_success

    @property
    def settings(self):
        return self._settings

    @property
    def last_attempt(self):
        return self._last_attempt

    @property
    def last_success(self):
        return self._last_success

    def check(
        self,
        installed,
        *,
        trigger,
        now,
        simulated_provider,
        simulate=False,
    ):
        if simulate is not True:
            raise UpdateCheckError(
                "Production update checking unavailable."
            )

        if trigger not in ("startup", "manual"):
            raise UpdateCheckError(
                "Invalid update check trigger."
            )

        _validate_timestamp(now)

        validate_release_identity(installed)

        if not callable(simulated_provider):
            raise UpdateCheckError(
                "Simulated release provider required."
            )

        if not self._lock.acquire(blocking=False):
            return UpdateCheckResult(
                trigger=trigger,
                status="check_in_progress",
            )

        try:
            return self._check_locked(
                installed,
                trigger=trigger,
                now=now,
                provider=simulated_provider,
            )

        finally:
            self._lock.release()

    def check_authenticated(
        self,
        installed,
        *,
        trigger,
        now,
    ):
        """Check authenticated release metadata only."""

        from dataclasses import replace

        if trigger not in ("startup", "manual"):
            raise UpdateCheckError(
                "Invalid update check trigger."
            )

        _validate_timestamp(now)
        validate_release_identity(installed)

        if not self._lock.acquire(blocking=False):
            return UpdateCheckResult(
                trigger=trigger,
                status="check_in_progress",
                simulated=False,
            )

        try:
            authenticated = False

            def provider():
                nonlocal authenticated

                identity = (
                    fetch_authenticated_release_identity()
                )

                validate_release_identity(identity)
                authenticated = True

                return identity

            result = self._check_locked(
                installed,
                trigger=trigger,
                now=now,
                provider=provider,
            )

            verified = (
                authenticated
                and result.decision is not None
            )

            return replace(
                result,
                simulated=False,
                release_authentication_verified=verified,
                network_performed=authenticated,
                download_performed=authenticated,
                update_authorized=False,
                update_performed=False,
                production_authorized=False,
            )

        finally:
            self._lock.release()

    def _check_locked(
        self,
        installed,
        *,
        trigger,
        now,
        provider,
    ):
        if (
            trigger == "startup"
            and not self.settings.automatic_enabled
        ):
            return UpdateCheckResult(
                trigger=trigger,
                status="automatic_check_disabled",
            )

        if (
            self._last_attempt is not None
            and now < self._last_attempt
        ):
            return UpdateCheckResult(
                trigger=trigger,
                status="clock_regression",
                error_code="timestamp_moved_backwards",
            )

        if (
            trigger == "startup"
            and self._last_attempt is not None
            and now - self._last_attempt
            < self.settings.interval_seconds
        ):
            return UpdateCheckResult(
                trigger=trigger,
                status="check_not_due",
            )

        self._last_attempt = now

        try:
            available = provider()

        except Exception:
            return UpdateCheckResult(
                trigger=trigger,
                status="check_failed",
                checked_at=now,
                error_code="release_provider_failed",
            )

        try:
            if not isinstance(
                available, ReleaseIdentity
            ):
                raise UpdateCheckError(
                    "Invalid provider response."
                )

            decision = compare_release_identities(
                installed,
                available,
                channel=self.settings.channel,
            )

        except (ValueError, TypeError):
            return UpdateCheckResult(
                trigger=trigger,
                status="check_failed",
                checked_at=now,
                error_code="invalid_release_identity",
            )

        self._last_success = now

        return UpdateCheckResult(
            trigger=trigger,
            status=decision.status,
            checked_at=now,
            decision=decision,
        )


def fetch_authenticated_release_identity():
    """Fetch authenticated stable release metadata.

    No archive download, installation or update execution.
    Production trust must be provisioned independently.
    """

    from installer.release_trust import production_trust
    from installer.github_release import (
        METADATA_NAME,
        parse_github_release,
        parse_published_metadata,
    )
    from installer.github_download import (
        download_latest_release,
        download_release_asset,
    )
    from installer.signed_release import (
        parse_signature_asset,
        download_signature,
    )
    from installer.release_authentication import (
        authenticate_metadata,
    )

    try:
        # Trust must be established before network access.
        trust = production_trust()

        response = download_latest_release()

        release = parse_github_release(
            response.content
        )

        signature_asset = parse_signature_asset(
            response.content,
            release,
        )

        assets = {
            asset.name: asset
            for asset in release.assets
        }

        signature = download_signature(
            signature_asset,
            release.version,
        )

        metadata_response = download_release_asset(
            assets[METADATA_NAME],
            release.version,
        )

        authenticated = authenticate_metadata(
            metadata_response.content,
            signature.content,
            trust.public_key,
            trusted_fingerprint=trust.fingerprint,
        )

        metadata = parse_published_metadata(
            authenticated.content,
            release,
        )

        identity = ReleaseIdentity(
            version=release.version,
            tag=release.tag,
            commit_sha=metadata.commit,
            manifest_sha256=(
                metadata.expectation.manifest_sha256
            ),
            repository=metadata.repository,
        )

        return validate_release_identity(identity)

    except Exception as exc:
        raise UpdateCheckError(
            "Authenticated release lookup failed."
        ) from exc

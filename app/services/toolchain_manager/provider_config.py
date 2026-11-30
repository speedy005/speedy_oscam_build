"""Independent toolchain download providers."""

from app.services.download_engine.providers import (
    ProviderPolicy,
)


PROVIDER_POLICIES = (
    ProviderPolicy(
        provider="simplebuild",
        initial_hosts=("simplebuild.dedyn.io",),
        redirect_hosts=(),
    ),
    ProviderPolicy(
        provider="streamboard",
        initial_hosts=("files.streamboard.tv",),
        redirect_hosts=(),
    ),
    ProviderPolicy(
        provider="bootlin",
        initial_hosts=("toolchains.bootlin.com",),
        redirect_hosts=(),
    ),
    ProviderPolicy(
        provider="speedy005",
        initial_hosts=("github.com",),
        redirect_hosts=(
            "release-assets.githubusercontent.com",
            "objects.githubusercontent.com",
        ),
    ),
)

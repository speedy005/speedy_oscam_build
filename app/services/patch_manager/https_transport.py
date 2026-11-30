"""Compatibility alias for the shared HTTPS transport."""

import sys

from app.services.download_engine import (
    https_transport as _shared_transport,
)

sys.modules[__name__] = _shared_transport

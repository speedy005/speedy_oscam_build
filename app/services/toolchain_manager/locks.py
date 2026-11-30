"""Shared synchronization for toolchain installation and removal."""

import threading

TOOLCHAIN_OPERATION_LOCK = threading.Lock()

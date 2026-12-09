# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""FaultSmith fault-injection research toolkit."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__: str = version(__name__)
except PackageNotFoundError:  # pragma: no cover - no metadata outside installs
    __version__ = "unknown"
finally:
    del version, PackageNotFoundError

__all__ = ["__version__"]

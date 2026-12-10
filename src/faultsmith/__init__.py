# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""FaultSmith fault-injection research toolkit."""

import logging
from importlib.metadata import PackageNotFoundError, version

try:
    __version__: str = version(__name__)
except PackageNotFoundError:  # pragma: no cover - no metadata outside installs
    __version__ = "unknown"
finally:
    del version, PackageNotFoundError

from faultsmith.log.handlers import default_handler

# Print faultsmith records to the console out of the box, at INFO or at the level
# in FAULTSMITH_LOG_LEVEL. The logger level is needed too: it would otherwise
# inherit the root logger's WARNING and drop INFO records before any handler sees
# them. It follows the handler down to DEBUG but never goes above INFO, so a
# quieter console does not take INFO records away from other handlers. Remove the
# default output with
# logging.getLogger("faultsmith").removeHandler(default_handler).
_pkg_logger = logging.getLogger(__name__)
_pkg_logger.addHandler(default_handler)
_pkg_logger.setLevel(min(logging.INFO, default_handler.level))
del logging, _pkg_logger, default_handler

__all__ = ["__version__"]

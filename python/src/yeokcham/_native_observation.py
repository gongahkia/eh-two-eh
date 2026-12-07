"""Select the platform implementation of descriptor-relative observation."""

import sys

if sys.platform == "darwin":
    from . import _observation_darwin as files
else:
    from . import _observation_linux as files

__all__ = ["files"]

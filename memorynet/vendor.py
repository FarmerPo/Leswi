"""Load numpy (and other bundled libraries) from MemoryNet's own vendor folder, nothing system-wide."""
import sys

from .paths import runtime_dir

_VENDOR = runtime_dir() / 'vendor'
if _VENDOR.is_dir() and str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

import numpy as np  # noqa: E402

__all__ = ['np']

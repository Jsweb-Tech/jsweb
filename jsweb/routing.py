"""Compatibility shim: implementation moved to ``jsweb.core.routing`` in 2.0.

This module aliases itself to the real implementation so existing imports
(``from jsweb.routing import ...``) keep working unchanged.
"""

import sys as _sys

from .core import routing as _impl

_sys.modules[__name__] = _impl

"""Compatibility shim: implementation moved to ``jsweb.core.request`` in 2.0.

This module aliases itself to the real implementation so existing imports
(``from jsweb.request import ...``) keep working unchanged.
"""

import sys as _sys

from .core import request as _impl

_sys.modules[__name__] = _impl

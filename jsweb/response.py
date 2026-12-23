"""Compatibility shim: implementation moved to ``jsweb.core.response`` in 2.0.

This module aliases itself to the real implementation so existing imports
(``from jsweb.response import ...``) keep working unchanged.
"""

import sys as _sys

from .core import response as _impl

_sys.modules[__name__] = _impl

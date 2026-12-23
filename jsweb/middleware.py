"""Compatibility shim: implementation moved to ``jsweb.plugins.middleware`` in 2.0.

This module aliases itself to the real implementation so existing imports
(``from jsweb.middleware import ...``) keep working unchanged.
"""

import sys as _sys

from .plugins import middleware as _impl

_sys.modules[__name__] = _impl

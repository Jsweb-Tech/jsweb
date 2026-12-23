"""Compatibility shim: implementation moved to ``jsweb.plugins.ratelimit`` in 2.0.

This module aliases itself to the real implementation so existing imports
(``from jsweb.ratelimit import ...``) keep working unchanged.
"""

import sys as _sys

from .plugins import ratelimit as _impl

_sys.modules[__name__] = _impl

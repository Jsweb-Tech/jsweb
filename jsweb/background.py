"""Compatibility shim: implementation moved to ``jsweb.realtime.background`` in 2.0.

This module aliases itself to the real implementation so existing imports
(``from jsweb.background import ...``) keep working unchanged.
"""

import sys as _sys

from .realtime import background as _impl

_sys.modules[__name__] = _impl

"""Compatibility shim: implementation moved to ``jsweb.db.database`` in 2.0.

This module aliases itself to the real implementation so existing imports
(``from jsweb.database import ...``) keep working unchanged.
"""

import sys as _sys

from .db import database as _impl

_sys.modules[__name__] = _impl

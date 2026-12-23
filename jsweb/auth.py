"""Compatibility shim: implementation moved to ``jsweb.authn.auth`` in 2.0.

This module aliases itself to the real implementation so existing imports
(``from jsweb.auth import ...``) keep working unchanged.
"""

import sys as _sys

from .authn import auth as _impl

_sys.modules[__name__] = _impl

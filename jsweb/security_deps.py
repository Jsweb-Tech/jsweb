"""Compatibility shim: implementation moved to ``jsweb.authn.security_deps`` in 2.0.

This module aliases itself to the real implementation so existing imports
(``from jsweb.security_deps import ...``) keep working unchanged.
"""

import sys as _sys

from .authn import security_deps as _impl

_sys.modules[__name__] = _impl

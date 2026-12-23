"""
JsWeb: A lightweight, asynchronous web framework for Python.

This module exports the key components of the JsWeb framework, making them
easily accessible for application development.

Key exports include:
- JsWebApp: The main application class.
- Blueprint: For structuring applications into modular components.
- Response objects: `Response`, `HTMLResponse`, `JSONResponse`, `RedirectResponse`.
- Response shortcuts: `render`, `html`, `json`, `redirect`.
- `url_for`: For URL generation.
- `UploadedFile`: Represents a file uploaded in a request.
- Authentication: `login_required`, `login_user`, `logout_user`, `get_current_user`.
- Security: `generate_password_hash`, `check_password_hash`.
- Forms and Fields: `Form`, `StringField`, `PasswordField`, etc.
- Validators: `DataRequired`, `Email`, `Length`, etc.
"""

from jsweb.authn.auth import get_current_user, login_required, login_user, logout_user
from jsweb.authn.security import check_password_hash, generate_password_hash
from jsweb.authn.security_deps import (
    APIKeyCookie,
    APIKeyHeader,
    APIKeyQuery,
    HTTPAuthorizationCredentials,
    HTTPBasic,
    HTTPBasicCredentials,
    HTTPBearer,
    JWTError,
    OAuth2PasswordBearer,
    Security,
    SecurityScopes,
    create_access_token,
    decode_session,
    decode_token,
    encode_session,
)
from jsweb.core.app import JsWebApp
from jsweb.core.blueprints import Blueprint
from jsweb.core.params import (
    Body,
    Cookie,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    RequestValidationError,
    status,
)
from jsweb.core.request import Request, UploadedFile
from jsweb.core.response import *
from jsweb.forms import *
from jsweb.plugins.cache import (
    ETagMiddleware,
    MemoryCache,
    RedisCache,
    cache,
    generate_etag,
)
from jsweb.plugins.middleware import (
    CORSMiddleware,
    GZipMiddleware,
    SecurityHeadersMiddleware,
    TrustedHostMiddleware,
)
from jsweb.plugins.observability import (
    AccessLogMiddleware,
    RequestIDMiddleware,
    add_health_route,
    healthz,
)
from jsweb.plugins.ratelimit import RateLimitMiddleware, rate_limit
from jsweb.realtime.background import BackgroundTask, BackgroundTasks
from jsweb.realtime.streaming import (
    EventSourceResponse,
    FileResponse,
    StreamingResponse,
    format_sse,
)
from jsweb.realtime.websockets import WebSocket, WebSocketDisconnect
from jsweb.server import *
from jsweb.testclient import TestClient
from jsweb.validators import *

from .core.response import url_for

__version__ = "2.0.0"
__VERSION__ = __version__

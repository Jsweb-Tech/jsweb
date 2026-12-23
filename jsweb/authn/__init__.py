"""Authentication & security: session auth, password hashing, security dependencies."""

# Lazy exports (PEP 562): importing this package must not trigger the
# implementation modules, which cross-import each other.
import importlib as _importlib

__all__ = [
    "APIKeyCookie",
    "APIKeyHeader",
    "APIKeyQuery",
    "HTTPBasic",
    "HTTPBearer",
    "JWTError",
    "OAuth2PasswordBearer",
    "Security",
    "check_password_hash",
    "create_access_token",
    "decode_token",
    "generate_password_hash",
    "get_current_user",
    "login_required",
    "login_user",
    "logout_user",
]

_EXPORTS = {
    "get_current_user": "auth",
    "login_required": "auth",
    "login_user": "auth",
    "logout_user": "auth",
    "check_password_hash": "security",
    "generate_password_hash": "security",
    "APIKeyCookie": "security_deps",
    "APIKeyHeader": "security_deps",
    "APIKeyQuery": "security_deps",
    "HTTPBasic": "security_deps",
    "HTTPBearer": "security_deps",
    "JWTError": "security_deps",
    "OAuth2PasswordBearer": "security_deps",
    "Security": "security_deps",
    "create_access_token": "security_deps",
    "decode_token": "security_deps",
}


def __getattr__(name):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(_importlib.import_module(f".{module}", __name__), name)


def __dir__():
    return sorted(__all__)

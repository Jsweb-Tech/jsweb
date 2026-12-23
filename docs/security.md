# Security

JsWeb ships the pieces you need for both API auth (JWT/OAuth2/API keys) and browser
auth (sessions, CSRF, password hashing). This page covers each scheme, then the
cross-cutting protections that are on by default.

!!! danger "Secrets"
    Never hard-code secrets. Load them from the environment
    (`os.environ["JWT_SECRET"]`), use long random values, and rotate them if they leak.
    The examples below read secrets from the environment for this reason.

## JWT + OAuth2 password bearer

The standard setup for APIs: a `/token` endpoint issues a signed JWT, clients send it
as `Authorization: Bearer <token>`, and a dependency verifies it on protected routes.

```python title="main.py"
import os

from pydantic import BaseModel

from jsweb import (
    Depends,
    HTTPException,
    JsWebApp,
    OAuth2PasswordBearer,
    Security,
    SecurityScopes,
    check_password_hash,
    create_access_token,
    decode_token,
)

app = JsWebApp()
SECRET = os.environ["JWT_SECRET"]

oauth2 = OAuth2PasswordBearer(
    tokenUrl="/token",
    scopes={"read": "Read your data", "write": "Modify your data"},
)


class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/token", csrf_exempt=True)
async def login(form: LoginIn):
    user = get_user(form.username)  # your user lookup
    if not user or not check_password_hash(user.password_hash, form.password):
        raise HTTPException(401, "Incorrect username or password")
    token = create_access_token(
        {"sub": user.username, "scope": "read"},
        SECRET,
        expires_minutes=30,
    )
    return {"access_token": token, "token_type": "bearer"}


async def current_user(security_scopes: SecurityScopes, token: str = Depends(oauth2)):
    payload = decode_token(token, SECRET)  # 401 if invalid or expired
    have = payload.get("scope", "").split()
    for scope in security_scopes.scopes:
        if scope not in have:
            raise HTTPException(
                403, "Not enough permissions",
                headers={"WWW-Authenticate": "Bearer"},
            )
    return payload["sub"]


@app.get("/me")
async def me(username: str = Security(current_user, scopes=["read"])):
    return {"username": username}
```

```bash
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/token \
  -H "Content-Type: application/json" \
  -d '{"username": "ada", "password": "…"}' | python -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

curl http://127.0.0.1:8000/me -H "Authorization: Bearer $TOKEN"
# → {"username": "ada"}
```

Notes:

- `create_access_token(data, secret, expires_minutes=30)` signs `data` as the JWT
  payload; put the user id in `sub` and granted scopes in the space-separated `scope` claim.
- `decode_token(token, secret)` verifies signature and expiry and raises
  `HTTPException(401)` on failure — you don't need your own try/except for the common case.
- `Security(current_user, scopes=[...])` declares the scopes a route requires;
  they are injected into your dependency as `security_scopes.scopes`, and you enforce
  them against the token's `scope` claim (space-separated, OAuth2-style), as above.
  Scopes also appear in the OpenAPI schema, so `/docs` gets a working "Authorize"
  button.
- Keep access tokens short-lived (minutes, not days) and serve everything over HTTPS.

## HTTP Bearer (raw token)

When you just need the bearer token without OAuth2 machinery:

```python
from jsweb import Depends, HTTPBearer

bearer = HTTPBearer()


@app.get("/me")
async def me(credentials=Depends(bearer)):
    token = credentials.credentials
    payload = decode_token(token, SECRET)
    return {"username": payload["sub"]}
```

Missing or malformed `Authorization` headers are rejected with `401` automatically.

## HTTP Basic

```python
import secrets

from jsweb import Depends, HTTPBasic, HTTPException

basic = HTTPBasic()


@app.get("/admin/stats")
async def stats(credentials=Depends(basic)):
    ok_user = secrets.compare_digest(credentials.username, "admin")
    ok_pass = secrets.compare_digest(credentials.password, os.environ["ADMIN_PASSWORD"])
    if not (ok_user and ok_pass):
        raise HTTPException(401, "Invalid credentials",
                            headers={"WWW-Authenticate": "Basic"})
    return {"users": 42}
```

Always compare secrets with `secrets.compare_digest`, and prefer hashed passwords
(below) over comparing plaintext.

## API keys

Three transports, same pattern — the dependency returns the key, you decide if it's valid:

=== "Header"

    ```python
    from jsweb import APIKeyHeader, Depends, HTTPException

    api_key = APIKeyHeader(name="X-API-Key")

    async def require_key(key: str = Depends(api_key)):
        if key not in VALID_KEYS:
            raise HTTPException(403, "Invalid API key")
        return key

    @app.get("/data", dependencies=[Depends(require_key)])
    async def data():
        return {"ok": True}
    ```

=== "Query"

    ```python
    from jsweb import APIKeyQuery

    api_key = APIKeyQuery(name="api_key")
    # GET /data?api_key=…
    ```

=== "Cookie"

    ```python
    from jsweb import APIKeyCookie

    api_key = APIKeyCookie(name="api_key")
    ```

!!! warning "Prefer header keys"
    Query-string keys end up in server logs, proxies and browser history. Use
    `APIKeyHeader` unless a client genuinely cannot set headers.

## Password hashing

```python
from jsweb import check_password_hash, generate_password_hash

hashed = generate_password_hash("correct horse battery staple")
# → "scrypt:…" (salted, slow by design)

check_password_hash(hashed, "correct horse battery staple")  # True
check_password_hash(hashed, "wrong")                          # False
```

Store only the hash, never the plaintext password.

## Sessions & browser auth

Full-stack projects get cookie sessions and login helpers:

```python
from jsweb import get_current_user, login_required, login_user, logout_user
```

Configure a `SECRET_KEY` in your project config (see [Configuration](configuration.md));
with a secret key set, JsWeb enables session auth and security headers automatically.
The scaffolded project (`jsweb new`) includes working login/logout routes to build on.

## CSRF protection

State-changing methods (`POST`, `PUT`, `PATCH`, `DELETE`) are CSRF-protected by
default: the request must present the `csrf_token` cookie value back in an
`X-CSRF-Token` header or a form/JSON field. This protects cookie-authenticated browser
routes from cross-site request forgery.

Exemptions, in order of preference:

1. **Authorization header present** — bearer/API-key clients are not cookie-authenticated,
   so CSRF doesn't apply and they're exempt automatically.
2. **Per-route** — `csrf_exempt=True` for stateless JSON API routes (e.g. `/token`).
3. **Path prefixes** — `CSRF_EXEMPT_PATHS = ("/api/",)` in config.
4. **Globally off** — `CSRF_ENABLED = False` in config. Only for pure APIs with no
   cookie auth anywhere; think twice.

!!! tip "Rule of thumb"
    If a browser cookie can authenticate the request, keep CSRF on. If only an
    `Authorization` header can, CSRF is irrelevant and JsWeb already skips it.

## Security headers

When a `SECRET_KEY` is configured (browser apps), JsWeb adds security headers
automatically (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
`Referrer-Policy`, and HSTS on HTTPS). For API apps, add them explicitly:

```python
from jsweb import SecurityHeadersMiddleware

app.add_middleware(SecurityHeadersMiddleware)
```

See [Middleware](middleware.md) for customization, CORS and trusted hosts.

## Production checklist (security subset)

- [ ] HTTPS everywhere; redirect HTTP → HTTPS at the proxy
- [ ] Secrets from environment/secret manager, never in git
- [ ] Short JWT expiry; validate `sub` and scopes on every protected route
- [ ] Passwords hashed with `generate_password_hash`; login rate-limited
      ([Cache & rate limiting](cache-and-rate-limiting.md))
- [ ] CORS allow-list contains only your real front-end origins
- [ ] `TrustedHostMiddleware` with your real hostnames
- [ ] CSRF left on for cookie routes; `csrf_exempt` only on stateless API routes

"""JWT login and RBAC administration routes."""

import math
import re
import threading
import time
from collections import deque
from ipaddress import ip_address

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

TASK_STREAM_PERMISSIONS = {"tasks:read", "meetings:all"}
AUDIO_SESSION_COOKIE = "ca_audio_session"


def read_bearer(request):
    """Accept an HttpOnly audio cookie exclusively on the read-only media route."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() == "bearer" and token:
        return token
    if request.headers.get("Authorization"):
        return None
    if request.method == "GET" and re.fullmatch(r"/api/process/tasks/[^/]+/audio", request.url.path):
        return request.cookies.get(AUDIO_SESSION_COOKIE)
    return None


class LoginLimiter:
    """Bound password hashing by peer, peer/account pair and process."""

    window = 60
    limits = (120, 20, 5)
    max_keys = 4096

    def __init__(self):
        self.lock = threading.Lock()
        self.history = {}
        self.inflight = threading.BoundedSemaphore(4)

    def admit(self, peer, username):
        now = time.monotonic()
        keys = ((), (peer,), (peer, username.casefold()))
        with self.lock:
            cutoff = now - self.window
            retry = 0
            for key, limit in zip(keys, self.limits):
                attempts = self.history.get(key)
                if attempts is None:
                    continue
                while attempts and attempts[0] <= cutoff:
                    attempts.popleft()
                if len(attempts) >= limit:
                    retry = max(retry, math.ceil(attempts[0] + self.window - now))
            if retry:
                return retry
            if len(self.history) + len(keys) > self.max_keys:
                self.history = {key: attempts for key, attempts in self.history.items()
                                if attempts and attempts[-1] > cutoff}
                if len(self.history) + len(keys) > self.max_keys:
                    return self.window
            for key in keys:
                self.history.setdefault(key, deque()).append(now)
            return 0


def login_peer(request):
    host = request.client.host if request.client else ""
    try:
        address = ip_address(host)
        if address.version == 6 and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        return address.compressed
    except ValueError:
        return host


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class UserUpdate(BaseModel):
    password: str = Field(min_length=12, max_length=256)
    roles: list[str] = Field(min_length=1, max_length=20)
    meetings: list[str] = Field(default_factory=list, max_length=1000)


class RoleUpdate(BaseModel):
    permissions: list[str] = Field(min_length=1, max_length=20)


ROUTES = (
    ("POST", r"/api/process/tasks/[^/]+/minutes", {"materials:write", "tasks:read", "meetings:all"}),
    ("PUT", r"/api/process/tasks/[^/]+/minutes", {"materials:write", "tasks:read", "meetings:all"}),
    ("POST", r"/api/process/tasks/[^/]+/index/retry", {"materials:write", "tasks:read", "meetings:all"}),
    ("GET", r"/api/process/tasks/[^/]+/export", TASK_STREAM_PERMISSIONS),
    ("POST", r"/api/agent/ask", {"meetings:ask"}),
    ("GET", r"/api/agent/history", {"meetings:ask"}),
    ("DELETE", r"/api/agent/history(?:/[^/]+)?", {"meetings:ask"}),
    ("GET", r"/api/agent/meetings/tags", {"meetings:list", "meetings:all"}),
    ("GET", r"/api/agent/meetings(?:/page)?", {"meetings:list", "meetings:all"}),
    ("PATCH", r"/api/agent/meetings/[^/]+/meta", {"materials:write", "meetings:all"}),
    ("PATCH", r"/api/agent/meetings/[^/]+", {"materials:write", "meetings:all"}),
    ("DELETE", r"/api/agent/meetings/[^/]+", {"materials:write", "meetings:all"}),
    ("GET", r"/api/actions", {"meetings:list", "meetings:all"}),
    ("GET", r"/api/actions/(?:summary|[^/]+/progress)", {"meetings:list", "meetings:all"}),
    ("POST", r"/api/actions/import/[^/]+", {"materials:write", "tasks:read", "meetings:all"}),
    ("POST", r"/api/actions", {"materials:write", "meetings:all"}),
    ("PATCH", r"/api/actions/[^/]+", {"materials:write", "meetings:all"}),
    ("DELETE", r"/api/actions/[^/]+", {"materials:write", "meetings:all"}),
    ("GET", r"/api/decisions(?:/(?:projects(?:/[^/]+/meetings)?|active|stalled-actions|[^/]+/timeline))?", {"meetings:list", "meetings:all"}),
    ("POST", r"/api/decisions/import/[^/]+", {"materials:write", "tasks:read", "meetings:all"}),
    ("POST", r"/api/decisions(?:/(?:projects(?:/[^/]+/(?:meetings|analyze))?|relations))?", {"materials:write", "meetings:all"}),
    ("PATCH", r"/api/decisions/[^/]+", {"materials:write", "meetings:all"}),
    ("DELETE", r"/api/decisions(?:/(?:projects|relations))?/[^/]+", {"materials:write", "meetings:all"}),
    ("POST", r"/api/process/(?:upload|recordings(?:/[^/]+/(?:parts|finalize))?)",
     {"materials:write", "meetings:all"}),
    ("GET", r"/api/process/tasks(?:/[^/]+(?:/(?:result|events|audio))?)?",
     TASK_STREAM_PERMISSIONS),
    ("POST", r"/api/process/tasks/[^/]+/audio/session", TASK_STREAM_PERMISSIONS),
    ("PUT", r"/api/auth/(?:roles|users)/[^/]+", {"auth:manage"}),
    ("GET", r"/api/auth/(?:roles|users)", {"auth:manage"}),
    ("DELETE", r"/api/auth/users/[^/]+", {"auth:manage"}),
    ("GET", r"/api/auth/me", set()),
    ("GET", r"/api/agent/mode", set()),
    ("GET", r"/api/agent/metrics", TASK_STREAM_PERMISSIONS),
    ("GET", r"/metrics", TASK_STREAM_PERMISSIONS),
    ("POST", r"/api/auth/logout", set()),
)


def install_auth(app, auth):
    limiter = LoginLimiter()

    @app.middleware("http")
    async def authorize(request, call_next):
        path = request.url.path
        method = request.method
        if ((method in {"GET", "HEAD"} and (path == "/api/agent" or path.startswith("/app/")))
                or (method == "POST" and path == "/api/auth/login")
                or (method == "GET" and path == "/metrics" and login_peer(request) in {"127.0.0.1", "::1"})):
            return await call_next(request)
        token = read_bearer(request)
        identity = await run_in_threadpool(auth.authenticate, token) if token else None
        if identity is None:
            return JSONResponse({"detail": "invalid or expired credentials"}, status_code=401,
                                headers={"WWW-Authenticate": "Bearer"})
        required = next((rights for verb, pattern, rights in ROUTES
                         if method == verb and re.fullmatch(pattern, path)), None)
        username, permissions, scope = identity
        if required is None or not required <= permissions:
            return JSONResponse({"detail": "insufficient permissions"}, status_code=403)
        request.state.username = username
        request.state.allowed_meetings = scope
        request.state.permissions = permissions
        request.state.jwt_token = token
        return await call_next(request)

    @app.post("/api/auth/login")
    async def login(body: Login, request: Request):
        retry = limiter.admit(login_peer(request), body.username)
        if retry or not limiter.inflight.acquire(blocking=False):
            raise HTTPException(status_code=429, detail="too many login attempts",
                                headers={"Retry-After": str(retry or 1)})
        try:
            token = await run_in_threadpool(auth.login, body.username, body.password)
        finally:
            limiter.inflight.release()
        if token is None:
            raise HTTPException(status_code=401, detail="invalid credentials",
                                headers={"WWW-Authenticate": "Bearer"})
        return JSONResponse({"access_token": token, "token_type": "bearer", "expires_in": auth.ttl},
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/auth/me")
    def me(request: Request):
        return {
            "username": request.state.username,
            "permissions": sorted(request.state.permissions),
            "scoped": request.state.allowed_meetings is not None,
        }

    @app.post("/api/auth/logout", status_code=204)
    def logout(request: Request):
        auth.logout(request.state.username)

    @app.put("/api/auth/roles/{role}")
    def update_role(role: str, body: RoleUpdate):
        try:
            auth.set_role(role, body.permissions)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"role": role, "permissions": sorted(set(body.permissions))}

    @app.get("/api/auth/roles")
    def list_roles():
        return {"roles": auth.list_roles()}

    @app.get("/api/auth/users")
    def list_users():
        return {"users": auth.list_users()}

    @app.put("/api/auth/users/{username}")
    def update_user(username: str, body: UserUpdate):
        try:
            auth.set_user(username, body.password, body.roles, body.meetings)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"username": username, "roles": sorted(set(body.roles)), "meetings": sorted(set(body.meetings))}

    @app.delete("/api/auth/users/{username}", status_code=204)
    def disable_user(username: str, request: Request):
        if username == request.state.username:
            raise HTTPException(status_code=409, detail="cannot disable your own account")
        try:
            auth.disable(username)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

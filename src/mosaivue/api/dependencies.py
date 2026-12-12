from __future__ import annotations

import hmac
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from threading import Lock
from typing import Annotated

from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from ..db import session_dependency
from ..models import User, WebSession
from ..security import CredentialCipher, KeyManager, get_session

DB = Annotated[Session, Depends(session_dependency)]


@dataclass(slots=True)
class AuthContext:
    user: User
    session: WebSession


_cipher: CredentialCipher | None = None


def get_cipher() -> CredentialCipher:
    global _cipher
    if _cipher is None:
        _cipher = CredentialCipher(KeyManager().load_or_create())
    return _cipher


_VIEW_PATHS = {
    "/auth/me", "/live", "/cameras", "/cameras/{camera_id}/preview", "/layouts",
    "/renderer/status", "/display/profiles", "/health/history", "/rotation-groups",
}
_CONTROL_PATHS = {
    "/renderer/focus", "/renderer/restore", "/layouts/{layout_id}/activate",
    "/rotation-groups/{group_id}/pause", "/rotation-groups/{group_id}/resume",
    "/rotation-groups/slots/{slot_id}/next", "/rotation-groups/slots/{slot_id}/previous",
    "/playlists/{identifier}/{action}",
}


def allowed(request: Request, user: User) -> bool:
    if user.is_admin:
        return True
    path = request.scope["route"].path.removeprefix("/api/v1")
    if request.method == "GET":
        return path in _VIEW_PATHS or (user.is_operator and path == "/playlists")
    if request.method == "POST":
        return path in {"/auth/logout", "/auth/password"} or (user.is_operator and path in _CONTROL_PATHS)
    return False


def require_auth(
    request: Request,
    db: DB,
    mosaivue_session: Annotated[str | None, Cookie()] = None,
) -> AuthContext:
    if not mosaivue_session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    session = get_session(db, mosaivue_session)
    if session is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired or invalid")
    if not allowed(request, session.user):
        raise HTTPException(403, "Your role does not allow this operation")
    request.state.auth = AuthContext(user=session.user, session=session)
    return request.state.auth


Auth = Annotated[AuthContext, Depends(require_auth)]


def require_admin(auth: Auth) -> AuthContext:
    if not auth.user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Administrator access required")
    return auth


Admin = Annotated[AuthContext, Depends(require_admin)]


def require_csrf(
    request: Request,
    auth: Auth,
    x_csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> AuthContext:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return auth
    if not x_csrf_token or not hmac.compare_digest(x_csrf_token.encode("utf-8"), auth.session.csrf_token.encode("utf-8")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF validation failed")
    return auth


CSRF = Annotated[AuthContext, Depends(require_csrf)]


class RateLimiter:
    def __init__(self, limit: int, window_seconds: int):
        self.limit = limit
        self.window = window_seconds
        self.attempts: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def check(self, key: str) -> None:
        with self._lock:
            now = time.monotonic()
            if key not in self.attempts and len(self.attempts) >= 4096:
                self.attempts = defaultdict(deque, {
                    address: times for address, times in self.attempts.items()
                    if times and now - times[-1] <= self.window
                })
                if len(self.attempts) >= 4096:
                    raise HTTPException(status_code=429, detail="Too many attempts; try again later")
            bucket = self.attempts[key]
            while bucket and now - bucket[0] > self.window:
                bucket.popleft()
            if len(bucket) >= self.limit:
                raise HTTPException(status_code=429, detail="Too many attempts; try again later")
            bucket.append(now)


login_limiter = RateLimiter(8, 60)

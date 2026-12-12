"""Administration and a small local automation API independent of browser sessions."""
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from ..models import AuditLog, IntegrationKey, User, WebSession
from ..renderer.rpc import RendererRPCError
from ..schemas import FocusRequest
from ..security import hash_password, session_token_hash
from .dependencies import CSRF, DB, Admin

router = APIRouter(tags=["access"])


class Account(BaseModel):
    username: str = Field(min_length=3, max_length=255, pattern=r"^\S+$")
    password: str = Field(min_length=12, max_length=1024)
    role: Literal["viewer", "operator", "admin"]


class KeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    scope: Literal["status", "control"]
    days: int = Field(default=30, ge=1, le=365)


@router.get("/access")
def access(db: DB, auth: Admin) -> dict:
    return {
        "users": [{"id": u.id, "username": u.username, "role": u.role, "enabled": u.enabled,
                   "self": u.id == auth.user.id} for u in db.scalars(select(User).order_by(User.username))],
        "keys": [{"id": k.id, "name": k.name, "scope": k.scope, "expires_at": k.expires_at.replace(tzinfo=UTC)}
                 for k in db.scalars(select(IntegrationKey).order_by(IntegrationKey.name))],
    }


class AccountUpdate(BaseModel):
    role: Literal["viewer", "operator", "admin"] | None = None
    password: str | None = Field(default=None, min_length=12, max_length=1024)


@router.patch("/access/users/{identifier}")
def update_account(identifier: str, payload: AccountUpdate, db: DB, auth: CSRF) -> dict:
    if identifier == auth.user.id:
        raise HTTPException(409, "Use Change password for your own account")
    user = db.get(User, identifier)
    if not user:
        raise HTTPException(404, "Account not found")
    if not payload.role and not payload.password:
        raise HTTPException(422, "Supply a role or a replacement password")
    if payload.role:
        user.is_admin = payload.role == "admin"
        user.is_operator = payload.role == "operator"
    if payload.password:
        user.password_hash = hash_password(payload.password)
    db.execute(delete(WebSession).where(WebSession.user_id == identifier))
    db.commit()
    return {"id": user.id, "role": user.role}


@router.get("/activity")
def activity(db: DB, _: Admin) -> list[dict]:
    records = db.execute(select(AuditLog, User.username).outerjoin(User, User.id == AuditLog.user_id)
                         .order_by(AuditLog.id.desc()).limit(200))
    return [{"time": item.created_at.replace(tzinfo=UTC), "action": item.action, "user": name,
             "details": item.details} for item, name in records]


@router.post("/access/users", status_code=201)
def create_account(payload: Account, db: DB, _: CSRF) -> dict:
    user = User(username=payload.username, password_hash=hash_password(payload.password),
                is_admin=payload.role == "admin", is_operator=payload.role == "operator")
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Username already exists") from exc
    return {"id": user.id, "role": user.role}


@router.post("/access/users/{identifier}/{action}")
def set_account(identifier: str, action: Literal["enable", "disable"], db: DB, auth: CSRF) -> dict:
    if identifier == auth.user.id:
        raise HTTPException(409, "You cannot disable your own account")
    user = db.get(User, identifier)
    if user is None:
        raise HTTPException(404, "Account not found")
    user.enabled = action == "enable"
    if not user.enabled:
        db.execute(delete(WebSession).where(WebSession.user_id == identifier))
    db.commit()
    return {"enabled": user.enabled}


@router.post("/access/keys", status_code=201)
def issue_key(payload: KeyRequest, response: Response, db: DB, _: CSRF) -> dict:
    token = secrets.token_urlsafe(32)
    key = IntegrationKey(name=payload.name, scope=payload.scope, digest=session_token_hash(token),
                         expires_at=datetime.now(UTC) + timedelta(days=payload.days))
    db.add(key)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"id": key.id, "token": token}


@router.delete("/access/keys/{identifier}", status_code=204)
def revoke_key(identifier: str, db: DB, _: CSRF) -> Response:
    key = db.get(IntegrationKey, identifier)
    if key is None:
        raise HTTPException(404, "Integration key not found")
    db.delete(key)
    db.commit()
    return Response(status_code=204)


def require_key(db: DB, credentials: Annotated[HTTPAuthorizationCredentials, Depends(HTTPBearer())]) -> IntegrationKey:
    key = db.scalar(select(IntegrationKey).where(
        IntegrationKey.digest == session_token_hash(credentials.credentials),
        IntegrationKey.expires_at > datetime.now(UTC),
    ))
    if key is None:
        raise HTTPException(401, "Invalid or expired integration key")
    return key


Key = Annotated[IntegrationKey, Depends(require_key)]


async def call(request: Request, method: str, **params) -> dict:
    try:
        return await request.app.state.renderer.call(method, **params)
    except RendererRPCError as exc:
        raise HTTPException(503, "Renderer unavailable") from exc


@router.get("/integrations/status")
async def integration_status(request: Request, _: Key) -> dict:
    status = await call(request, "status")
    streams = status.get("streams", {})
    return {"state": status.get("state"), "layout_id": status.get("active_layout_id"),
            "focused": bool(status.get("focused")), "total": len(streams),
            "live": sum(item.get("state") == "LIVE" for item in streams.values())}


@router.post("/integrations/focus")
async def integration_focus(request: Request, payload: FocusRequest, key: Key) -> dict:
    if key.scope != "control":
        raise HTTPException(403, "Control scope required")
    await call(request, "focus_camera", **payload.model_dump(mode="json"))
    return {"ok": True}


@router.post("/integrations/restore")
async def integration_restore(request: Request, key: Key) -> dict:
    if key.scope != "control":
        raise HTTPException(403, "Control scope required")
    await call(request, "restore_layout")
    return {"ok": True}

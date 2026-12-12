from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import select

from ..models import Setting
from ..renderer.rpc import RendererRPCError
from ..services.playlists import PREFIX, Playlist, validate_playlist
from .dependencies import CSRF, DB, Auth

router = APIRouter(prefix="/playlists", tags=["playlists"])


@router.get("")
def playlists(db: DB, _: Auth) -> list[dict]:
    items = db.scalars(select(Setting).where(Setting.key.startswith(PREFIX)).order_by(Setting.key))
    return [{"id": item.key[len(PREFIX):], **Playlist.model_validate(item.value).model_dump()} for item in items]


@router.post("", status_code=201)
def create_playlist(payload: Playlist, db: DB, _: CSRF) -> dict:
    try:
        validate_playlist(db, payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    identifier = str(uuid4())
    db.add(Setting(key=PREFIX + identifier, value=payload.model_dump()))
    db.commit()
    return {"id": identifier, **payload.model_dump()}


@router.delete("/{identifier}", status_code=204)
async def delete_playlist(identifier: str, request: Request, db: DB, _: CSRF) -> Response:
    item = db.get(Setting, PREFIX + identifier)
    if item is None:
        raise HTTPException(404, "Playlist not found")
    try:
        status = await request.app.state.renderer.call("status")
    except RendererRPCError as exc:
        raise HTTPException(503, "Unable to check playlist playback") from exc
    if (status.get("playlist") or {}).get("id") == identifier:
        raise HTTPException(409, "Stop playback before deleting this playlist")
    db.delete(item)
    db.commit()
    return Response(status_code=204)


@router.post("/{identifier}/{action}")
async def command(identifier: str, action: Literal["start", "stop", "pause", "resume", "next", "previous"],
                  request: Request, db: DB, _: CSRF) -> dict:
    item = db.get(Setting, PREFIX + identifier)
    if item is None:
        raise HTTPException(404, "Playlist not found")
    try:
        return await request.app.state.renderer.call(
            "playlist_control", action_name=action, identifier=identifier, data=item.value,
        )
    except RendererRPCError as exc:
        raise HTTPException(503, str(exc)) from exc

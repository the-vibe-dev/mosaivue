"""Persistent playlist definitions and renderer-owned playback cursor."""
import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Layout, Setting

PREFIX = "playlist."


class Playlist(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    layout_ids: list[str] = Field(min_length=1, max_length=64)
    dwell_seconds: int = Field(default=30, ge=5, le=86400)
    repeat: bool = True


def validate_playlist(db: Session, playlist: Playlist) -> None:
    existing = set(db.scalars(select(Layout.id).where(Layout.id.in_(playlist.layout_ids))))
    if set(playlist.layout_ids) - existing:
        raise ValueError("One or more playlist layouts are unavailable")


class PlaylistPlayer:
    def __init__(self, apply: Callable[..., Awaitable[dict]], suspended: Callable[[], bool]):
        self.apply = apply
        self.suspended = suspended
        self.playlist: Playlist | None = None
        self.identifier: str | None = None
        self.index = 0
        self.paused = False
        self.deadline = 0.0
        self.lock = asyncio.Lock()
        self.error: str | None = None
        self.state_path: Path | None = None
        self.pending_restore = False

    def load(self, path: Path, db: Session) -> None:
        self.state_path = path
        try:
            saved = json.loads(path.read_text())
            item = db.get(Setting, PREFIX + saved["id"])
            if not item:
                return
            playlist = Playlist.model_validate(item.value)
            validate_playlist(db, playlist)
            index = int(saved["index"])
            if not 0 <= index < len(playlist.layout_ids):
                return
            self.identifier = saved["id"]
            self.playlist = playlist
            self.index = index
            self.paused = bool(saved["paused"])
            self.pending_restore = True
        except FileNotFoundError:
            return
        except (ValueError, TypeError, KeyError, OSError):
            logging.getLogger(__name__).warning("Ignoring an unreadable playlist cursor")

    def stop(self) -> None:
        self.pending_restore = False
        self.playlist = None
        self.identifier = None
        self.error = None
        self.paused = False
        self.index = 0
        self._persist()

    def _persist(self) -> None:
        if not self.state_path:
            return
        try:
            if not self.identifier:
                self.state_path.unlink(missing_ok=True)
                return
            temp = self.state_path.with_suffix(".tmp")
            temp.write_text(json.dumps({"id": self.identifier, "index": self.index, "paused": self.paused}))
            temp.replace(self.state_path)
        except OSError:
            self.error = "Unable to save playlist position"

    def status(self) -> dict:
        return {"id": self.identifier, "index": self.index, "paused": self.paused,
                "error": self.error, "suspended": self.suspended()}

    async def command(self, action: str, identifier: str | None = None, data: dict | None = None) -> dict:
        async with self.lock:
            if action != "start" and identifier is not None and identifier != self.identifier:
                raise ValueError("Playlist is not active")
            if action == "stop":
                self.stop()
                return self.status()
            if action == "start" and data:
                playlist = Playlist.model_validate(data)
                index = 0
            elif self.playlist is None:
                raise ValueError("Start a playlist first")
            else:
                playlist = self.playlist
                if action in {"pause", "resume"}:
                    self.paused = action == "pause"
                    self.deadline = time.monotonic() + playlist.dwell_seconds
                    self._persist()
                    return self.status()
                if action == "tick":
                    if (self.paused and not self.pending_restore) or self.suspended() or time.monotonic() < self.deadline:
                        return self.status()
                    if not self.pending_restore and not playlist.repeat and self.index + 1 == len(playlist.layout_ids):
                        self.paused = True
                        self._persist()
                        return self.status()
                elif action not in {"next", "previous"}:
                    raise ValueError("Invalid playlist command")
                index = (self.index + (-1 if action == "previous" else 1)) % len(playlist.layout_ids)
                if self.pending_restore and action == "tick":
                    index = self.index
            if self.suspended():
                raise ValueError("A schedule or temporary focus is active")
            await self.apply(playlist.layout_ids[index])
            if action == "start":
                self.identifier = identifier
                self.paused = False
            self.playlist = playlist
            self.error = None
            self.index = index
            self.pending_restore = False
            self._persist()
            self.deadline = time.monotonic() + playlist.dwell_seconds
            return self.status()

    async def watch(self) -> None:
        while True:
            await asyncio.sleep(1)
            if self.playlist and (not self.paused or self.pending_restore) and time.monotonic() >= self.deadline:
                try:
                    await self.command("tick")
                except Exception:
                    self.error = "Layout unavailable, retrying in 15 seconds"
                    self.deadline = time.monotonic() + 15

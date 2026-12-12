"""Bounded operational history. Store route templates, never request payloads."""
import logging

from sqlalchemy import delete, select

from ..db import get_session_factory
from ..models import AuditLog

LOGGER = logging.getLogger(__name__)


def record(action: str, details: dict, user_id: str | None = None) -> None:
    try:
        with get_session_factory()() as db:
            item = AuditLog(action=action, details=details, user_id=user_id)
            db.add(item)
            db.flush()
            if item.id % 50 == 0:
                cutoff = db.scalar(select(AuditLog.id).order_by(AuditLog.id.desc()).offset(1999).limit(1))
                if cutoff:
                    db.execute(delete(AuditLog).where(AuditLog.id < cutoff))
            db.commit()
    except Exception:
        LOGGER.warning("Activity record could not be saved")


def transitions(previous: dict, current: dict) -> list[dict]:
    if not previous:
        return []
    if current["state"] == "UNAVAILABLE" or previous["state"] == "UNAVAILABLE":
        return [] if current["state"] == previous["state"] else [{"component": "renderer", "state": current["state"]}]
    if previous["active_layout_id"] != current["active_layout_id"] or previous["focused"] != current["focused"]:
        return []
    events = []
    for slot, stream in current["streams"].items():
        before = previous["streams"].get(slot)
        if not before or before["camera_id"] != stream["camera_id"]:
            continue
        was_live = before["state"] == "LIVE"
        live = stream["state"] == "LIVE"
        if was_live != live:
            events.append({"component": "camera", "camera_id": stream["camera_id"],
                           "state": "recovered" if live else "interrupted"})
    return events

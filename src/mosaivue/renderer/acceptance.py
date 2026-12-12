"""Wall configuration identity and playback evidence."""
import hashlib
import json
import time

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..models import Camera, DisplayProfile, Layout, LayoutRevision, RotationGroup
from .base import StreamSpec


def generation(db: Session, layout: Layout, revision: LayoutRevision) -> str:
    slots = revision.data.get("slots", [])
    ids = {s.get("selected_camera_id") or s.get("camera_id") for s in slots}
    group_ids = {s.get("rotation_group_id") for s in slots}
    parts = [layout.id, layout.name, layout.display_profile_id, revision.id, revision.data]
    if layout.display_profile_id:
        profile = db.get(DisplayProfile, layout.display_profile_id)
        if profile:
            parts.append([profile.width, profile.height, profile.rotation, profile.refresh_rate,
                          profile.output_name, profile.prevent_blanking])
    for group in db.scalars(select(RotationGroup).where(RotationGroup.id.in_(group_ids)).order_by(RotationGroup.id)):
        ids.update(entry["camera_id"] for entry in group.camera_entries)
        parts.append([group.id, group.updated_at, group.camera_entries])
    cameras = select(Camera).where(Camera.id.in_(ids)).options(selectinload(Camera.stream_profiles)).order_by(Camera.id)
    for camera in db.scalars(cameras):
        parts.append([camera.id, camera.updated_at, camera.credential_id,
                      camera.credential.updated_at if camera.credential else None,
                      sorted((p.id, p.updated_at) for p in camera.stream_profiles)])
    return hashlib.sha256(json.dumps(parts, default=str, sort_keys=True).encode()).hexdigest()


def saved_generation(db: Session, layout_id: str, number: int | None = None) -> str | None:
    layout = db.get(Layout, layout_id)
    if not layout:
        return None
    revision = db.scalar(select(LayoutRevision).where(
        LayoutRevision.layout_id == layout_id, LayoutRevision.revision == (number or layout.current_revision)))
    return generation(db, layout, revision) if revision else None


def confirmed(status: dict, desired: dict[str, StreamSpec]) -> int:
    count = 0
    for slot, spec in desired.items():
        stream = status.get("streams", {}).get(slot, {})
        if stream.get("camera_id") != spec.camera_id or stream.get("state") != "LIVE":
            continue
        if status.get("backend") == "gstreamer":
            stamp = stream.get("last_frame_monotonic")
            if not stamp or time.monotonic() - stamp > 10 or not stream.get("decoded_frames"):
                continue
        count += 1
    return count

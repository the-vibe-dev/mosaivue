from __future__ import annotations

import concurrent.futures
import logging
import math
import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

from ..services.decoder_policy import (
    SOFTWARE_DECODERS,
    candidate_kind,
    codec_from_caps,
    load_decoder_policy,
    persist_fixed_decoder_fallback,
    preferred_software_decoder,
    software_decoder_passed,
    video_decoder_factory,
    working_software_decoder,
)
from .base import (
    HealthState,
    Rect,
    RendererBackend,
    RendererCapabilities,
    StreamHealth,
    StreamSpec,
    feature_flags,
)

LOGGER = logging.getLogger(__name__)
# Prefer opaque RGB, avoiding an extra YUV-to-RGB conversion in the display
# driver. Prefer 32-bit formats before narrower formats to preserve color.
DISPLAY_RGB_FORMATS = (
    "BGRx", "RGBx", "xRGB", "xBGR", "BGRA", "RGBA", "ARGB", "ABGR",
    "RGB", "BGR", "RGB16", "BGR16",
)
T = TypeVar("T")


class GStreamerUnavailable(RuntimeError):
    pass


def _import_gst() -> tuple[Any, Any, Any]:
    try:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import GLib, GObject, Gst

        Gst.init(None)
        return Gst, GLib, GObject
    except (ImportError, ValueError) as exc:
        raise GStreamerUnavailable(
            "Install python3-gi, gir1.2-gstreamer-1.0 and GStreamer plugins"
        ) from exc


def _request_pad(element: Any, template: str) -> Any:
    """Request a pad on GStreamer releases before and after 1.20."""
    request = getattr(element, "request_pad_simple", None)
    if request is None:
        request = element.get_request_pad
    return request(template)


def _request_selector_pad(selector: Any) -> Any:
    pad = _request_pad(selector, "sink_%u")
    if pad is not None and pad.find_property("always-ok"):
        # Inactive live inputs must keep consuming frames. The default
        # NOT_LINKED flow result otherwise propagates into RTSP after a cut.
        pad.set_property("always-ok", True)
    return pad


def _rotation_normalize_size(value: str | None) -> tuple[int, int] | None:
    if not value:
        return None
    match = re.fullmatch(r"(\d{2,4})x(\d{2,4})", value)
    if not match:
        raise ValueError("MOSAIVUE_ROTATION_NORMALIZE must be WIDTHxHEIGHT")
    width, height = map(int, match.groups())
    if not (160 <= width <= 1920 and 90 <= height <= 1080 and width % 2 == height % 2 == 0):
        raise ValueError("MOSAIVUE_ROTATION_NORMALIZE needs even dimensions within 160x90–1920x1080")
    return width, height


def _normalized_rotation_caps(width: int, height: int) -> str:
    return (
        f"video/x-raw,format=I420,width={width},height={height},"
        "framerate=15/1,pixel-aspect-ratio=1/1"
    )


def _output_frame_rate(value: str | None) -> int:
    try:
        rate = int(value) if value is not None else 5
    except ValueError as exc:
        raise ValueError("MOSAIVUE_OUTPUT_FPS must be an integer from 1 to 60") from exc
    if not 1 <= rate <= 60:
        raise ValueError("MOSAIVUE_OUTPUT_FPS must be an integer from 1 to 60")
    return rate


@dataclass
class _SlotRuntime:
    spec: StreamSpec
    selector: Any
    selector_placeholder_pad: Any
    selector_camera_pad: Any | None
    placeholder_source: Any
    placeholder_caps: Any
    placeholder_text: Any
    queue: Any
    convert: Any
    cropper: Any
    scale: Any
    capsfilter: Any
    title_overlay: Any
    compositor_pad: Any
    source: Any | None = None
    source_queue: Any | None = None
    source_codec: str | None = None
    frame_probe_id: int | None = None
    reconnect_source_id: int | None = None
    prepared: _PreparedBranch | None = None
    failover_pending: bool = False
    restarting: bool = False
    recovery_source_id: int | None = None
    prepared_refresh_source_id: int | None = None
    source_refresh_source_id: int | None = None
    connect_started_monotonic: float | None = None
    retired_sources: list[Any] = field(default_factory=list)
    retired_queues: list[Any] = field(default_factory=list)
    retirement_warning_monotonic: float = 0.0
    blocked_rotation_teardown_started_monotonic: float | None = None
    recovery_warning_monotonic: float = 0.0
    last_caps_diagnostic_monotonic: float = 0.0
    negotiation_failure_started_monotonic: float | None = None
    last_negotiation_failure_monotonic: float | None = None
    last_negotiation_recycle_attempt_monotonic: float = 0.0
    stream_error_log: dict[tuple[str, ...], tuple[float, int]] = field(default_factory=dict)


@dataclass
class _PreparedBranch:
    spec: StreamSpec
    source: Any
    queue: Any
    selector_pad: Any
    frame_probe_id: int
    frames: int = 0
    ready: bool = False
    last_frame_monotonic: float | None = None
    restarting: bool = False
    last_restart_monotonic: float = 0.0
    decoder_selected: str | None = None


class GStreamerRenderer(RendererBackend):
    """Single-pipeline GStreamer compositor with isolated, replaceable input branches."""

    def __init__(
        self, *, tls_ca_file: str | None = None, decoder_mode: str = "auto", output_fps: int | None = None,
    ) -> None:
        self.Gst, self.GLib, self.GObject = _import_gst()
        self._pipeline: Any | None = None
        self._compositor: Any | None = None
        self._sink: Any | None = None
        self._output_scale: Any | None = None
        self._output_caps: Any | None = None
        self._loop: Any | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._startup_error: BaseException | None = None
        self._slots: dict[str, _SlotRuntime] = {}
        self._health: dict[str, StreamHealth] = {}
        self._reflow = os.getenv("MOSAIVUE_OFFLINE_REFLOW") == "1"
        self._offline_since: dict[str, float] = {}
        self._reflow_geometry: dict[str, Rect] = {}
        self.fixed_output_size: tuple[int, int] | None = None
        self._output_width = 1920
        self._output_height = 1080
        self._output_fps = output_fps if output_fps is not None else _output_frame_rate(os.environ.get("MOSAIVUE_OUTPUT_FPS"))
        self._sink_name = "auto"
        self._started_at: float | None = None
        self._bus_watch_id: int | None = None
        self._watchdog_source_id: int | None = None
        self._playing = False
        self._branch_sequence = 0
        self._failure_callback: Callable[[str], None] | None = None
        self._tls_ca_file = tls_ca_file
        self._tls_database: Any | None = None
        self._decoder_policy = load_decoder_policy()
        self._decoder_mode = decoder_mode
        self._software_fallback_slots: set[str] = set()
        self._persisted_software_fallback_slots: set[str] = set()
        self._software_fallback_pending: dict[str, tuple[_SlotRuntime, Any, str, str]] = {}
        self._software_fallback_retry_at: dict[str, float] = {}
        self._rotation_normalize_size = _rotation_normalize_size(
            os.environ.get("MOSAIVUE_ROTATION_NORMALIZE")
        )
        self._rotation_software_decode = os.environ.get(
            "MOSAIVUE_ROTATION_SOFTWARE_DECODE", ""
        ).lower() in {"1", "true", "yes"}

    def set_failure_callback(self, callback: Callable[[str], None]) -> None:
        """Ask the controller to advance a rotation when its active source fails."""
        self._failure_callback = callback

    @classmethod
    def detect(cls) -> RendererCapabilities:
        features = feature_flags("labels", "manual_crop", "opacity", "z_order")
        limitations = [
            "Manual crop needs known source dimensions.",
            "Native size currently uses contain behavior.",
            "Audio, portrait output, monitor selection, display refresh control, and blanking control are not implemented.",
            "Per-tile backgrounds and borders are not rendered.",
        ]
        try:
            Gst, _, _ = _import_gst()
        except GStreamerUnavailable as exc:
            return RendererCapabilities(
                name="gstreamer", available=False, reason=str(exc),
                feature_support=features, limitations=limitations,
            )
        required = [
            "compositor",
            "decodebin",
            "rtspsrc",
            "rtph264depay",
            "videotestsrc",
            "input-selector",
            "queue",
            "videoconvert",
            "videocrop",
            "aspectratiocrop",
            "videoscale",
            "capsfilter",
            "textoverlay",
        ]
        missing = [name for name in required if Gst.ElementFactory.find(name) is None]
        sinks = [
            name
            for name in ("kmssink", "waylandsink", "ximagesink", "fbdevsink", "autovideosink")
            if Gst.ElementFactory.find(name)
        ]
        policy = load_decoder_policy()
        discovered = {
            item["name"]
            for codec in policy["codecs"].values()
            for item in codec.get("candidates", [])
        }
        decoders = sorted(discovered) if discovered else [
            name
            for name in (
                "v4l2h264dec", "v4l2h265dec", "omxh264dec", "mppvideodec",
                "nvh264dec", "nvh265dec", "avdec_h264", "avdec_h265",
            )
            if Gst.ElementFactory.find(name)
        ]
        hardware_decoders = {
            item["name"]
            for codec in policy["codecs"].values()
            for item in codec.get("candidates", [])
            if item.get("kind") == "hardware"
        }
        return RendererCapabilities(
            name="gstreamer",
            available=not missing and bool(sinks),
            reason=(
                f"Missing GStreamer elements: {', '.join(missing)}" if missing
                else "No display sink plugin is available" if not sinks else None
            ),
            sinks=sinks,
            decoders=decoders,
            dynamic_geometry=True,
            dynamic_source_replace=True,
            per_stream_recovery=True,
            snapshots=False,
            feature_support=features,
            limitations=limitations,
            hardware_decode=bool(hardware_decoders) or any(
                name.startswith(("v4l2", "omx", "mpp", "nv")) for name in decoders
            ),
        )

    def capabilities(self) -> RendererCapabilities:
        return self.detect()

    def initialize(self, *, width: int, height: int, sink: str = "auto") -> None:
        if self._thread and self._thread.is_alive():
            return
        self._output_width = width
        self._output_height = height
        self._sink_name = sink
        self._ready.clear()
        self._thread = threading.Thread(target=self._thread_main, name="mosaivue-gstreamer", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=15):
            raise TimeoutError("GStreamer renderer did not initialize")
        if self._startup_error:
            raise RuntimeError("GStreamer renderer initialization failed") from self._startup_error

    def _thread_main(self) -> None:
        try:
            self._loop = self.GLib.MainLoop()
            self._initialize_pipeline()
            self._ready.set()
            self._loop.run()
        except BaseException as exc:
            self._startup_error = exc
            LOGGER.exception("GStreamer main loop failed")
            self._ready.set()

    def _initialize_pipeline(self) -> None:
        Gst = self.Gst
        pipeline = Gst.Pipeline.new("mosaivue")
        compositor = Gst.ElementFactory.make("compositor", "wall")
        convert = Gst.ElementFactory.make("videoconvert", "output-convert")
        output_scale = Gst.ElementFactory.make("videoscale", "output-scale")
        output_caps = Gst.ElementFactory.make("capsfilter", "output-caps")
        sink = self._make_sink(self._sink_name)
        if not all((pipeline, compositor, convert, output_scale, output_caps, sink)):
            raise GStreamerUnavailable("Unable to create the GStreamer output pipeline")
        compositor.set_property("background", "black")
        if compositor.find_property("ignore-inactive-pads"):
            compositor.set_property("ignore-inactive-pads", True)
        if compositor.find_property("min-upstream-latency"):
            compositor.set_property("min-upstream-latency", 800_000_000)
        if compositor.find_property("latency"):
            compositor.set_property("latency", 100_000_000)
        output_caps.set_property("caps", self._wall_output_caps())
        for element in (compositor, convert, output_scale, output_caps, sink):
            pipeline.add(element)
        if not compositor.link(convert) or not convert.link(output_scale) or not output_scale.link(output_caps) or not output_caps.link(sink):
            raise RuntimeError("Unable to link GStreamer compositor output")
        bus = pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_bus_message)
        self._pipeline = pipeline
        self._compositor = compositor
        self._sink = sink
        # Only opt in on displays where the KMS plane can scale to fullscreen.
        self._kms_720p = (
            os.getenv("MOSAIVUE_KMS_720P") == "1" and sink.get_factory().get_name() == "kmssink"
        )
        if self._kms_720p:
            self.fixed_output_size = (1280, 720)
            self._output_width, self._output_height = self.fixed_output_size
        self._sink_times: deque[float] = deque(maxlen=600)
        if self._kms_720p:
            sink.get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, self._count_output)
        self._output_scale = output_scale
        self._output_caps = output_caps
        self._started_at = time.monotonic()
        self._watchdog_source_id = self.GLib.timeout_add_seconds(2, self._watchdog_tick)
        # Link the initial layout before KMS enters PLAYING. On some DRM
        # drivers, adding the first compositor pad to an already-playing empty
        # pipeline leaves the sink showing one frame and blocks upstream.

    def _count_output(self, pad: Any, info: Any) -> Any:
        self._sink_times.append(time.monotonic())
        return self.Gst.PadProbeReturn.OK

    def _sink_fps(self) -> float:
        cutoff = time.monotonic() - 5
        return sum(t > cutoff for t in list(self._sink_times)) / 5

    def start_playback(self) -> None:
        self._call(self._start_playback)

    def _start_playback(self) -> None:
        if self._playing or self._pipeline is None:
            return
        # Sinks such as kmssink open the display in READY. In NULL their caps
        # describe the plugin, which can claim formats the actual plane lacks.
        if self._pipeline.set_state(self.Gst.State.READY) == self.Gst.StateChangeReturn.FAILURE:
            self._pipeline.set_state(self.Gst.State.NULL)
            raise RuntimeError("GStreamer output pipeline refused READY state")
        self._configure_wall_output_caps()
        result = self._pipeline.set_state(self.Gst.State.PLAYING)
        if result == self.Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("GStreamer output pipeline refused PLAYING state")
        self._playing = True
        self._pending_play_since: float | None = None
        # The slot placeholders are already linked to the compositor. Starting
        # every RTSP session and hardware decoder in the same state transition
        # can leave several sources stuck after their first frame on Rockchip.
        # Bring up one camera now, then give each remaining camera two seconds
        # before its initial source is opened. Normal layout edits stay eager.
        pending = [runtime for runtime in self._slots.values() if runtime.source is None]
        if not pending:
            return
        first = next((runtime for runtime in pending if runtime.spec.is_rotation), pending[0])
        self._start_initial_source(first)
        for index, runtime in enumerate((item for item in pending if item is not first), start=1):
            self.GLib.timeout_add_seconds(
                index * 2, self._start_delayed_source, runtime.spec.slot_id, runtime
            )

    def _start_delayed_source(self, slot_id: str, runtime: _SlotRuntime) -> bool:
        if self._playing and self._slots.get(slot_id) is runtime and runtime.source is None:
            self._start_initial_source(runtime)
        return False

    def _start_initial_source(self, runtime: _SlotRuntime) -> None:
        try:
            self._create_source_branch(runtime)
        except Exception:
            LOGGER.exception("Could not start initial camera source", extra={"slot_id": runtime.spec.slot_id})
            self._mark_offline(runtime.spec.slot_id, "Initial camera source failed")
            self._schedule_reconnect(runtime.spec.slot_id)

    def set_output_size(self, width: int, height: int) -> None:
        self._call(self._set_output_size, width, height)

    def _set_output_size(self, width: int, height: int) -> None:
        if width < 1 or height < 1:
            raise ValueError("Output dimensions must be positive")
        self._output_width = width
        self._output_height = height
        if self._output_caps is not None:
            if self._playing:
                self._configure_wall_output_caps()
            else:
                self._output_caps.set_property("caps", self._wall_output_caps())

    def _wall_output_caps(self, pixel_format: str | None = None) -> Any:
        format_field = f",format={pixel_format}" if pixel_format else ""
        return self.Gst.Caps.from_string(
            f"video/x-raw{format_field},width={self._output_width},height={self._output_height},"
            f"framerate={self._output_fps}/1,pixel-aspect-ratio=1/1"
        )

    def _configure_wall_output_caps(self) -> None:
        pad = self._sink.get_static_pad("sink")
        supported = pad.query_caps(None) if pad is not None else None
        caps = self._wall_output_caps()
        selected = "auto"
        if supported is not None and not supported.is_any():
            formats = ("I420", "NV12", *DISPLAY_RGB_FORMATS) if getattr(self, "_kms_720p", False) else DISPLAY_RGB_FORMATS
            for pixel_format in formats:
                candidate = self._wall_output_caps(pixel_format)
                if supported.can_intersect(candidate):
                    caps, selected = candidate, pixel_format
                    break
        self._output_caps.set_property("caps", caps)
        LOGGER.info(
            "GStreamer wall output format: %s (%dx%d at %d fps)",
            selected, self._output_width, self._output_height, self._output_fps,
        )

    def _make_sink(self, requested: str) -> Any:
        candidates: list[str]
        if requested != "auto":
            candidates = [requested]
        else:
            candidates = []
            if os.path.exists("/dev/dri/card0"):
                candidates.append("kmssink")
            if os.environ.get("WAYLAND_DISPLAY"):
                candidates.append("waylandsink")
            if os.environ.get("DISPLAY"):
                candidates.append("ximagesink")
            if os.path.exists("/dev/fb0"):
                candidates.append("fbdevsink")
            candidates.append("autovideosink")
        for name in candidates:
            sink = self.Gst.ElementFactory.make(name, "display")
            if sink:
                if sink.find_property("sync"):
                    sink.set_property("sync", False)
                if name == "kmssink" and sink.find_property("fullscreen"):
                    # Render the complete compositor canvas across the KMS
                    # mode. The ROCK Pi driver centers a smaller plane when
                    # fullscreen is left at its default, and disabling aspect
                    # preservation makes that driver's plane disappear.
                    sink.set_property("fullscreen", True)
                if sink.find_property("force-modesetting") and name == "kmssink":
                    sink.set_property("force-modesetting", False)
                LOGGER.info("Selected GStreamer sink %s", name)
                return sink
        raise GStreamerUnavailable(f"No usable GStreamer sink found from {candidates}")

    def _call(self, function: Callable[..., T], *args: Any, timeout: float = 10, **kwargs: Any) -> T:
        if self._loop is None:
            raise RuntimeError("Renderer is not initialized")
        future: concurrent.futures.Future[T] = concurrent.futures.Future()

        def invoke() -> bool:
            if not future.set_running_or_notify_cancel():
                return False
            try:
                future.set_result(function(*args, **kwargs))
            except BaseException as exc:
                future.set_exception(exc)
            return False

        self.GLib.idle_add(invoke)
        try:
            return future.result(timeout=timeout)
        except TimeoutError:
            future.cancel()
            raise

    def add_stream(self, spec: StreamSpec) -> None:
        self._call(self._add_stream, spec)

    def _add_stream(self, spec: StreamSpec) -> None:
        if spec.slot_id in self._slots:
            raise ValueError(f"Slot {spec.slot_id} already exists")
        self._normalize_spec_dimensions(spec)
        assert self._pipeline is not None and self._compositor is not None
        Gst = self.Gst
        selector = Gst.ElementFactory.make("input-selector", f"selector-{spec.slot_id}")
        placeholder_source = Gst.ElementFactory.make("videotestsrc", f"placeholder-{spec.slot_id}")
        placeholder_caps = Gst.ElementFactory.make("capsfilter", f"placeholder-caps-{spec.slot_id}")
        placeholder_text = Gst.ElementFactory.make("textoverlay", f"placeholder-text-{spec.slot_id}")
        queue = Gst.ElementFactory.make("queue", f"post-queue-{spec.slot_id}")
        convert = Gst.ElementFactory.make("videoconvert", f"convert-{spec.slot_id}")
        cropper = Gst.ElementFactory.make("videocrop", f"manual-crop-{spec.slot_id}")
        scale = Gst.ElementFactory.make("videoscale", f"scale-{spec.slot_id}")
        capsfilter = Gst.ElementFactory.make("capsfilter", f"caps-{spec.slot_id}")
        title_overlay = Gst.ElementFactory.make("textoverlay", f"title-{spec.slot_id}")
        elements = [
            selector,
            placeholder_source,
            placeholder_caps,
            placeholder_text,
            queue,
            convert,
            cropper,
            scale,
            capsfilter,
            title_overlay,
        ]
        if not all(elements):
            raise RuntimeError("Required GStreamer slot elements are unavailable")
        # Each RTSP camera has its own live clock. Synchronizing an inactive
        # selector pad to the active stream can hold its decoder when that
        # stream pauses, eventually backing up the RTSP source.
        selector.set_property("sync-streams", False)
        placeholder_source.set_property("is-live", True)
        placeholder_source.set_property("pattern", "black")
        if spec.is_rotation and self._rotation_normalize_size:
            width, height = self._rotation_normalize_size
            placeholder_format = _normalized_rotation_caps(width, height)
        else:
            placeholder_format = "video/x-raw,width=640,height=360,framerate=5/1"
        placeholder_caps.set_property("caps", Gst.Caps.from_string(placeholder_format))
        placeholder_text.set_property("text", f"{spec.camera_name}\nConnecting…")
        placeholder_text.set_property("valignment", "center")
        placeholder_text.set_property("halignment", "center")
        placeholder_text.set_property("font-desc", "Sans 18")
        queue.set_property("leaky", 2)
        queue.set_property("max-size-buffers", 2)
        title_overlay.set_property("font-desc", "Sans 14")
        title_overlay.set_property("shaded-background", True)
        for element in elements:
            self._pipeline.add(element)
        if not placeholder_source.link(placeholder_caps) or not placeholder_caps.link(placeholder_text):
            raise RuntimeError("Unable to link placeholder branch")
        placeholder_pad = _request_selector_pad(selector)
        if placeholder_pad is None:
            raise RuntimeError("Unable to request placeholder selector pad")
        if placeholder_text.get_static_pad("src").link(placeholder_pad) != Gst.PadLinkReturn.OK:
            raise RuntimeError("Unable to connect placeholder branch to selector")
        chain = [selector, queue, convert, cropper, scale, capsfilter, title_overlay]
        for first, second in zip(chain, chain[1:], strict=False):
            if not first.link(second):
                raise RuntimeError(f"Unable to link slot element {first.name} to {second.name}")
        compositor_pad = _request_pad(self._compositor, "sink_%u")
        if compositor_pad is None:
            raise RuntimeError("Unable to request compositor pad")
        if title_overlay.get_static_pad("src").link(compositor_pad) != Gst.PadLinkReturn.OK:
            raise RuntimeError("Unable to connect slot to compositor")
        runtime = _SlotRuntime(
            spec=spec,
            selector=selector,
            selector_placeholder_pad=placeholder_pad,
            selector_camera_pad=None,
            placeholder_source=placeholder_source,
            placeholder_caps=placeholder_caps,
            placeholder_text=placeholder_text,
            queue=queue,
            convert=convert,
            cropper=cropper,
            scale=scale,
            capsfilter=capsfilter,
            title_overlay=title_overlay,
            compositor_pad=compositor_pad,
        )
        self._slots[spec.slot_id] = runtime
        self._health[spec.slot_id] = StreamHealth(slot_id=spec.slot_id, camera_id=spec.camera_id)
        self._apply_geometry(runtime)
        self._apply_label(runtime)
        selector.set_property("active-pad", placeholder_pad)
        for element in elements:
            element.sync_state_with_parent()
        if self._playing:
            self._create_source_branch(runtime)

    def _start_live_branch(self, queue: Any, source: Any) -> None:
        # An earlier decodebin can temporarily put the parent in PAUSED
        # while it waits for preroll. A live rtspsrc that inherits PAUSED
        # waits for PLAY before sending data, blocking that same preroll.
        for element in (queue, source):
            if self._playing:
                if element.set_state(self.Gst.State.PLAYING) == self.Gst.StateChangeReturn.FAILURE:
                    raise RuntimeError("Could not start live camera branch")
            else:
                element.sync_state_with_parent()

    def _create_source_branch(self, runtime: _SlotRuntime) -> None:
        Gst = self.Gst
        assert self._pipeline is not None
        self._branch_sequence += 1
        name = f"{runtime.spec.slot_id}-{self._branch_sequence}"
        source_queue = Gst.ElementFactory.make("queue", f"source-queue-{name}")
        if not source_queue:
            raise RuntimeError("Unable to create RTSP source branch")
        source = self._new_video_source(runtime.spec, name, source_queue)
        source_queue.set_property("leaky", 2)
        source_queue.set_property("max-size-buffers", 2)
        self._pipeline.add(source)
        self._pipeline.add(source_queue)
        camera_pad = _request_selector_pad(runtime.selector)
        if camera_pad is None:
            raise RuntimeError("Unable to request camera selector pad")
        if source_queue.get_static_pad("src").link(camera_pad) != Gst.PadLinkReturn.OK:
            raise RuntimeError("Unable to link camera queue to selector")
        runtime.source = source
        runtime.source_queue = source_queue
        runtime.selector_camera_pad = camera_pad
        source_pad = source.get_static_pad("src")
        if source_pad:
            self._on_source_pad_added(source, source_pad, runtime.spec.slot_id, source_queue)
        runtime.connect_started_monotonic = time.monotonic()
        probe_pad = source_queue.get_static_pad("src")
        runtime.frame_probe_id = probe_pad.add_probe(
            Gst.PadProbeType.BUFFER, self._on_frame, runtime.spec.slot_id, source_queue
        )
        self._start_live_branch(source_queue, source)
        health = self._health[runtime.spec.slot_id]
        health.state = HealthState.connecting
        health.detail = "Connecting to camera"

    def prepare_stream(self, slot_id: str, spec: StreamSpec) -> None:
        self._call(self._prepare_stream, slot_id, spec)

    def _prepare_stream(self, slot_id: str, spec: StreamSpec) -> None:
        runtime = self._require_slot(slot_id)
        prepared = runtime.prepared
        if prepared and (prepared.spec.camera_id, prepared.spec.stream_profile_id, prepared.spec.url) == (
            spec.camera_id, spec.stream_profile_id, spec.url
        ):
            if not prepared.ready or not prepared.last_frame_monotonic or time.monotonic() - prepared.last_frame_monotonic > 8:
                self._restart_prepared(slot_id, prepared)
                self._schedule_prepared_refresh(slot_id, prepared)
            return
        self._cancel_prepared(slot_id)
        assert self._pipeline is not None
        Gst = self.Gst
        self._branch_sequence += 1
        name = f"{slot_id}-{self._branch_sequence}"
        queue = Gst.ElementFactory.make("queue", f"prepared-queue-{name}")
        if not queue:
            raise RuntimeError("Unable to create prepared RTSP branch")
        source = self._new_video_source(spec, f"prepared-{name}", queue)
        queue.set_property("leaky", 2)
        queue.set_property("max-size-buffers", 2)
        source_added = self._pipeline.add(source)
        queue_added = self._pipeline.add(queue)
        if not source_added or not queue_added:
            if source_added:
                self._pipeline.remove(source)
            if queue_added:
                self._pipeline.remove(queue)
            raise RuntimeError("Unable to add prepared RTSP branch to pipeline")
        selector_pad = _request_selector_pad(runtime.selector)
        if selector_pad is None:
            self._pipeline.remove(source)
            self._pipeline.remove(queue)
            raise RuntimeError("Unable to request prepared selector pad")
        if queue.get_static_pad("src").link(selector_pad) != Gst.PadLinkReturn.OK:
            runtime.selector.release_request_pad(selector_pad)
            self._pipeline.remove(source)
            self._pipeline.remove(queue)
            raise RuntimeError("Unable to link prepared source to selector")
        probe_id = queue.get_static_pad("src").add_probe(
            Gst.PadProbeType.BUFFER, self._on_prepared_frame, slot_id, queue
        )
        runtime.prepared = _PreparedBranch(spec, source, queue, selector_pad, probe_id)
        source_pad = source.get_static_pad("src")
        if source_pad:
            self._on_source_pad_added(source, source_pad, slot_id, queue)
        self._start_live_branch(queue, source)

    def _on_prepared_frame(self, _: Any, __: Any, slot_id: str, queue: Any) -> Any:
        runtime = self._slots.get(slot_id)
        if runtime and runtime.prepared and runtime.prepared.queue == queue and not runtime.prepared.restarting:
            runtime.prepared.frames += 1
            runtime.prepared.ready = True
            runtime.prepared.last_frame_monotonic = time.monotonic()
            health = self._health.get(slot_id)
            if health and health.state == HealthState.stalled:
                self._request_failover(slot_id)
        return self.Gst.PadProbeReturn.OK

    def cancel_prepared(self, slot_id: str) -> None:
        self._call(self._cancel_prepared, slot_id)

    def _cancel_prepared(self, slot_id: str) -> None:
        runtime = self._slots.get(slot_id)
        if not runtime or not runtime.prepared or self._pipeline is None:
            return
        prepared = runtime.prepared
        runtime.prepared = None
        prepared.queue.get_static_pad("src").remove_probe(prepared.frame_probe_id)
        for element in (prepared.source, prepared.queue):
            element.set_state(self.Gst.State.NULL)
            self._pipeline.remove(element)
        runtime.selector.release_request_pad(prepared.selector_pad)

    def _configure_rtsp_source(self, source: Any, spec: StreamSpec) -> None:
        latency_map = {"ultra-low": 50, "low": 120, "normal": 300, "stable": 800}
        scheme = urlsplit(spec.url).scheme.lower()
        if scheme == "rtsps" and self._tls_ca_file and source.find_property("tls-database"):
            if self._tls_database is None:
                from gi.repository import Gio

                self._tls_database = Gio.TlsFileDatabase.new(self._tls_ca_file)
            source.set_property("tls-database", self._tls_database)
        buffered = getattr(self, "_kms_720p", False) and spec.latency_profile == "low" and spec.transport == "tcp"
        if buffered:
            latency_map["low"] = 500
        if source.find_property("latency"):
            source.set_property("latency", latency_map.get(spec.latency_profile, 120))
        if source.find_property("drop-on-latency"):
            source.set_property("drop-on-latency", not buffered and spec.latency_profile in {"ultra-low", "low"})
        if source.find_property("protocols"):
            # GstRtsp.RTSPLowerTrans enum values: UDP=1, UDP_MCAST=2, TCP=4.
            if scheme == "rtsps" or spec.transport == "tcp":
                source.set_property("protocols", 4)
            elif spec.transport == "udp":
                source.set_property("protocols", 1)

    def _new_video_source(self, spec: StreamSpec, name: str, queue: Any) -> Any:
        Gst = self.Gst
        if urlsplit(spec.url).scheme.lower() not in {"rtsp", "rtsps"}:
            raise ValueError("GStreamer camera sources must use RTSP or RTSPS")
        source = Gst.Bin.new(f"{name}-source")
        rtsp = Gst.ElementFactory.make("rtspsrc", f"{name}-rtsp")
        decoder = Gst.ElementFactory.make("decodebin", f"{name}-decode")
        if source is None or rtsp is None or decoder is None:
            raise RuntimeError("Unable to create RTSP video source")
        rtsp.set_property("location", spec.url)
        self._configure_rtsp_source(rtsp, spec)
        decoder.connect("autoplug-select", self._select_decoder_factory, spec.is_rotation, spec.slot_id, source)
        decoder.connect("element-added", self._on_decoder_element_added, spec.slot_id, source)
        # UniFi and other cameras can advertise audio alongside video. Select
        # only video before SETUP for fixed and rotating tiles alike so unused
        # audio tracks cannot stall the RTSP session during cold start.
        rtsp.connect("select-stream", self._select_video_rtsp_stream)
        source.add(rtsp)
        # An idle decodebin waits for preroll and can hold the entire wall
        # in PAUSED. Attach it only when this camera delivers a video pad.
        rtsp.connect("pad-added", self._on_rtp_pad_added, spec.slot_id, source, decoder)
        if spec.is_rotation and self._rotation_normalize_size:
            width, height = self._rotation_normalize_size
            convert = Gst.ElementFactory.make("videoconvert", f"normalize-convert-{name}")
            scale = Gst.ElementFactory.make("videoscale", f"normalize-scale-{name}")
            rate = Gst.ElementFactory.make("videorate", f"normalize-rate-{name}")
            capsfilter = Gst.ElementFactory.make("capsfilter", f"normalize-caps-{name}")
            if not all((convert, scale, rate, capsfilter)):
                raise RuntimeError("Rotation caps normalization elements are unavailable")
            capsfilter.set_property(
                "caps", Gst.Caps.from_string(_normalized_rotation_caps(width, height))
            )
            for element in (convert, scale, rate, capsfilter):
                source.add(element)
            if not convert.link(scale) or not scale.link(rate) or not rate.link(capsfilter):
                raise RuntimeError("Unable to link rotation caps normalization")
            ghost = Gst.GhostPad.new("src", capsfilter.get_static_pad("src"))
            ghost.set_active(True)
            if not source.add_pad(ghost):
                raise RuntimeError("Unable to expose normalized rotation video")
            decoder.connect("pad-added", self._on_decoded_normalized_pad, convert)
        else:
            decoder.connect("pad-added", self._on_decoded_video_pad, spec.slot_id, source, queue)
            decoder.connect("pad-removed", self._on_decoded_video_pad_removed, source)
        return source

    def _on_decoded_normalized_pad(self, _: Any, pad: Any, convert: Any) -> None:
        caps = pad.get_current_caps() or pad.query_caps(None)
        if not caps or not caps.to_string().startswith("video/"):
            return
        sink = convert.get_static_pad("sink")
        if not sink.is_linked() and pad.link(sink) != self.Gst.PadLinkReturn.OK:
            LOGGER.warning("Could not link decoded rotation video to normalization")

    def _select_decoder_factory(
        self, _: Any, __: Any, caps: Any, factory: Any, is_rotation: bool,
        slot_id: str, source: Any | None = None,
    ) -> int:
        # GstAutoplugSelectResult: TRY=0, SKIP=2. Parsers and depayloaders
        # remain eligible; only competing video decoders are filtered.
        codec = codec_from_caps(caps)
        if codec is None or not video_decoder_factory(factory):
            return 0
        runtime = getattr(self, "_slots", {}).get(slot_id)
        current_source = source is None or (runtime is not None and runtime.source is source)
        if runtime is not None and current_source:
            runtime.source_codec = codec
        entry = self._decoder_policy.get("codecs", {}).get(codec, {})
        selected = entry.get("rotation" if is_rotation else "fixed")
        decoder_mode = getattr(self, "_decoder_mode", "auto")
        if decoder_mode == "hardware" and not is_rotation:
            selected = next((
                candidate["name"] for candidate in entry.get("candidates", [])
                if candidate["kind"] == "hardware" and candidate["probe"] == "passed"
                and self.Gst.ElementFactory.find(candidate["name"])
            ), selected)
        force_software = decoder_mode == "software"
        if force_software or (is_rotation and self._rotation_software_decode):
            available = {
                name for name in SOFTWARE_DECODERS[codec]
                if self.Gst.ElementFactory.find(name)
            }
            software = preferred_software_decoder(codec, available)
            if force_software or software:
                selected = software
        if force_software and candidate_kind(
            codec, factory.get_name(), factory.get_metadata("klass") or "",
        ) == "hardware":
            return 2
        if not is_rotation and current_source and slot_id in getattr(self, "_software_fallback_slots", set()):
            selected = working_software_decoder(codec, entry) or selected
        if not isinstance(selected, str) or not self.Gst.ElementFactory.find(selected):
            return 0
        return 0 if factory.get_name() == selected else 2

    def _on_decoder_element_added(
        self, _: Any, element: Any, slot_id: str, source: Any
    ) -> None:
        factory = element.get_factory()
        if not factory or not video_decoder_factory(factory):
            return
        runtime = self._slots.get(slot_id)
        if runtime is None:
            return
        if runtime.source is source:
            health = self._health.get(slot_id)
            if health:
                health.decoder_selected = factory.get_name()
        elif runtime.prepared and runtime.prepared.source is source:
            runtime.prepared.decoder_selected = factory.get_name()

    @staticmethod
    def _select_video_rtsp_stream(_: Any, __: int, caps: Any) -> bool:
        structure = caps.get_structure(0) if caps and caps.get_size() else None
        return bool(structure and structure.get_string("media") == "video")

    def _on_decoded_video_pad(self, _: Any, pad: Any, slot_id: str, source: Any, queue: Any) -> None:
        caps = pad.get_current_caps() or pad.query_caps(None)
        if not caps or not caps.to_string().startswith("video/"):
            return
        existing = source.get_static_pad("src")
        if existing:
            if not existing.set_target(pad):
                LOGGER.warning("Could not relink decoded video for slot %s", slot_id)
            return
        ghost = self.Gst.GhostPad.new("src", pad)
        ghost.set_active(True)
        if source.add_pad(ghost):
            self._on_source_pad_added(source, ghost, slot_id, queue)

    def _on_decoded_video_pad_removed(self, _: Any, pad: Any, source: Any) -> None:
        ghost = source.get_static_pad("src")
        if ghost and ghost.get_target() == pad:
            ghost.set_target(None)

    def _on_rtp_pad_added(self, _: Any, pad: Any, slot_id: str, source: Any, decoder: Any) -> None:
        caps = pad.get_current_caps() or pad.query_caps(None)
        structure = caps.get_structure(0) if caps and caps.get_size() else None
        if structure is None or structure.get_string("media") != "video":
            return
        decoder_sink = decoder.get_static_pad("sink")
        if decoder_sink.is_linked():
            peer = decoder_sink.get_peer()
            depay = peer.get_parent_element() if peer else None
            depay_sink = depay.get_static_pad("sink") if depay else None
            if depay_sink and not depay_sink.is_linked():
                result = pad.link(depay_sink)
                if result != self.Gst.PadLinkReturn.OK:
                    LOGGER.warning("Could not reconnect RTSP video for slot %s: %s", slot_id, result)
            return
        encoding = (structure.get_string("encoding-name") or "").upper()
        depay_factory = {"H264": "rtph264depay", "H265": "rtph265depay", "JPEG": "rtpjpegdepay"}.get(encoding)
        if depay_factory is None:
            LOGGER.warning("Unsupported RTSP video encoding %s for slot %s", encoding, slot_id)
            return
        depay = self.Gst.ElementFactory.make(depay_factory)
        if depay is None or not source.add(depay):
            LOGGER.warning("Could not create RTSP depayloader for slot %s", slot_id)
            return
        if decoder.get_parent() is None and not source.add(decoder):
            source.remove(depay)
            LOGGER.warning("Could not attach decoder for slot %s", slot_id)
            return
        if (
            not depay.link(decoder)
            or pad.link(depay.get_static_pad("sink")) != self.Gst.PadLinkReturn.OK
            or not decoder.sync_state_with_parent()
            or not depay.sync_state_with_parent()
        ):
            LOGGER.warning("Could not start RTSP video for slot %s", slot_id)
            depay.set_state(self.Gst.State.NULL)
            decoder.set_state(self.Gst.State.NULL)
            source.remove(depay)
            source.remove(decoder)

    def _on_source_pad_added(self, _: Any, pad: Any, slot_id: str, branch_queue: Any | None = None) -> None:
        runtime = self._slots.get(slot_id)
        queue = branch_queue or (runtime.source_queue if runtime else None)
        if not runtime or not queue:
            return
        if queue != runtime.source_queue and (not runtime.prepared or runtime.prepared.queue != queue):
            return
        caps = pad.get_current_caps() or pad.query_caps(None)
        if not caps or not caps.to_string().startswith("video/"):
            return
        sink_pad = queue.get_static_pad("sink")
        if not sink_pad.is_linked():
            result = pad.link(sink_pad)
            if result != self.Gst.PadLinkReturn.OK:
                self._mark_offline(slot_id, f"Video pad link failed: {result.value_nick}")

    def _on_frame(self, pad: Any, __: Any, slot_id: str, queue: Any) -> Any:
        runtime = self._slots.get(slot_id)
        health = self._health.get(slot_id)
        if runtime and health and runtime.source_queue == queue:
            health.last_frame_monotonic = time.monotonic()
            health.decoded_frames += 1
            health.detail = None
            self._queue_software_fallback_persistence(slot_id, runtime, health, queue)
            if runtime.spec.source_width is None or runtime.spec.source_height is None:
                caps = pad.get_current_caps()
                structure = caps.get_structure(0) if caps and caps.get_size() else None
                if structure:
                    width = structure.get_value("width")
                    height = structure.get_value("height")
                    if isinstance(width, int) and isinstance(height, int):
                        runtime.spec.source_width = width
                        runtime.spec.source_height = height
                        self.GLib.idle_add(self._apply_geometry, runtime)
            if health.state != HealthState.live:
                health.state = HealthState.live
                health.reconnect_backoff_seconds = 1.0
                self.GLib.idle_add(self._activate_camera_pad, slot_id)
        return self.Gst.PadProbeReturn.OK

    def _activate_camera_pad(self, slot_id: str) -> bool:
        runtime = self._slots.get(slot_id)
        health = self._health.get(slot_id)
        if runtime and health and health.state == HealthState.live and runtime.selector_camera_pad:
            runtime.selector.set_property("active-pad", runtime.selector_camera_pad)
        return False

    def _refresh_reflow(self, now: float) -> None:
        for slot in set(self._offline_since) - self._slots.keys():
            self._offline_since.pop(slot, None)
        for slot, health in self._health.items():
            if health.state == HealthState.live:
                self._offline_since.pop(slot, None)
            else:
                self._offline_since.setdefault(slot, now)
        hidden = {slot for slot, since in self._offline_since.items() if now - since > 20}
        visible = [slot for slot in self._slots if slot not in hidden]
        geometry: dict[str, Rect] = {}
        if hidden and visible:
            cols = math.ceil(math.sqrt(len(visible)))
            rows = math.ceil(len(visible) / cols)
            for i, slot in enumerate(visible):
                x, y = i % cols, i // cols
                left, top = x*self._output_width//cols, y*self._output_height//rows
                geometry[slot] = Rect(left, top, (x+1)*self._output_width//cols-left,
                                      (y+1)*self._output_height//rows-top)
            for slot in hidden:
                geometry[slot] = Rect(0, 0, 1, 1)
        previous = self._reflow_geometry
        self._reflow_geometry = geometry
        for slot, runtime in self._slots.items():
            if previous.get(slot) != geometry.get(slot):
                self._apply_geometry(runtime)

    def _apply_geometry(self, runtime: _SlotRuntime) -> None:
        override = getattr(self, "_reflow_geometry", {}).get(getattr(runtime.spec, "slot_id", None))
        hidden = override is not None and override.width == override.height == 1
        rect = runtime.spec.rect if hidden or override is None else override
        pad = runtime.compositor_pad
        for property_name, value in (
            ("xpos", rect.x),
            ("ypos", rect.y),
            ("width", rect.width),
            ("height", rect.height),
            ("zorder", runtime.spec.z_index),
            ("alpha", 0.0 if hidden else runtime.spec.opacity),
        ):
            if pad.find_property(property_name):
                pad.set_property(property_name, value)
        if pad.find_property("sizing-policy"):
            # 1 is keep-aspect-ratio in GstVideo.VideoAggregatorPad.
            pad.set_property("sizing-policy", 1 if runtime.spec.aspect_mode in {"contain", "native"} else 0)
        crop = runtime.spec.crop or {}
        source_width = runtime.spec.source_width
        source_height = runtime.spec.source_height
        crop_pixels = {"top": 0, "right": 0, "bottom": 0, "left": 0}
        if source_width and source_height:
            crop_pixels = {
                "top": round(float(crop.get("top", 0)) * source_height),
                "right": round(float(crop.get("right", 0)) * source_width),
                "bottom": round(float(crop.get("bottom", 0)) * source_height),
                "left": round(float(crop.get("left", 0)) * source_width),
            }
            crop_pixels["left"] = min(crop_pixels["left"], max(0, source_width - 2))
            crop_pixels["right"] = min(
                crop_pixels["right"], max(0, source_width - crop_pixels["left"] - 1)
            )
            crop_pixels["top"] = min(crop_pixels["top"], max(0, source_height - 2))
            crop_pixels["bottom"] = min(
                crop_pixels["bottom"], max(0, source_height - crop_pixels["top"] - 1)
            )
        if source_width and source_height and runtime.spec.aspect_mode == "cover":
            available_width = source_width - crop_pixels["left"] - crop_pixels["right"]
            available_height = source_height - crop_pixels["top"] - crop_pixels["bottom"]
            if available_width * rect.height > available_height * rect.width:
                excess = available_width - round(available_height * rect.width / rect.height)
                crop_pixels["left"] += excess // 2
                crop_pixels["right"] += excess - excess // 2
            else:
                excess = available_height - round(available_width * rect.height / rect.width)
                crop_pixels["top"] += excess // 2
                crop_pixels["bottom"] += excess - excess // 2
        for property_name, value in crop_pixels.items():
            runtime.cropper.set_property(property_name, value)

        if runtime.spec.aspect_mode in {"cover", "stretch"}:
            runtime.capsfilter.set_property(
                "caps",
                self.Gst.Caps.from_string(
                    f"video/x-raw,width={rect.width},height={rect.height},pixel-aspect-ratio=1/1"
                ),
            )
        else:
            runtime.capsfilter.set_property("caps", None)

    def remove_stream(self, slot_id: str) -> None:
        self._call(self._remove_stream, slot_id)

    def _remove_stream(self, slot_id: str) -> None:
        self._cancel_prepared(slot_id)
        self._clear_software_fallback(slot_id)
        getattr(self, "_reflow_geometry", {}).pop(slot_id, None)
        getattr(self, "_offline_since", {}).pop(slot_id, None)
        runtime = self._slots.pop(slot_id, None)
        self._health.pop(slot_id, None)
        if runtime is None or self._pipeline is None or self._compositor is None:
            return
        self._remove_source_branch(runtime)
        elements = [
            runtime.placeholder_source,
            runtime.placeholder_caps,
            runtime.placeholder_text,
            runtime.selector,
            runtime.queue,
            runtime.convert,
            runtime.cropper,
            runtime.scale,
            runtime.capsfilter,
            runtime.title_overlay,
        ]
        for element in [item for item in elements if item is not None]:
            element.set_state(self.Gst.State.NULL)
            self._pipeline.remove(element)
        runtime.selector.release_request_pad(runtime.selector_placeholder_pad)
        self._compositor.release_request_pad(runtime.compositor_pad)

    def _remove_source_branch(self, runtime: _SlotRuntime) -> None:
        if self._pipeline is None:
            return
        if runtime.reconnect_source_id:
            self.GLib.source_remove(runtime.reconnect_source_id)
            runtime.reconnect_source_id = None
        if runtime.source_queue and runtime.frame_probe_id:
            runtime.source_queue.get_static_pad("src").remove_probe(runtime.frame_probe_id)
        for element in (runtime.source, runtime.source_queue):
            if element:
                element.set_state(self.Gst.State.NULL)
                self._pipeline.remove(element)
        if runtime.selector_camera_pad:
            runtime.selector.release_request_pad(runtime.selector_camera_pad)
        runtime.source = None
        runtime.source_queue = None
        runtime.selector_camera_pad = None
        runtime.frame_probe_id = None

    def replace_stream(self, slot_id: str, spec: StreamSpec) -> None:
        self._call(self._replace_stream, slot_id, spec)

    def activate_prepared_stream(self, slot_id: str, spec: StreamSpec) -> None:
        self._call(self._replace_stream, slot_id, spec, True)

    def prepared_stream_ready(self, slot_id: str, spec: StreamSpec) -> bool:
        return self._call(self._prepared_stream_ready, slot_id, spec)

    def _prepared_stream_ready(self, slot_id: str, spec: StreamSpec) -> bool:
        runtime = self._slots.get(slot_id)
        prepared = runtime.prepared if runtime else None
        return bool(
            prepared
            and (prepared.spec.camera_id, prepared.spec.stream_profile_id, prepared.spec.url)
            == (spec.camera_id, spec.stream_profile_id, spec.url)
            and prepared.ready and prepared.last_frame_monotonic is not None
            and time.monotonic() - prepared.last_frame_monotonic <= 8
        )

    def _replace_stream(self, slot_id: str, spec: StreamSpec, require_prepared: bool = False) -> None:
        self._normalize_spec_dimensions(spec)
        runtime = self._slots.get(slot_id)
        if runtime is None:
            self._add_stream(spec)
            return
        prepared = runtime.prepared
        if prepared and (prepared.spec.camera_id, prepared.spec.stream_profile_id, prepared.spec.url) == (
            spec.camera_id, spec.stream_profile_id, spec.url
        ):
            if not prepared.ready or not prepared.last_frame_monotonic or time.monotonic() - prepared.last_frame_monotonic > 8:
                raise RuntimeError("Replacement stream is still connecting")
            self._clear_software_fallback(slot_id)
            previous_health = self._health[slot_id]
            old = _PreparedBranch(
                runtime.spec, runtime.source, runtime.source_queue, runtime.selector_camera_pad,
                runtime.frame_probe_id, previous_health.decoded_frames,
                previous_health.state == HealthState.live,
                previous_health.last_frame_monotonic,
                decoder_selected=previous_health.decoder_selected,
            )
            runtime.selector.set_property("active-pad", prepared.selector_pad)
            old.queue.get_static_pad("src").remove_probe(old.frame_probe_id)
            prepared.queue.get_static_pad("src").remove_probe(prepared.frame_probe_id)
            old.frame_probe_id = old.queue.get_static_pad("src").add_probe(
                self.Gst.PadProbeType.BUFFER, self._on_prepared_frame, slot_id, old.queue
            )
            runtime.source = prepared.source
            runtime.source_queue = prepared.queue
            runtime.selector_camera_pad = prepared.selector_pad
            runtime.frame_probe_id = prepared.queue.get_static_pad("src").add_probe(
                self.Gst.PadProbeType.BUFFER, self._on_frame, slot_id, prepared.queue
            )
            runtime.prepared = old
            runtime.failover_pending = False
            runtime.spec = spec
            self._health[slot_id] = StreamHealth(
                slot_id=slot_id, camera_id=spec.camera_id, state=HealthState.live,
                last_frame_monotonic=prepared.last_frame_monotonic,
                decoded_frames=prepared.frames,
                restart_count=previous_health.restart_count,
                switch_count=previous_health.switch_count + int(old.spec.camera_id != spec.camera_id),
                last_restart_reason=previous_health.last_restart_reason,
                decoder_selected=prepared.decoder_selected,
            )
            self._apply_geometry(runtime)
            self._apply_label(runtime)
            return
        if require_prepared:
            raise RuntimeError("Replacement stream has not been prepared")
        self._clear_software_fallback(slot_id)
        self._cancel_prepared(slot_id)
        runtime.selector.set_property("active-pad", runtime.selector_placeholder_pad)
        runtime.placeholder_text.set_property("text", f"{spec.camera_name}\nConnecting…")
        previous_health = self._health[slot_id]
        switched = runtime.spec.camera_id != spec.camera_id
        self._remove_source_branch(runtime)
        runtime.spec = spec
        self._health[slot_id] = StreamHealth(
            slot_id=slot_id, camera_id=spec.camera_id,
            restart_count=previous_health.restart_count,
            switch_count=previous_health.switch_count + int(switched),
            last_restart_reason=previous_health.last_restart_reason,
        )
        self._apply_geometry(runtime)
        self._apply_label(runtime)
        self._create_source_branch(runtime)

    def _normalize_spec_dimensions(self, spec: StreamSpec) -> None:
        if spec.is_rotation and self._rotation_normalize_size:
            spec.source_width, spec.source_height = self._rotation_normalize_size

    def move_stream(self, slot_id: str, rect: Rect) -> None:
        self._call(self._change_geometry, slot_id, rect)

    def resize_stream(self, slot_id: str, rect: Rect) -> None:
        self._call(self._change_geometry, slot_id, rect)

    def _change_geometry(self, slot_id: str, rect: Rect) -> None:
        runtime = self._require_slot(slot_id)
        runtime.spec.rect = rect
        self._apply_geometry(runtime)

    def set_crop_mode(self, slot_id: str, aspect_mode: str, crop: dict[str, float] | None = None) -> None:
        self._call(self._set_crop_mode, slot_id, aspect_mode, crop or {})

    def _set_crop_mode(self, slot_id: str, aspect_mode: str, crop: dict[str, float]) -> None:
        runtime = self._require_slot(slot_id)
        runtime.spec.aspect_mode = aspect_mode
        runtime.spec.crop = crop
        self._apply_geometry(runtime)

    def set_visibility(self, slot_id: str, visible: bool) -> None:
        self._call(self._set_visibility, slot_id, visible)

    def _set_visibility(self, slot_id: str, visible: bool) -> None:
        runtime = self._require_slot(slot_id)
        if runtime.compositor_pad.find_property("alpha"):
            runtime.compositor_pad.set_property("alpha", runtime.spec.opacity if visible else 0.0)

    def set_opacity(self, slot_id: str, opacity: float) -> None:
        self._call(self._set_opacity, slot_id, opacity)

    def _set_opacity(self, slot_id: str, opacity: float) -> None:
        runtime = self._require_slot(slot_id)
        runtime.spec.opacity = max(0.0, min(1.0, opacity))
        if runtime.compositor_pad.find_property("alpha"):
            runtime.compositor_pad.set_property("alpha", runtime.spec.opacity)

    def set_label(self, slot_id: str, label: str | None, title_position: str) -> None:
        self._call(self._set_label, slot_id, label, title_position)

    def _set_label(self, slot_id: str, label: str | None, title_position: str) -> None:
        runtime = self._require_slot(slot_id)
        runtime.spec.label = label
        runtime.spec.title_position = title_position
        self._apply_label(runtime)

    def _apply_label(self, runtime: _SlotRuntime) -> None:
        position = runtime.spec.title_position
        text = runtime.spec.label or ""
        if position == "none":
            text = ""
        alignments = {
            "top-left": ("top", "left"),
            "top-right": ("top", "right"),
            "bottom-left": ("bottom", "left"),
            "bottom-right": ("bottom", "right"),
        }
        vertical, horizontal = alignments.get(position, ("bottom", "left"))
        runtime.title_overlay.set_property("text", text)
        runtime.title_overlay.set_property("valignment", vertical)
        runtime.title_overlay.set_property("halignment", horizontal)
        if runtime.title_overlay.find_property("silent"):
            runtime.title_overlay.set_property("silent", not bool(text))

    def set_z_order(self, slot_id: str, z_index: int) -> None:
        self._call(self._set_z_order, slot_id, z_index)

    def _set_z_order(self, slot_id: str, z_index: int) -> None:
        runtime = self._require_slot(slot_id)
        runtime.spec.z_index = z_index
        if runtime.compositor_pad.find_property("zorder"):
            runtime.compositor_pad.set_property("zorder", z_index)

    def snapshot(self, slot_id: str | None = None) -> bytes | None:
        return None

    def health(self) -> dict[str, Any]:
        return self._call(self._health_snapshot)

    def _health_snapshot(self) -> dict[str, Any]:
        return {
            "backend": "gstreamer",
            "rotation_normalize_caps": (
                _normalized_rotation_caps(*self._rotation_normalize_size)
                if self._rotation_normalize_size else None
            ),
            "rotation_input_caps": {
                slot_id: {
                    "active": self._current_pad_caps(runtime.source_queue),
                    "prepared": self._current_pad_caps(
                        runtime.prepared.queue if runtime.prepared else None
                    ),
                    "selector": self._current_pad_caps(runtime.selector),
                }
                for slot_id, runtime in self._slots.items()
                if runtime.spec.is_rotation
            },
            "state": "RUNNING" if self._playing else "READY" if self._pipeline is not None else "STOPPED",
            "sink": self._sink.get_factory().get_name() if self._sink else None,
            "output_caps": self._current_pad_caps(self._output_caps),
            "output": {
                "width": self._output_width, "height": self._output_height, "fps": self._output_fps,
                **({"sink_fps_5s": self._sink_fps()} if getattr(self, "_kms_720p", False) else {}),
            },
            "uptime_seconds": time.monotonic() - self._started_at if self._started_at else 0,
            "streams": {key: value.to_dict() for key, value in self._health.items()},
        }

    def restart_stream(self, slot_id: str) -> None:
        self._call(self._restart_stream, slot_id)

    def _reset_camera_source(self, source: Any) -> None:
        # The RTSP signal retains the configured decoder between attempts.
        # Detach it while stopped so an offline retry cannot block preroll.
        if source.set_state(self.Gst.State.NULL) == self.Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("Could not stop RTSP source")
        name = source.get_name().removesuffix("-source")
        decoder = source.get_by_name(f"{name}-decode")
        if decoder is not None:
            peer = decoder.get_static_pad("sink").get_peer()
            if peer is not None:
                source.remove(peer.get_parent_element())
            source.remove(decoder)

    def _restart_stream(self, slot_id: str) -> None:
        runtime = self._require_slot(slot_id)
        if runtime.restarting:
            return
        health = self._health[slot_id]
        health.restart_count += 1
        health.last_restart_reason = "Player recovery or manual restart"
        health.state = HealthState.reconnecting
        runtime.selector.set_property("active-pad", runtime.selector_placeholder_pad)
        runtime.placeholder_text.set_property("text", f"{runtime.spec.camera_name}\nReconnecting…")
        if runtime.source is None:
            self._create_source_branch(runtime)
            return
        runtime.restarting = True
        source = runtime.source
        queue = runtime.source_queue

        def stop_source(element: Any, _: Any) -> None:
            try:
                queue.set_state(self.Gst.State.NULL)
                self._reset_camera_source(element)
            except Exception:
                LOGGER.exception("Could not stop failed stream", extra={"slot_id": slot_id})

            def resume() -> bool:
                current = self._slots.get(slot_id)
                if current is runtime and current.source is source:
                    runtime.restarting = False
                    self._start_live_branch(queue, source)
                return False

            self.GLib.timeout_add_seconds(1, resume)

        source.call_async(stop_source, None)
        self._schedule_source_refresh(slot_id, runtime, source)

    def _schedule_source_refresh(self, slot_id: str, runtime: _SlotRuntime, source: Any) -> None:
        if runtime.source_refresh_source_id:
            return

        def refresh() -> bool:
            current = self._slots.get(slot_id)
            if current is not runtime:
                return False
            runtime.source_refresh_source_id = None
            if runtime.source is not source:
                return False
            health = self._health.get(slot_id)
            if health and health.state == HealthState.live and health.last_frame_monotonic and time.monotonic() - health.last_frame_monotonic < 8:
                return False
            log_context = {"slot_id": slot_id, "camera_id": runtime.spec.camera_id}
            if len(runtime.retired_sources) >= 2:
                LOGGER.warning("Waiting for retired camera branches to stop", extra=log_context)
                self._schedule_source_refresh(slot_id, runtime, source)
                return False
            LOGGER.warning("Opening a fresh active camera source", extra=log_context)
            self._retire_branch(
                runtime, source, runtime.source_queue, runtime.selector_camera_pad,
                runtime.frame_probe_id,
            )
            runtime.source = None
            runtime.source_queue = None
            runtime.selector_camera_pad = None
            runtime.frame_probe_id = None
            runtime.restarting = False
            try:
                self._create_source_branch(runtime)
            except Exception:
                LOGGER.exception("Could not open fresh active camera source", extra=log_context)
            return False

        runtime.source_refresh_source_id = self.GLib.timeout_add_seconds(10, refresh)

    def _require_slot(self, slot_id: str) -> _SlotRuntime:
        runtime = self._slots.get(slot_id)
        if runtime is None:
            raise KeyError(f"Renderer slot {slot_id} not found")
        return runtime

    def _check_pending_play(self, now: float) -> None:
        # After an NVR outage each retry can decode a single frame without
        # the shared pipeline ever leaving PAUSED. Track the wall transition
        # independently of the per-camera frame timestamps.
        pipeline = self._pipeline
        if (
            pipeline is None or not self._health
            or pipeline.current_state != self.Gst.State.PAUSED
            or pipeline.pending_state != self.Gst.State.PLAYING
        ):
            self._pending_play_since = None
        elif self._pending_play_since is None:
            self._pending_play_since = now
        elif now - self._pending_play_since >= 60:
            self._pending_play_since = now
            self._restart_renderer_with_cooldown(
                next(iter(self._health)), "wall stuck in PAUSED waiting for PLAYING for 60s",
                allow_healthy_others=True, cooldown_seconds=300,
            )

    def _watchdog_tick(self) -> bool:
        now = time.monotonic()
        if getattr(self, "_playing", False):
            self._check_pending_play(now)
        for slot_id, health in list(self._health.items()):
            runtime = self._slots.get(slot_id)
            if (
                runtime
                and health.state in (HealthState.connecting, HealthState.reconnecting)
                and runtime.connect_started_monotonic is not None
                and now - runtime.connect_started_monotonic > 20
                and not runtime.restarting
                and not runtime.source_refresh_source_id
                and not runtime.reconnect_source_id
            ):
                prepared = runtime.prepared
                if (
                    prepared and prepared.ready and prepared.last_frame_monotonic
                    and now - prepared.last_frame_monotonic < 8
                    and self._request_failover(slot_id)
                ):
                    continue
                self._try_software_after_first_frame_timeout(slot_id)
                self._mark_offline(slot_id, "No first video frame received within 20 seconds")
                self._schedule_reconnect(slot_id)
                continue
            if (
                health.state in (HealthState.live, HealthState.degraded)
                and health.last_frame_monotonic
                and now - health.last_frame_monotonic > 8
            ):
                if self._request_failover(slot_id):
                    continue
                health.state = HealthState.stalled
                health.detail = "No video frames received for 8 seconds"
                self._mark_offline(slot_id, health.detail)
                self._schedule_reconnect(slot_id)
        if getattr(self, "_reflow", False):
            try:
                self._refresh_reflow(now)
            except Exception:
                LOGGER.exception("Unable to update offline layout")
        return True

    def _try_software_after_first_frame_timeout(self, slot_id: str) -> None:
        runtime = self._slots.get(slot_id)
        if not runtime or getattr(runtime.spec, "is_rotation", False):
            return
        fallback_slots = getattr(self, "_software_fallback_slots", set())
        if slot_id in fallback_slots:
            return
        codec = getattr(runtime, "source_codec", None)
        entry = getattr(self, "_decoder_policy", {}).get("codecs", {}).get(codec, {})
        software = working_software_decoder(codec, entry)
        health = self._health.get(slot_id)
        selected = getattr(health, "decoder_selected", None) or entry.get("fixed")
        if software and software != selected:
            fallback_slots.add(slot_id)
            self._software_fallback_slots = fallback_slots
            LOGGER.warning(
                "Fixed camera decoder did not start or negotiate; trying a probed software decoder",
                extra={"slot_id": slot_id},
            )

    def _clear_software_fallback(self, slot_id: str) -> None:
        # An explicit source replacement starts a new camera/profile lifetime;
        # ordinary recovery of the same source retains its fallback choice.
        getattr(self, "_software_fallback_slots", set()).discard(slot_id)
        getattr(self, "_persisted_software_fallback_slots", set()).discard(slot_id)
        getattr(self, "_software_fallback_pending", {}).pop(slot_id, None)
        getattr(self, "_software_fallback_retry_at", {}).pop(slot_id, None)
        runtime = self._slots.get(slot_id)
        if runtime is not None:
            runtime.source_codec = None

    def _queue_software_fallback_persistence(
        self, slot_id: str, runtime: _SlotRuntime, health: StreamHealth, queue: Any,
    ) -> None:
        if (
            getattr(self, "_decoder_mode", "auto") != "auto"
            or slot_id not in getattr(self, "_software_fallback_slots", set())
            or slot_id in getattr(self, "_persisted_software_fallback_slots", set())
        ):
            return
        codec = getattr(runtime, "source_codec", None)
        decoder = health.decoder_selected
        entry = self._decoder_policy.get("codecs", {}).get(codec, {})
        if not codec or not decoder or not software_decoder_passed(codec, entry, decoder):
            return
        if slot_id in self._software_fallback_pending or time.monotonic() < self._software_fallback_retry_at.get(slot_id, 0):
            return
        request = (runtime, queue, codec, decoder)
        self._software_fallback_pending[slot_id] = request
        self.GLib.idle_add(self._persist_software_fallback, slot_id, request)

    def _persist_software_fallback(
        self, slot_id: str, request: tuple[_SlotRuntime, Any, str, str],
    ) -> bool:
        if self._software_fallback_pending.get(slot_id) is not request:
            return False
        runtime, queue, codec, decoder = request
        health = self._health.get(slot_id)
        if (
            self._slots.get(slot_id) is not runtime or runtime.source_queue is not queue
            or health is None or health.decoder_selected != decoder
            or runtime.source_codec != codec
        ):
            self._software_fallback_pending.pop(slot_id, None)
            return False
        saved = False
        try:
            entry = self._decoder_policy.get("codecs", {}).get(codec, {})
            entry["fixed"] = decoder
            entry["fixed_source"] = "runtime_verified_software"
            saved = persist_fixed_decoder_fallback(codec, decoder)
            if saved:
                self._persisted_software_fallback_slots.add(slot_id)
                LOGGER.warning(
                    "Persisted working software decoder %s for %s fixed cameras",
                    decoder, codec, extra={"slot_id": slot_id},
                )
        except OSError:
            LOGGER.exception("Could not persist working software decoder", extra={"slot_id": slot_id})
        finally:
            self._software_fallback_pending.pop(slot_id, None)
            if not saved:
                # Retry on a later real frame without writing on every buffer.
                self._software_fallback_retry_at[slot_id] = time.monotonic() + 30
        return False

    def _request_failover(self, slot_id: str) -> bool:
        runtime = self._slots.get(slot_id)
        prepared = runtime.prepared if runtime else None
        if not runtime or not prepared or not self._failure_callback:
            return False
        if runtime.failover_pending:
            return True
        if not prepared.ready or not prepared.last_frame_monotonic or time.monotonic() - prepared.last_frame_monotonic > 8:
            # A rotation branch must never be torn down from the bus callback:
            # GStreamer can block its own main loop while stopping RTSP there.
            # The active RTSP pad has stopped advancing. Select the live
            # placeholder so input-selector's running time keeps advancing
            # while the replacement branch is opened.
            health = self._health.get(slot_id)
            if health:
                health.state = HealthState.stalled
                health.detail = "Both rotation feeds unavailable; recovery pending"
            runtime.selector.set_property("active-pad", runtime.selector_placeholder_pad)
            runtime.placeholder_text.set_property(
                "text", f"{runtime.spec.camera_name}\nReconnecting…"
            )
            self._arm_rotation_recovery(slot_id)
            return True
        runtime.failover_pending = True

        def allow_retry() -> bool:
            current = self._slots.get(slot_id)
            if current:
                current.failover_pending = False
            return False

        self.GLib.timeout_add_seconds(5, allow_retry)
        try:
            self._failure_callback(slot_id)
        except Exception:
            runtime.failover_pending = False
            LOGGER.exception("Could not request prepared rotation failover", extra={"slot_id": slot_id})
            return False
        return True

    def _arm_rotation_recovery(self, slot_id: str) -> None:
        runtime = self._slots.get(slot_id)
        if not runtime or runtime.recovery_source_id:
            return

        def recover_sources() -> bool:
            current = self._slots.get(slot_id)
            if current is not runtime:
                return False
            current.recovery_source_id = None
            health = self._health.get(slot_id)
            if (
                health and health.state == HealthState.live
                and health.last_frame_monotonic
                and time.monotonic() - health.last_frame_monotonic < 8
            ):
                return False
            prepared = current.prepared
            if prepared and prepared.ready and prepared.last_frame_monotonic and time.monotonic() - prepared.last_frame_monotonic < 8:
                self._request_failover(slot_id)
                self._arm_rotation_recovery(slot_id)
                return False
            if prepared:
                self._schedule_prepared_refresh(slot_id, prepared)
            if not current.restarting and not current.source_refresh_source_id and not current.reconnect_source_id:
                self._restart_stream(slot_id)
            now = time.monotonic()
            if now - getattr(current, "recovery_warning_monotonic", 0.0) >= 60:
                LOGGER.warning("Both rotation sources remain unavailable; retrying this tile", extra={"slot_id": slot_id})
                current.recovery_warning_monotonic = now
            # An upstream outage can affect every feed. Recycling the wall
            # cannot restore those sessions. The negotiation and blocked
            # teardown paths handle evidence of a local pipeline failure.
            self._arm_rotation_recovery(slot_id)
            return False

        runtime.recovery_source_id = self.GLib.timeout_add_seconds(15, recover_sources)

    def _mark_offline(self, slot_id: str, detail: str) -> None:
        runtime = self._slots.get(slot_id)
        health = self._health.get(slot_id)
        if not runtime or not health:
            return
        health.state = HealthState.offline
        health.detail = detail
        runtime.placeholder_text.set_property("text", f"{runtime.spec.camera_name}\nStream unavailable\nReconnecting…")
        runtime.selector.set_property("active-pad", runtime.selector_placeholder_pad)

    def _schedule_reconnect(self, slot_id: str) -> None:
        runtime = self._slots.get(slot_id)
        health = self._health.get(slot_id)
        if not runtime or not health or runtime.reconnect_source_id:
            return
        delay = max(1, min(60, round(health.reconnect_backoff_seconds)))
        health.reconnect_backoff_seconds = min(60.0, health.reconnect_backoff_seconds * 2)

        def reconnect() -> bool:
            runtime.reconnect_source_id = None
            try:
                self._restart_stream(slot_id)
            except Exception:
                LOGGER.exception("Per-stream reconnect failed", extra={"slot_id": slot_id})
                self._schedule_reconnect(slot_id)
            return False

        runtime.reconnect_source_id = self.GLib.timeout_add_seconds(delay, reconnect)

    def _on_bus_message(self, _: Any, message: Any) -> None:
        if message.type in (self.Gst.MessageType.ERROR, self.Gst.MessageType.WARNING, self.Gst.MessageType.EOS):
            slot_id = self._slot_for_element(message.src)
            if slot_id and self._is_retired_message(message.src, slot_id):
                return
            if slot_id and self._is_placeholder_message(message.src, slot_id):
                LOGGER.debug("Ignoring inactive placeholder message for slot %s", slot_id)
                return
        if message.type == self.Gst.MessageType.ERROR:
            error, debug = message.parse_error()
            slot_id = self._slot_for_element(message.src)
            factory = message.src.get_factory() if hasattr(message.src, "get_factory") else None
            origin = factory.get_name() if factory else type(message.src).__name__
            match = re.search(r"reason [a-zA-Z_-]+ \(-?\d+\)", debug or "")
            reason = match.group(0) if match else "unknown"
            if slot_id:
                prepared = self._is_prepared_message(message.src, slot_id)
                self._log_stream_error(slot_id, prepared, origin, reason, error, debug)
                self._observe_rotation_negotiation_failure(slot_id, reason)
                if prepared:
                    self._mark_prepared_unavailable(slot_id)
                    return
                if self._request_failover(slot_id):
                    return
                health = self._health.get(slot_id)
                if "not-negotiated" in reason or (health and origin == health.decoder_selected):
                    self._try_software_after_first_frame_timeout(slot_id)
                self._mark_offline(slot_id, error.message)
                self._schedule_reconnect(slot_id)
            else:
                LOGGER.error("GStreamer pipeline error: %s (%s)", error.message, debug or "")
        elif message.type == self.Gst.MessageType.WARNING:
            warning, _ = message.parse_warning()
            slot_id = self._slot_for_element(message.src)
            if slot_id and slot_id in self._health and not self._is_prepared_message(message.src, slot_id):
                self._health[slot_id].state = HealthState.degraded
                self._health[slot_id].detail = warning.message
        elif message.type == self.Gst.MessageType.EOS:
            slot_id = self._slot_for_element(message.src)
            if slot_id:
                if self._is_prepared_message(message.src, slot_id):
                    self._mark_prepared_unavailable(slot_id)
                    return
                if self._request_failover(slot_id):
                    return
                self._mark_offline(slot_id, "End of stream")
                self._schedule_reconnect(slot_id)

    def _log_stream_error(
        self, slot_id: str, prepared: bool, origin: str, reason: str, error: Any, debug: str | None,
    ) -> None:
        runtime = self._slots[slot_id]
        branch = runtime.prepared if prepared else None
        spec = branch.spec if branch else runtime.spec
        # GStreamer debug strings may contain the RTSP URL and credentials.
        # Extract the source function and known RTSP results only.
        stage_match = re.search(r"\bgstrtspsrc\.c\(\d+\):\s*(gst_rtspsrc_[a-z0-9_]+)\s*\(", debug or "")
        stage = stage_match.group(1) if stage_match else "unknown"
        result_match = re.search(
            r"\((System error|Network error|Generic error|Cannot resolve host|Received end-of-file|"
            r"Timeout while waiting for server response)\)", debug or "",
        )
        result = result_match.group(1) if result_match else "unknown"
        role = "standby" if prepared else "active"
        domain = getattr(error, "domain", None)
        code = getattr(error, "code", None)
        key = (role, spec.camera_id, origin, reason, stage, str(domain), str(code), result)
        previous, suppressed = runtime.stream_error_log.get(key, (None, 0))
        now = time.monotonic()
        if previous is not None and now - previous < 30:
            runtime.stream_error_log[key] = (previous, suppressed + 1)
            return
        runtime.stream_error_log[key] = (now, 0)
        LOGGER.warning(
            "GStreamer %s stream error from %s (%s, domain=%s, code=%s, stage=%s, result=%s, repeats=%d)",
            role, origin, reason, domain, code, stage, result, suppressed,
            extra={"slot_id": slot_id, "camera_id": spec.camera_id, "event": "stream_error"},
        )

    def _observe_rotation_negotiation_failure(self, slot_id: str, reason: str) -> None:
        runtime = self._slots.get(slot_id)
        if not runtime or not runtime.spec.is_rotation or "not-negotiated" not in reason:
            return
        now = time.monotonic()
        if now - getattr(runtime, "last_caps_diagnostic_monotonic", 0.0) >= 60:
            runtime.last_caps_diagnostic_monotonic = now
            prepared = getattr(runtime, "prepared", None)
            LOGGER.warning(
                "Rotation caps at negotiation failure for %s: active=%s prepared=%s "
                "selector=%s downstream=%s",
                slot_id,
                self._current_pad_caps(getattr(runtime, "source_queue", None)),
                self._current_pad_caps(prepared.queue if prepared else None),
                self._current_pad_caps(getattr(runtime, "selector", None)),
                self._current_pad_caps(getattr(runtime, "capsfilter", None)),
            )
        last = runtime.last_negotiation_failure_monotonic
        if last is None or now - last > 60:
            runtime.negotiation_failure_started_monotonic = now
        runtime.last_negotiation_failure_monotonic = now
        started = runtime.negotiation_failure_started_monotonic or now
        health = self._health.get(slot_id)
        if (
            now - started < 120
            or now - runtime.last_negotiation_recycle_attempt_monotonic < 60
            or not health
            or health.state not in (HealthState.stalled, HealthState.offline, HealthState.reconnecting)
        ):
            return
        runtime.last_negotiation_recycle_attempt_monotonic = now
        self._restart_renderer_with_cooldown(
            slot_id, "persistent rotation negotiation errors",
            allow_healthy_others=True, cooldown_seconds=1800,
        )

    @staticmethod
    def _current_pad_caps(element: Any) -> str:
        if element is None:
            return "none"
        try:
            pad = element.get_static_pad("src")
            caps = pad.get_current_caps() if pad else None
            return caps.to_string() if caps else "none"
        except (AttributeError, RuntimeError):
            return "none"

    def _mark_prepared_unavailable(self, slot_id: str) -> None:
        runtime = self._slots.get(slot_id)
        if runtime and runtime.prepared:
            runtime.prepared.ready = False
            runtime.prepared.last_frame_monotonic = None
            self._restart_prepared(slot_id, runtime.prepared)
            self._schedule_prepared_refresh(slot_id, runtime.prepared)
            if runtime.failover_pending:
                health = self._health.get(slot_id)
                if health:
                    health.state = HealthState.stalled
                    health.detail = "Both rotation feeds unavailable; recovery pending"
                self._arm_rotation_recovery(slot_id)

    def _schedule_prepared_refresh(self, slot_id: str, prepared: _PreparedBranch, *, delay: int = 6) -> None:
        runtime = self._slots.get(slot_id)
        if not runtime or runtime.prepared_refresh_source_id:
            return

        def refresh() -> bool:
            current = self._slots.get(slot_id)
            if not current:
                return False
            current.prepared_refresh_source_id = None
            if current.prepared is not prepared:
                return False
            if prepared.ready and prepared.last_frame_monotonic and time.monotonic() - prepared.last_frame_monotonic < 8:
                return False
            if len(current.retired_sources) >= 2:
                now = time.monotonic()
                blocked_since = getattr(current, "blocked_rotation_teardown_started_monotonic", None)
                if blocked_since is None:
                    blocked_since = now
                    current.blocked_rotation_teardown_started_monotonic = now
                if now - getattr(current, "retirement_warning_monotonic", 0.0) >= 60:
                    LOGGER.warning("Waiting for retired rotation branches to stop", extra={"slot_id": slot_id})
                    current.retirement_warning_monotonic = now
                health = self._health.get(slot_id)
                # A blocked teardown cannot be repaired by another per-slot
                # retry. Intermittent frames do not clear the blocked branches,
                # so time the blockage itself and recycle only while the tile
                # is stalled. Protect healthy tiles with a longer cooldown.
                if health and health.state == HealthState.stalled and now - blocked_since >= 120:
                    self._restart_renderer_with_cooldown(
                        slot_id, "stalled rotation with blocked RTSP teardown",
                        allow_healthy_others=True, cooldown_seconds=1800,
                    )
                self._schedule_prepared_refresh(slot_id, prepared)
                return False
            current.blocked_rotation_teardown_started_monotonic = None
            LOGGER.warning("Opening a fresh prepared rotation source", extra={"slot_id": slot_id})
            self._retire_branch(
                current, prepared.source, prepared.queue, prepared.selector_pad,
                prepared.frame_probe_id,
            )
            current.prepared = None
            try:
                self._prepare_stream(slot_id, prepared.spec)
            except Exception:
                LOGGER.exception("Could not open fresh prepared rotation source", extra={"slot_id": slot_id})
            else:
                if current.prepared is not None:
                    # A connection can go silent without a terminal bus error.
                    # Give the new branch time to connect, then check it again.
                    self._schedule_prepared_refresh(slot_id, current.prepared, delay=20)
            return False

        runtime.prepared_refresh_source_id = self.GLib.timeout_add_seconds(delay, refresh)

    def _retire_branch(
        self, runtime: _SlotRuntime, source: Any, queue: Any, selector_pad: Any,
        probe_id: int | None,
    ) -> None:
        """Stop a failed RTSP branch off the main loop, then release its pads."""
        assert self._pipeline is not None
        runtime.retired_sources.append(source)
        runtime.retired_queues.append(queue)

        def stop(element: Any, _: Any) -> None:
            try:
                queue.set_state(self.Gst.State.NULL)
                element.set_state(self.Gst.State.NULL)
            except Exception:
                LOGGER.exception("Could not stop retired camera branch")

            def cleanup() -> bool:
                try:
                    if probe_id is not None:
                        queue.get_static_pad("src").remove_probe(probe_id)
                    queue.get_static_pad("src").unlink(selector_pad)
                    runtime.selector.release_request_pad(selector_pad)
                    self._pipeline.remove(source)
                    self._pipeline.remove(queue)
                except Exception:
                    LOGGER.exception("Could not remove retired camera branch")
                finally:
                    if source in runtime.retired_sources:
                        runtime.retired_sources.remove(source)
                    if queue in runtime.retired_queues:
                        runtime.retired_queues.remove(queue)
                return False

            self.GLib.idle_add(cleanup)

        source.call_async(stop, None)

    def _restart_renderer_with_cooldown(
        self, slot_id: str, reason: str, *,
        allow_healthy_others: bool = False, cooldown_seconds: int = 300,
    ) -> None:
        """Recycle exhausted decoders once, then avoid repeated wall interruptions."""
        healthy_others = sum(
            1 for other_id, health in self._health.items()
            if other_id != slot_id and health.state == HealthState.live
            and health.last_frame_monotonic
            and time.monotonic() - health.last_frame_monotonic < 8
        )
        if healthy_others and not allow_healthy_others:
            LOGGER.debug(
                "Keeping %s other live tiles while %s",
                healthy_others, reason, extra={"slot_id": slot_id},
            )
            return
        marker = Path(os.environ.get("MOSAIVUE_DATA_DIR", "/var/lib/mosaivue")) / "rotation-recovery.stamp"
        now = time.time()
        try:
            last = float(marker.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            last = 0.0
        except OSError:
            LOGGER.exception("Could not read rotation recovery marker", extra={"slot_id": slot_id})
            return
        if now - last < cooldown_seconds:
            LOGGER.debug("Renderer recovery is cooling down", extra={"slot_id": slot_id})
            return
        try:
            marker.write_text(f"{now}\n", encoding="utf-8")
        except OSError:
            LOGGER.exception("Could not write rotation recovery marker", extra={"slot_id": slot_id})
            return
        LOGGER.error("Recycling renderer after %s", reason, extra={"slot_id": slot_id})
        os._exit(75)

    def _restart_prepared(self, slot_id: str, prepared: _PreparedBranch) -> None:
        now = time.monotonic()
        if prepared.restarting or now - prepared.last_restart_monotonic < 5:
            return
        prepared.restarting = True
        prepared.last_restart_monotonic = now

        def stop_source(source: Any, _: Any) -> None:
            try:
                prepared.queue.set_state(self.Gst.State.NULL)
                self._reset_camera_source(source)
            except Exception:
                LOGGER.exception("Could not stop failed prepared stream", extra={"slot_id": slot_id})

            def resume() -> bool:
                runtime = self._slots.get(slot_id)
                if runtime and runtime.prepared is prepared:
                    prepared.restarting = False
                    self._start_live_branch(prepared.queue, prepared.source)
                return False

            self.GLib.timeout_add_seconds(1, resume)

        # A blocking RTSP state change on the GLib bus thread stalls every
        # camera. GStreamer runs this reset on a worker thread instead.
        prepared.source.call_async(stop_source, None)

    def _is_prepared_message(self, element: Any, slot_id: str) -> bool:
        runtime = self._slots.get(slot_id)
        prepared = runtime.prepared if runtime else None
        if not prepared:
            return False
        current = element
        while current is not None:
            try:
                if current == prepared.source or current == prepared.queue:
                    return True
                current = current.get_parent()
            except Exception:
                break
        return False

    def _is_retired_message(self, element: Any, slot_id: str) -> bool:
        runtime = self._slots.get(slot_id)
        retired = (*runtime.retired_sources, *runtime.retired_queues) if runtime else ()
        current = element
        while current is not None:
            try:
                if current in retired:
                    return True
                current = current.get_parent()
            except Exception:
                break
        return False

    def _is_placeholder_message(self, element: Any, slot_id: str) -> bool:
        runtime = self._slots.get(slot_id)
        placeholder = runtime.placeholder_source if runtime else None
        current = element
        while current is not None and placeholder is not None:
            try:
                if current == placeholder:
                    return True
                current = current.get_parent()
            except Exception:
                break
        return False

    def _slot_for_element(self, element: Any) -> str | None:
        # Element names include user-provided slot IDs. Substring matching
        # confuses e.g. "front" and "front-door", restarting the wrong tile.
        # Follow the actual element ancestry to one of the slot's owned nodes.
        owned: list[tuple[str, tuple[Any, ...]]] = []
        for slot_id, runtime in self._slots.items():
            nodes = tuple(
                getattr(runtime, attribute, None)
                for attribute in (
                    "selector", "placeholder_source", "placeholder_caps", "placeholder_text",
                    "queue", "convert", "cropper", "scale", "capsfilter", "title_overlay",
                    "source", "source_queue",
                )
            )
            prepared = getattr(runtime, "prepared", None)
            if prepared:
                nodes += (prepared.source, prepared.queue)
            nodes += (*getattr(runtime, "retired_sources", ()), *getattr(runtime, "retired_queues", ()))
            owned.append((slot_id, tuple(node for node in nodes if node is not None)))
        current = element
        while current is not None:
            for slot_id, nodes in owned:
                if any(current == node for node in nodes):
                    return slot_id
            try:
                current = current.get_parent()
            except Exception:
                break
        return None

    def shutdown(self) -> None:
        if self._loop is None:
            return
        try:
            self._call(self._shutdown)
        finally:
            if self._thread:
                self._thread.join(timeout=10)
            self._thread = None
            self._loop = None

    def _shutdown(self) -> None:
        if self._watchdog_source_id:
            self.GLib.source_remove(self._watchdog_source_id)
            self._watchdog_source_id = None
        if self._pipeline:
            self._pipeline.set_state(self.Gst.State.NULL)
            self._playing = False
            self._slots.clear()
            self._health.clear()
            self._pipeline = None
            self._compositor = None
            self._sink = None
            self._output_scale = None
            self._output_caps = None
        if self._loop:
            self._loop.quit()

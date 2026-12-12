"""Isolated H.264 remuxer. Uses the OS Python matching the installed GI bindings."""
import json
import sys


def main() -> None:
    import gi

    gi.require_version("Gst", "1.0")
    from gi.repository import Gio, Gst

    config = json.load(sys.stdin)
    Gst.init(None)
    pipeline = Gst.parse_launch(
        "rtspsrc name=camera ! application/x-rtp,media=video,encoding-name=H264 "
        "! rtph264depay ! h264parse config-interval=-1 ! video/x-h264,stream-format=avc,alignment=au "
        "! mp4mux fragment-duration=1000 streamable=true ! fdsink fd=1 sync=false"
    )
    camera = pipeline.get_by_name("camera")
    camera.set_property("location", config["url"])
    if config["transport"] in ("tcp", "udp"):
        camera.set_property("protocols", 4 if config["transport"] == "tcp" else 1)
    if config["ca"]:
        camera.set_property("tls-database", Gio.TlsFileDatabase.new(config["ca"]))
    try:
        pipeline.set_state(Gst.State.PLAYING)
        pipeline.get_bus().timed_pop_filtered(
            Gst.CLOCK_TIME_NONE, Gst.MessageType.ERROR | Gst.MessageType.EOS
        )
    finally:
        pipeline.set_state(Gst.State.NULL)


if __name__ == "__main__":
    main()

"""GStreamer 1.0 + GTK4 paintable video player for Tapo Viewer.

Supports both:
- Real RTSP streams (`endpoint.is_gst_pipeline == False`) via `rtspsrc` (TCP) ->
  `decodebin3` (preferring Intel VA-API `vah264dec`/`vah265dec` with automatic
  software fallback) -> `gtk4paintablesink` + optional muted-by-default audio
  branch (`audioconvert ! audioresample ! volume ! pipewiresink`).
- Validated local synthetic mock pipelines (`endpoint.is_gst_pipeline == True`)
  feeding directly into `gtk4paintablesink` (or `fakesink` in headless/CI tests).

Security, Concurrency & Battery Safety invariants:
- Never writes cached video frames to disk automatically (PNG/Texture capture
  happens strictly in memory).
- Never logs raw RTSP credentials (always scrubs credentials from URIs).
- Never auto-reconnects `CameraKind.C460_BATTERY` (prevents unintended wakeups).
- Two-lock hierarchy (`_lifecycle_lock` for control-plane transitions, `_lock`
  for pure-Python state snapshots ONLY — NEVER held across `set_state`,
  `get_state`, or pad queries) eliminates AB-BA deadlocks with GStreamer
  streaming threads.
"""

from __future__ import annotations

import logging
import re
import shlex
import threading
import time
from collections.abc import Callable
from urllib.parse import urlsplit
from typing import TYPE_CHECKING, Any

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")

from gi.repository import GLib, Gst, GstVideo  # noqa: E402

if TYPE_CHECKING:
    from gi.repository import Gdk

from tapo_viewer.contracts import (  # noqa: E402
    CameraKind,
    CameraState,
    PlaybackMetrics,
    StreamEndpoint,
)

logger = logging.getLogger(__name__)

_GST_INIT_LOCK = threading.Lock()
_GST_INITIALIZED = False

# Strict allowlist of safe local synthetic GStreamer elements for mock pipelines.
_SAFE_MOCK_ELEMENTS: frozenset[str] = frozenset(
    {
        "videotestsrc",
        "capsfilter",
        "clockoverlay",
        "textoverlay",
        "videocrop",
        "videobox",
        "videoscale",
        "videoconvert",
        "videorate",
        "queue",
        "identity",
        "audiotestsrc",
        "audioconvert",
        "audioresample",
        "volume",
    }
)

_CREDENTIAL_URL_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@"
)

_RTSP_LOWER_TRANS_TCP = 4  # GST_RTSP_LOWER_TRANS_TCP


def ensure_gst_initialized() -> None:
    """Initialize GStreamer once in a thread-safe manner."""
    global _GST_INITIALIZED
    if _GST_INITIALIZED:
        return
    with _GST_INIT_LOCK:
        if not _GST_INITIALIZED:
            Gst.init(None)
            _GST_INITIALIZED = True


def has_gdk_display() -> bool:
    """Return True when GTK4 has an active default GDK display."""
    try:
        gi.require_version("Gdk", "4.0")
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gdk, Gtk

        if not Gtk.is_initialized():
            Gtk.init_check()
        return Gdk.Display.get_default() is not None
    except Exception:
        return False


def redact_uri(uri: str) -> str:
    """Mask embedded credentials in RTSP/HTTP/Tapo URIs."""
    if not uri:
        return ""
    return _CREDENTIAL_URL_RE.sub(r"\1\2:***@", uri)


def validate_mock_pipeline(description: str) -> None:
    """Validate that a local mock GStreamer pipeline contains only safe elements.

    Raises ValueError if forbidden elements, sinks, network sources, or shell
    metacharacters are present.
    """
    if not description or not description.strip():
        raise ValueError("Mock pipeline description must not be empty")
    if any(ch in description for ch in ("\n", "\r", ";", "`", "$")):
        raise ValueError("Mock pipeline description contains forbidden characters")

    segments = [seg.strip() for seg in description.split("!") if seg.strip()]
    if not segments:
        raise ValueError("Mock pipeline description has no elements")

    for segment in segments:
        tokens = shlex.split(segment)
        if not tokens:
            continue
        head = tokens[0]
        # Caps filters look like "video/x-raw,width=640,..." or "audio/x-raw,..."
        if "/" in head and (
            head.startswith("video/")
            or head.startswith("audio/")
            or head.startswith("image/")
        ):
            continue
        if head not in _SAFE_MOCK_ELEMENTS:
            raise ValueError(
                f"Disallowed GStreamer element in mock pipeline: {head!r}"
            )


def _infer_codec_from_name(name: str) -> str:
    lower = name.lower()
    if "h265" in lower or "hevc" in lower:
        return "H.265"
    if "h264" in lower or "avc" in lower:
        return "H.264"
    if "vp9" in lower:
        return "VP9"
    if "vp8" in lower:
        return "VP8"
    if "av1" in lower:
        return "AV1"
    if "mjpeg" in lower or "jpeg" in lower:
        return "MJPEG"
    return ""


def _extract_memory_caps(caps: Gst.Caps) -> str:
    """Extract the GstCapsFeatures memory type (e.g. memory:DMABuf)."""
    if caps.get_size() == 0:
        return ""
    features = caps.get_features(0)
    if features is None:
        return "memory:SystemMemory"
    feat_str = features.to_string()
    if not feat_str or feat_str == "EMPTY":
        return "memory:SystemMemory"
    # Features may be "memory:DMABuf, meta:GstVideoOverlayComposition"
    for part in feat_str.split(","):
        token = part.strip()
        if token.startswith("memory:"):
            return token
    return "memory:SystemMemory"


def _parse_caps_fields(caps: Gst.Caps | None) -> tuple[str, str, float, str]:
    """Parse (memory_caps, resolution, fps, format) from Gst.Caps without locks."""
    if caps is None or caps.get_size() == 0:
        return "", "", 0.0, ""
    memory_caps = _extract_memory_caps(caps)
    struct = caps.get_structure(0)
    ok_w, width = struct.get_int("width")
    ok_h, height = struct.get_int("height")
    resolution = f"{width}x{height}" if (ok_w and ok_h) else ""
    ok_fps, num, den = struct.get_fraction("framerate")
    fps = round(num / den, 2) if (ok_fps and den > 0) else 0.0
    fmt = struct.get_string("format") or ""
    return memory_caps, resolution, fps, fmt


def _scan_pipeline_decoder(pipeline: Gst.Pipeline) -> str:
    """Walk a Gst.Pipeline to find its video decoder (or mock video source)."""
    fallback_source = ""
    it = pipeline.iterate_recurse()
    while True:
        res, element = it.next()
        if res != Gst.IteratorResult.OK or element is None:
            break
        factory = element.get_factory()
        if factory is None:
            continue
        fname = factory.get_name()
        klass = factory.get_metadata("klass") or ""
        if "Decoder" in klass and "Video" in klass:
            return fname
        if "Source" in klass and "Video" in klass and not fallback_source:
            fallback_source = fname
    return fallback_source


class GstCameraPlayer:
    """GStreamer 1.0 camera player exposing a GTK4 `Gdk.Paintable`.

    Bind once in GTK4 UI via `picture.set_paintable(player.paintable)`.
    The paintable remains stable across `play()`, `stop()`, and
    `switch_endpoint()` until `dispose()` is called.
    """

    def __init__(
        self,
        *,
        camera_kind: CameraKind = CameraKind.C210_WIRED,
        muted: bool = True,
        latency_ms: int = 150,
        auto_reconnect: bool | None = None,
        max_reconnect_attempts: int = 8,
        backoff_base_s: float = 1.0,
        backoff_max_s: float = 30.0,
        force_headless: bool = False,
        dispatch_on_main_loop: bool = True,
        on_state_change: Callable[[CameraState], None] | None = None,
        on_metrics_update: Callable[[PlaybackMetrics], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_first_frame: Callable[[PlaybackMetrics], None] | None = None,
        on_paintable_changed: Callable[[Gdk.Paintable | None], None] | None = None,
    ) -> None:
        ensure_gst_initialized()

        # _lifecycle_lock serializes control-plane transitions (play/stop/switch/
        # dispose/reconnect) and is NEVER acquired by GStreamer streaming threads.
        # _lock guards pure-Python state only and is NEVER held across GStreamer
        # set_state/get_state/remove calls.
        self._lifecycle_lock = threading.RLock()
        self._lock = threading.RLock()

        self._camera_kind = camera_kind
        self._muted = bool(muted)
        self._latency_ms = max(0, int(latency_ms))
        # Battery safety invariant: C460 NEVER auto-reconnects or auto-wakes.
        if camera_kind == CameraKind.C460_BATTERY:
            self._auto_reconnect = False
        else:
            self._auto_reconnect = (
                True if auto_reconnect is None else bool(auto_reconnect)
            )
        self._max_reconnect_attempts = max(0, int(max_reconnect_attempts))
        self._backoff_base_s = max(0.05, float(backoff_base_s))
        self._backoff_max_s = max(self._backoff_base_s, float(backoff_max_s))
        self._force_headless = bool(force_headless)
        self._dispatch_on_main_loop = bool(dispatch_on_main_loop)

        self.on_state_change = on_state_change
        self.on_metrics_update = on_metrics_update
        self.on_error = on_error
        self.on_first_frame = on_first_frame
        self.on_paintable_changed = on_paintable_changed

        self._pipeline: Gst.Pipeline | None = None
        self._vsink: Gst.Element | None = None
        self._gtk_sink: Gst.Element | None = None
        self._paintable: Gdk.Paintable | None = None
        self._using_headless: bool = self._force_headless
        self._volume_element: Gst.Element | None = None
        self._video_queue: Gst.Element | None = None
        self._audio_attached: bool = False
        self._buf_probe: tuple[Gst.Pad, int] | None = None
        self._evt_probe: tuple[Gst.Pad, int] | None = None

        self._state: CameraState = CameraState.SLEEPING
        self._endpoint: StreamEndpoint | None = None
        self._generation: int = 0
        self._intentional_stop: bool = False

        # Reconnect timer handles (GLib source ID or threading.Timer)
        self._reconnect_attempt: int = 0
        self._reconnect_glib_id: int | None = None
        self._reconnect_timer: threading.Timer | None = None

        # Telemetry & first-frame tracking
        self._play_started_at: float | None = None
        self._first_frame_seen: bool = False
        self._detected_decoder: str = ""
        self._detected_codec: str = ""
        self._metrics = PlaybackMetrics()

        # Initialize gtk4paintablesink eagerly if a display is already active.
        self._ensure_gtk_sink_if_possible()

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def paintable(self) -> Gdk.Paintable | None:
        """GTK4 Gdk.Paintable backed by `gtk4paintablesink`, or None if headless."""
        with self._lifecycle_lock:
            if self._paintable is None and not self._force_headless:
                self._ensure_gtk_sink_if_possible()
            return self._paintable

    @property
    def is_headless(self) -> bool:
        """True when running without a GDK display (using `fakesink`)."""
        with self._lock:
            return self._using_headless

    @property
    def state(self) -> CameraState:
        with self._lock:
            return self._state

    @property
    def muted(self) -> bool:
        with self._lock:
            return self._muted

    @property
    def camera_kind(self) -> CameraKind:
        return self._camera_kind

    @property
    def auto_reconnect(self) -> bool:
        return self._auto_reconnect

    @property
    def current_endpoint(self) -> StreamEndpoint | None:
        with self._lock:
            return self._endpoint

    # ------------------------------------------------------------------
    # Lifecycle API
    # ------------------------------------------------------------------

    def play(self, endpoint: StreamEndpoint) -> None:
        """Start playing `endpoint` (RTSP URI or validated mock pipeline)."""
        with self._lifecycle_lock:
            with self._lock:
                self._cancel_reconnect_locked()
                self._reconnect_attempt = 0
                self._endpoint = endpoint
            self._start_pipeline(endpoint)

    def switch_endpoint(self, endpoint: StreamEndpoint) -> None:
        """Smoothly switch playback to a new endpoint (e.g. SUB <-> MAIN)."""
        with self._lifecycle_lock:
            with self._lock:
                self._cancel_reconnect_locked()
                self._reconnect_attempt = 0
                self._endpoint = endpoint
            self._start_pipeline(endpoint)

    def stop(self) -> None:
        """Stop playback cleanly, set pipeline to NULL, and release references."""
        with self._lifecycle_lock:
            with self._lock:
                self._cancel_reconnect_locked()
                was_active = self._pipeline is not None or self._state not in (
                    CameraState.SLEEPING,
                )
                if was_active:
                    self._set_state_locked(CameraState.STOPPING)
            self._teardown_pipeline()
            with self._lock:
                self._endpoint = None
                self._reconnect_attempt = 0
                self._set_state_locked(CameraState.SLEEPING)

    def dispose(self) -> None:
        """Fully stop playback and release the reusable gtk4paintablesink."""
        with self._lifecycle_lock:
            self.stop()
            with self._lock:
                gtk_sink = self._gtk_sink
                self._gtk_sink = None
                had_paintable = self._paintable is not None
                self._paintable = None
            if gtk_sink is not None:
                try:
                    gtk_sink.set_state(Gst.State.NULL)
                except Exception:
                    pass
            if had_paintable:
                self._dispatch(self.on_paintable_changed, None)

    def set_muted(self, muted: bool) -> None:
        """Mute or unmute audio playback without interrupting video."""
        with self._lock:
            self._muted = bool(muted)
            vol = self._volume_element
            target = self._muted
        if vol is not None:
            try:
                vol.set_property("mute", target)
            except Exception:
                logger.debug("Failed to update volume mute property", exc_info=True)

    def toggle_mute(self) -> bool:
        """Toggle mute state and return the resulting muted boolean."""
        with self._lock:
            new_muted = not self._muted
        self.set_muted(new_muted)
        return new_muted

    def get_gst_state(self, timeout_ns: int = 0) -> Gst.State:
        """Return current GStreamer pipeline state (NULL if stopped)."""
        with self._lock:
            pipe = self._pipeline
        if pipe is None:
            return Gst.State.NULL
        _, state, _ = pipe.get_state(timeout_ns)
        return state

    # ------------------------------------------------------------------
    # Dynamic Mock PTZ Control
    # ------------------------------------------------------------------

    def update_mock_ptz(
        self, pan: float, tilt: float, label: str | None = None
    ) -> bool:
        """Shift a running mock pipeline's `ptz_crop` element to simulate PTZ.

        `pan` and `tilt` are normalized coordinates in `[-1.0, 1.0]`.
        Returns True if a live mock crop element was updated.
        """
        pan_c = max(-1.0, min(1.0, float(pan)))
        tilt_c = max(-1.0, min(1.0, float(tilt)))
        with self._lock:
            pipe = self._pipeline
        if pipe is None:
            return False
        crop = pipe.get_by_name("ptz_crop")
        if crop is None:
            return False
        # Read total horizontal/vertical crop margins currently allocated.
        total_x = int(crop.get_property("left")) + int(crop.get_property("right"))
        total_y = int(crop.get_property("top")) + int(crop.get_property("bottom"))
        if total_x > 0:
            left = int(round(((pan_c + 1.0) * 0.5) * total_x))
            left = max(0, min(total_x, left))
            # Ensure even crop offsets for YUV/I420 subsampling alignment.
            left &= ~1
            right = total_x - left
            crop.set_property("left", left)
            crop.set_property("right", right)
        if total_y > 0:
            # Positive tilt looks UP -> smaller top crop, larger bottom crop.
            top = int(round(((1.0 - tilt_c) * 0.5) * total_y))
            top = max(0, min(total_y, top))
            top &= ~1
            bottom = total_y - top
            crop.set_property("top", top)
            crop.set_property("bottom", bottom)
        if label is not None:
            hud = pipe.get_by_name("hud")
            if hud is not None:
                hud.set_property("text", label)
        return True

    # ------------------------------------------------------------------
    # Telemetry & In-Memory Frame Capture
    # ------------------------------------------------------------------

    def get_metrics(self) -> PlaybackMetrics:
        """Inspect the active GStreamer pipeline and return live PlaybackMetrics."""
        with self._lock:
            pipe = self._pipeline
            vsink = self._vsink
            generation = self._generation
            detected_decoder = self._detected_decoder

        scanned_decoder = ""
        caps: Gst.Caps | None = None
        if pipe is not None and vsink is not None:
            if not detected_decoder:
                scanned_decoder = _scan_pipeline_decoder(pipe)
            sink_pad = vsink.get_static_pad("sink")
            if sink_pad is not None:
                caps = sink_pad.get_current_caps()

        mem_caps, resolution, fps, fmt = _parse_caps_fields(caps)

        with self._lock:
            if generation == self._generation:
                self._apply_metrics_locked(
                    decoder=detected_decoder or scanned_decoder,
                    memory_caps=mem_caps,
                    resolution=resolution,
                    fps=fps,
                    fmt=fmt,
                )
            return self._copy_metrics_locked()

    def capture_frame_png_bytes(self, timeout_s: float = 3.0) -> bytes | None:
        """Capture the latest rendered video frame strictly in memory as PNG bytes.

        NEVER writes to disk. Returns None if no frame has been rendered yet.
        """
        with self._lock:
            vsink = self._vsink
            paintable = self._paintable
        if vsink is None:
            return None

        sample = None
        try:
            sample = vsink.get_property("last-sample")
        except Exception:
            logger.debug("Unable to read last-sample from sink", exc_info=True)

        if sample is not None:
            png_bytes = self._convert_sample_to_png(sample, timeout_s=timeout_s)
            if png_bytes:
                return png_bytes

        # Fallback for DMABuf/GLMemory samples when GTK paintable can snapshot
        if paintable is not None:
            try:
                texture = self._snapshot_paintable_to_texture(paintable)
                if texture is not None:
                    gbytes = texture.save_to_png_bytes()
                    return bytes(gbytes.get_data())
            except Exception:
                logger.debug("Paintable PNG fallback failed", exc_info=True)
        return None

    def capture_paintable_texture(self, timeout_s: float = 3.0) -> Gdk.Texture | None:
        """Capture the latest frame strictly in memory as a `Gdk.Texture`.

        Useful for C460's timestamped sleeping preview cache (cleared on privacy
        mode) without ever touching disk.
        """
        png_bytes = self.capture_frame_png_bytes(timeout_s=timeout_s)
        if not png_bytes:
            return None
        try:
            gi.require_version("Gdk", "4.0")
            from gi.repository import Gdk

            return Gdk.Texture.new_from_bytes(GLib.Bytes.new(png_bytes))
        except Exception:
            logger.debug("Failed to construct Gdk.Texture from PNG bytes", exc_info=True)
            return None

    # ------------------------------------------------------------------
    # Internal Pipeline Construction & Teardown (under _lifecycle_lock)
    # ------------------------------------------------------------------

    def _ensure_gtk_sink_if_possible(self) -> None:
        if self._force_headless:
            with self._lock:
                self._using_headless = True
            return
        with self._lock:
            if self._gtk_sink is not None:
                self._using_headless = False
                return
        if not has_gdk_display():
            with self._lock:
                self._using_headless = True
            return
        if Gst.ElementFactory.find("gtk4paintablesink") is None:
            with self._lock:
                self._using_headless = True
            return
        sink = Gst.ElementFactory.make("gtk4paintablesink", "tapo_gtk4_sink")
        if sink is None:
            with self._lock:
                self._using_headless = True
            return
        sink.set_property("enable-last-sample", True)
        paintable = sink.get_property("paintable")
        with self._lock:
            self._gtk_sink = sink
            self._paintable = paintable
            self._using_headless = False
        self._dispatch(self.on_paintable_changed, paintable)

    def _acquire_video_sink(self) -> Gst.Element:
        self._ensure_gtk_sink_if_possible()
        with self._lock:
            headless = self._using_headless
            gtk_sink = self._gtk_sink
        if not headless and gtk_sink is not None:
            gtk_sink.set_state(Gst.State.NULL)
            gtk_sink.set_property("enable-last-sample", True)
            return gtk_sink
        fakesink = Gst.ElementFactory.make("fakesink", "tapo_headless_sink")
        if fakesink is None:
            raise RuntimeError("GStreamer fakesink element unavailable")
        fakesink.set_property("sync", True)
        fakesink.set_property("enable-last-sample", True)
        return fakesink

    def _teardown_pipeline(self) -> None:
        """Detach pipeline state under `_lock`, then stop GStreamer unlocked.

        This strictly prevents AB-BA deadlocks between the main thread calling
        `set_state(NULL)` and streaming threads executing pad probes or bus
        callbacks.
        """
        with self._lock:
            self._intentional_stop = True
            self._generation += 1
            pipe = self._pipeline
            vsink = self._vsink
            gtk_sink = self._gtk_sink
            probes = [p for p in (self._buf_probe, self._evt_probe) if p is not None]
            self._buf_probe = None
            self._evt_probe = None
            self._pipeline = None
            self._vsink = None
            self._volume_element = None
            self._video_queue = None
            self._audio_attached = False

        # All blocking GStreamer calls run WITHOUT self._lock held.
        for pad, probe_id in probes:
            try:
                pad.remove_probe(probe_id)
            except Exception:
                pass

        if pipe is not None:
            bus = pipe.get_bus()
            if bus is not None:
                try:
                    bus.set_sync_handler(None)
                except Exception:
                    pass
            try:
                pipe.set_state(Gst.State.NULL)
                pipe.get_state(2 * Gst.SECOND)
            except Exception:
                logger.debug("Error setting pipeline to NULL", exc_info=True)
            # Detach reusable gtk4paintablesink so the old pipeline & all
            # decoders/sockets are fully released while paintable stays valid.
            if gtk_sink is not None and gtk_sink.get_parent() is pipe:
                try:
                    pipe.remove(gtk_sink)
                except Exception:
                    pass

        if vsink is not None:
            try:
                vsink.set_state(Gst.State.NULL)
            except Exception:
                pass

        with self._lock:
            self._intentional_stop = False

    def _start_pipeline(self, endpoint: StreamEndpoint) -> None:
        self._teardown_pipeline()
        with self._lock:
            generation = self._generation
            self._play_started_at = time.monotonic()
            self._first_frame_seen = False
            self._detected_decoder = ""
            self._detected_codec = ""
            self._metrics = PlaybackMetrics()
            self._set_state_locked(CameraState.CONNECTING)

        try:
            if endpoint.is_gst_pipeline:
                pipeline, vsink, vqueue, init_decoder, init_codec = (
                    self._build_mock_pipeline(endpoint, generation)
                )
            elif endpoint.uri.startswith("tcp://"):
                pipeline, vsink, vqueue, init_decoder, init_codec = (
                    self._build_tcp_mpegts_pipeline(endpoint, generation)
                )
            else:
                pipeline, vsink, vqueue, init_decoder, init_codec = (
                    self._build_rtsp_pipeline(endpoint, generation)
                )
        except Exception as exc:
            msg = self._safe_error_text(str(exc), endpoint)
            with self._lock:
                self._set_state_locked(CameraState.ERROR)
            self._dispatch(self.on_error, msg)
            return

        # Attach pad probes on the video sink for TTFF, caps, and LIVE transition.
        buf_probe: tuple[Gst.Pad, int] | None = None
        evt_probe: tuple[Gst.Pad, int] | None = None
        sink_pad = vsink.get_static_pad("sink")
        if sink_pad is not None:
            buf_probe_id = sink_pad.add_probe(
                Gst.PadProbeType.BUFFER,
                self._on_sink_buffer_probe,
                generation,
            )
            if buf_probe_id:
                buf_probe = (sink_pad, buf_probe_id)
            evt_probe_id = sink_pad.add_probe(
                Gst.PadProbeType.EVENT_DOWNSTREAM,
                self._on_sink_event_probe,
                generation,
            )
            if evt_probe_id:
                evt_probe = (sink_pad, evt_probe_id)

        pipeline.connect("deep-element-added", self._on_deep_element_added, generation)

        bus = pipeline.get_bus()
        if bus is not None:
            bus.set_sync_handler(self._on_bus_sync_message, generation)

        with self._lock:
            self._pipeline = pipeline
            self._vsink = vsink
            self._video_queue = vqueue
            self._buf_probe = buf_probe
            self._evt_probe = evt_probe
            if init_decoder:
                self._detected_decoder = init_decoder
            if init_codec:
                self._detected_codec = init_codec

        # Start GStreamer state transition WITHOUT self._lock held.
        ret = pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            msg = self._safe_error_text(
                "GStreamer pipeline failed to enter PLAYING state", endpoint
            )
            self._teardown_pipeline()
            with self._lock:
                self._handle_stream_failure_locked(msg, self._generation)

    def _build_mock_pipeline(
        self, endpoint: StreamEndpoint, generation: int
    ) -> tuple[Gst.Pipeline, Gst.Element, Gst.Element | None, str, str]:
        validate_mock_pipeline(endpoint.uri)
        desc = endpoint.uri.strip()
        # Gst.parse_bin_from_description rejects a trailing bare caps string
        # (e.g. "... ! video/x-raw,width=320") unless followed by an element.
        last_seg = desc.split("!")[-1].strip()
        if last_seg and "/" in last_seg.split()[0] and (
            last_seg.startswith("video/")
            or last_seg.startswith("audio/")
            or last_seg.startswith("image/")
        ):
            desc = f"{desc} ! identity"

        pipeline = Gst.Pipeline.new(f"tapo_mock_{generation}")
        # Parse with ghost_unlinked_pads=False so textoverlay's unused text_sink
        # pad is NOT exposed as a dangling ghost sink pad.
        src_bin = Gst.parse_bin_from_description(desc, False)
        if src_bin is None:
            raise RuntimeError("Failed to parse mock GStreamer pipeline")
        unlinked_src = src_bin.find_unlinked_pad(Gst.PadDirection.SRC)
        if unlinked_src is None:
            raise RuntimeError("Mock pipeline has no unlinked video source pad")
        ghost = Gst.GhostPad.new("src", unlinked_src)
        if not src_bin.add_pad(ghost):
            raise RuntimeError("Failed to attach source ghost pad to mock bin")

        vsink = self._acquire_video_sink()
        pipeline.add(src_bin)
        pipeline.add(vsink)
        if not src_bin.link(vsink):
            # Fallback through videoconvert if sink requires format conversion
            conv = Gst.ElementFactory.make("videoconvert", "mock_videoconvert")
            if conv is None:
                raise RuntimeError("Failed to link mock bin to video sink")
            pipeline.add(conv)
            if not (src_bin.link(conv) and conv.link(vsink)):
                raise RuntimeError("Failed to link mock bin via videoconvert to sink")

        # Record source element factory name as the synthetic decoder identity.
        decoder = _scan_pipeline_decoder(pipeline)
        return pipeline, vsink, None, decoder, "synthetic"

    def _build_rtsp_pipeline(
        self, endpoint: StreamEndpoint, generation: int
    ) -> tuple[Gst.Pipeline, Gst.Element, Gst.Element, str, str]:
        if not endpoint.uri:
            raise ValueError("RTSP endpoint URI must not be empty")
        pipeline = Gst.Pipeline.new(f"tapo_rtsp_{generation}")
        rtspsrc = Gst.ElementFactory.make("rtspsrc", "rtsp_src")
        decodebin = Gst.ElementFactory.make("decodebin3", "decoder_bin")
        video_queue = Gst.ElementFactory.make("queue", "video_queue")
        vsink = self._acquire_video_sink()

        if not all((rtspsrc, decodebin, video_queue, vsink)):
            raise RuntimeError(
                "Required GStreamer RTSP elements (rtspsrc/decodebin3/queue) unavailable"
            )

        rtspsrc.set_property("location", endpoint.uri)
        rtspsrc.set_property("latency", self._latency_ms)
        rtspsrc.set_property("protocols", _RTSP_LOWER_TRANS_TCP)
        rtspsrc.set_property("drop-on-latency", True)
        rtspsrc.set_property("tcp-timeout", 10_000_000)

        video_queue.set_property("max-size-buffers", 4)
        video_queue.set_property("leaky", 2)  # downstream leaky for low latency

        pipeline.add(rtspsrc)
        pipeline.add(decodebin)
        pipeline.add(video_queue)
        pipeline.add(vsink)

        # Direct link preserves zero-copy memory:DMABuf from vah264dec/vah265dec
        # straight into gtk4paintablesink.
        if not video_queue.link(vsink):
            conv = Gst.ElementFactory.make("videoconvert", "rtsp_videoconvert")
            if conv is None:
                raise RuntimeError("Failed to link video queue to video sink")
            pipeline.add(conv)
            if not (video_queue.link(conv) and conv.link(vsink)):
                raise RuntimeError("Failed to link video queue via videoconvert")

        rtspsrc.connect("pad-added", self._on_rtspsrc_pad_added, decodebin, generation)
        decodebin.connect("pad-added", self._on_decodebin_pad_added, pipeline, generation)

        return pipeline, vsink, video_queue, "", ""

    def _build_tcp_mpegts_pipeline(
        self, endpoint: StreamEndpoint, generation: int
    ) -> tuple[Gst.Pipeline, Gst.Element, Gst.Element, str, str]:
        """Build a loopback-only MPEG-TS pipeline for the Tapo Cloud Relay bridge."""
        parsed = urlsplit(endpoint.uri)
        host = parsed.hostname or ""
        port = parsed.port or 0
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(
                f"Refusing non-loopback TCP stream host {host!r} for security"
            )
        if port <= 0 or port > 65535:
            raise ValueError(f"Invalid loopback TCP stream port: {port}")

        pipeline = Gst.Pipeline.new(f"tapo_cloud_ts_{generation}")
        tcpsrc = Gst.ElementFactory.make("tcpclientsrc", "tcp_src")
        decodebin = Gst.ElementFactory.make("decodebin3", "decoder_bin")
        video_queue = Gst.ElementFactory.make("queue", "video_queue")
        vsink = self._acquire_video_sink()

        if not all((tcpsrc, decodebin, video_queue, vsink)):
            raise RuntimeError(
                "Required GStreamer TCP/MPEG-TS elements (tcpclientsrc/decodebin3/queue) unavailable"
            )

        tcpsrc.set_property("host", host)
        tcpsrc.set_property("port", int(port))
        tcpsrc.set_property("do-timestamp", True)

        video_queue.set_property("max-size-buffers", 4)
        video_queue.set_property("leaky", 2)

        # Live relay MPEG-TS timestamps come directly from camera wall-clock PTS;
        # disabling sink clock sync prevents startup stalls on PTS jumps.
        try:
            vsink.set_property("sync", False)
        except Exception:
            pass

        pipeline.add(tcpsrc)
        pipeline.add(decodebin)
        pipeline.add(video_queue)
        pipeline.add(vsink)

        if not tcpsrc.link(decodebin):
            raise RuntimeError("Failed to link tcpclientsrc to decodebin3")

        if not video_queue.link(vsink):
            conv = Gst.ElementFactory.make("videoconvert", "tcp_videoconvert")
            if conv is None:
                raise RuntimeError("Failed to link video queue to video sink")
            pipeline.add(conv)
            if not (video_queue.link(conv) and conv.link(vsink)):
                raise RuntimeError("Failed to link video queue via videoconvert")

        decodebin.connect("pad-added", self._on_decodebin_pad_added, pipeline, generation)
        return pipeline, vsink, video_queue, "", ""

    # ------------------------------------------------------------------
    # Dynamic Pad Linking & Element Inspection (streaming threads)
    # ------------------------------------------------------------------

    def _on_rtspsrc_pad_added(
        self,
        _src: Gst.Element,
        new_pad: Gst.Pad,
        decodebin: Gst.Element,
        generation: int,
    ) -> None:
        with self._lock:
            if generation != self._generation or self._pipeline is None:
                return
        caps = new_pad.get_current_caps() or new_pad.query_caps(None)
        if caps is not None and caps.get_size() > 0:
            struct = caps.get_structure(0)
            enc = struct.get_string("encoding-name") or ""
            inferred = _infer_codec_from_name(enc)
            if inferred:
                with self._lock:
                    if generation == self._generation:
                        self._detected_codec = inferred

        sink_pad = decodebin.get_static_pad("sink")
        if sink_pad is None or sink_pad.is_linked():
            sink_pad = decodebin.request_pad_simple("sink_%u")
        if sink_pad is None:
            sink_pad = decodebin.get_compatible_pad(new_pad, caps)
        if sink_pad is not None and not sink_pad.is_linked():
            new_pad.link(sink_pad)

    def _on_decodebin_pad_added(
        self,
        _decodebin: Gst.Element,
        new_pad: Gst.Pad,
        pipeline: Gst.Pipeline,
        generation: int,
    ) -> None:
        caps = new_pad.get_current_caps() or new_pad.query_caps(None)
        if caps is None or caps.get_size() == 0:
            return
        media_name = caps.get_structure(0).get_name()

        if media_name.startswith("video/"):
            with self._lock:
                if generation != self._generation or self._video_queue is None:
                    return
                vqueue = self._video_queue
            sink_pad = vqueue.get_static_pad("sink")
            if sink_pad is not None and not sink_pad.is_linked():
                res = new_pad.link(sink_pad)
                if res != Gst.PadLinkReturn.OK:
                    logger.warning("Video pad link returned %s", res)
            return

        if media_name.startswith("audio/"):
            with self._lock:
                if generation != self._generation or self._audio_attached:
                    return
                self._audio_attached = True
                muted = self._muted
                headless = self._using_headless

            aqueue = Gst.ElementFactory.make("queue", "audio_queue")
            aconv = Gst.ElementFactory.make("audioconvert", "audio_convert")
            aresample = Gst.ElementFactory.make("audioresample", "audio_resample")
            vol = Gst.ElementFactory.make("volume", "audio_volume")
            if headless:
                asink = Gst.ElementFactory.make("fakesink", "audio_sink")
            else:
                asink = (
                    Gst.ElementFactory.make("pipewiresink", "audio_sink")
                    or Gst.ElementFactory.make("autoaudiosink", "audio_sink")
                    or Gst.ElementFactory.make("fakesink", "audio_sink")
                )
            if not all((aqueue, aconv, aresample, vol, asink)):
                return

            vol.set_property("mute", muted)
            for el in (aqueue, aconv, aresample, vol, asink):
                pipeline.add(el)
            if not (
                aqueue.link(aconv)
                and aconv.link(aresample)
                and aresample.link(vol)
                and vol.link(asink)
            ):
                return
            for el in (aqueue, aconv, aresample, vol, asink):
                el.sync_state_with_parent()

            sink_pad = aqueue.get_static_pad("sink")
            if sink_pad is not None and not sink_pad.is_linked():
                new_pad.link(sink_pad)

            with self._lock:
                if generation == self._generation:
                    self._volume_element = vol

    def _on_deep_element_added(
        self,
        _bin: Gst.Bin,
        _sub_bin: Gst.Bin,
        element: Gst.Element,
        generation: int,
    ) -> None:
        factory = element.get_factory()
        if factory is None:
            return
        fname = factory.get_name()
        klass = factory.get_metadata("klass") or ""
        with self._lock:
            if generation != self._generation:
                return
            if "Decoder" in klass and "Video" in klass:
                self._detected_decoder = fname
                inferred = _infer_codec_from_name(fname)
                if inferred:
                    self._detected_codec = inferred
            elif not self._detected_codec:
                inferred = _infer_codec_from_name(fname)
                if inferred:
                    self._detected_codec = inferred

    def _apply_metrics_locked(
        self,
        *,
        decoder: str,
        memory_caps: str,
        resolution: str,
        fps: float,
        fmt: str,
    ) -> None:
        if decoder:
            self._metrics.decoder_element = decoder
        if memory_caps:
            self._metrics.memory_caps = memory_caps
        if resolution:
            self._metrics.resolution = resolution
        if fps > 0.0:
            self._metrics.fps = fps
        if self._detected_codec:
            self._metrics.codec = self._detected_codec
        elif self._endpoint and self._endpoint.is_gst_pipeline and fmt:
            self._metrics.codec = f"raw/{fmt}"

    def _copy_metrics_locked(self) -> PlaybackMetrics:
        m = self._metrics
        return PlaybackMetrics(
            decoder_element=m.decoder_element,
            memory_caps=m.memory_caps,
            codec=m.codec,
            resolution=m.resolution,
            fps=m.fps,
            time_to_first_frame_ms=m.time_to_first_frame_ms,
        )

    # ------------------------------------------------------------------
    # Pad Probes & Bus Handling (streaming threads — NEVER block on Gst!)
    # ------------------------------------------------------------------

    def _on_sink_buffer_probe(
        self,
        pad: Gst.Pad,
        _info: Gst.PadProbeInfo,
        generation: int,
    ) -> Gst.PadProbeReturn:
        # Read caps BEFORE acquiring self._lock (zero GStreamer calls under _lock).
        caps = pad.get_current_caps()
        mem_caps, resolution, fps, fmt = _parse_caps_fields(caps)
        now = time.monotonic()

        with self._lock:
            if generation != self._generation:
                return Gst.PadProbeReturn.REMOVE
            if self._first_frame_seen:
                self._buf_probe = None
                return Gst.PadProbeReturn.REMOVE
            self._first_frame_seen = True
            self._buf_probe = None
            self._reconnect_attempt = 0
            if self._play_started_at is not None:
                elapsed_ms = (now - self._play_started_at) * 1000.0
                self._metrics.time_to_first_frame_ms = round(elapsed_ms, 2)
            self._apply_metrics_locked(
                decoder=self._detected_decoder,
                memory_caps=mem_caps,
                resolution=resolution,
                fps=fps,
                fmt=fmt,
            )
            metrics_copy = self._copy_metrics_locked()
            self._set_state_locked(CameraState.LIVE)

        self._dispatch(self.on_first_frame, metrics_copy)
        self._dispatch(self.on_metrics_update, metrics_copy)
        return Gst.PadProbeReturn.REMOVE

    def _on_sink_event_probe(
        self,
        _pad: Gst.Pad,
        info: Gst.PadProbeInfo,
        generation: int,
    ) -> Gst.PadProbeReturn:
        event = info.get_event()
        if event is None or event.type != Gst.EventType.CAPS:
            return Gst.PadProbeReturn.OK

        caps = event.parse_caps()
        mem_caps, resolution, fps, fmt = _parse_caps_fields(caps)

        with self._lock:
            if generation != self._generation:
                return Gst.PadProbeReturn.REMOVE
            self._apply_metrics_locked(
                decoder=self._detected_decoder,
                memory_caps=mem_caps,
                resolution=resolution,
                fps=fps,
                fmt=fmt,
            )
            metrics_copy = self._copy_metrics_locked()

        self._dispatch(self.on_metrics_update, metrics_copy)
        return Gst.PadProbeReturn.OK

    def _on_bus_sync_message(
        self,
        _bus: Gst.Bus,
        message: Gst.Message,
        generation: int,
    ) -> Gst.BusSyncReply:
        mtype = message.type
        if mtype == Gst.MessageType.ERROR:
            err, _debug = message.parse_error()
            raw_msg = f"{err.message}" if err else "Unknown GStreamer error"
            with self._lock:
                if generation != self._generation or self._intentional_stop:
                    return Gst.BusSyncReply.DROP
                safe_msg = self._safe_error_text(raw_msg, self._endpoint)
            logger.warning("GStreamer error (%s): %s", self._camera_kind, safe_msg)
            self._schedule_failure_handling(safe_msg, generation)
            return Gst.BusSyncReply.DROP

        if mtype == Gst.MessageType.EOS:
            with self._lock:
                if generation != self._generation or self._intentional_stop:
                    return Gst.BusSyncReply.DROP
                safe_msg = "Stream ended unexpectedly (EOS)"
            logger.info("GStreamer EOS (%s)", self._camera_kind)
            self._schedule_failure_handling(safe_msg, generation)
            return Gst.BusSyncReply.DROP

        return Gst.BusSyncReply.PASS

    def _schedule_failure_handling(self, error_msg: str, generation: int) -> None:
        # Never set pipeline to NULL directly inside a streaming-thread sync bus callback!
        def _handle() -> bool:
            with self._lifecycle_lock:
                with self._lock:
                    if generation != self._generation or self._intentional_stop:
                        return False
                self._teardown_pipeline()
                with self._lock:
                    self._handle_stream_failure_locked(error_msg, self._generation)
            return False

        if self._dispatch_on_main_loop:
            GLib.idle_add(_handle)
        else:
            threading.Thread(target=_handle, daemon=True).start()

    def _handle_stream_failure_locked(self, error_msg: str, generation: int) -> None:
        endpoint = self._endpoint
        can_reconnect = (
            self._auto_reconnect
            and self._camera_kind != CameraKind.C460_BATTERY
            and endpoint is not None
            and self._reconnect_attempt < self._max_reconnect_attempts
        )
        if can_reconnect and endpoint is not None:
            delay_s = min(
                self._backoff_max_s,
                self._backoff_base_s * (2 ** self._reconnect_attempt),
            )
            self._reconnect_attempt += 1
            self._set_state_locked(CameraState.RECONNECTING)
            self._dispatch(self.on_error, f"{error_msg} (retrying in {delay_s:.1f}s)")
            self._schedule_reconnect_locked(delay_s, generation)
            return

        self._set_state_locked(CameraState.ERROR)
        self._dispatch(self.on_error, error_msg)

    def _schedule_reconnect_locked(self, delay_s: float, generation: int) -> None:
        self._cancel_reconnect_locked()

        def _do_reconnect() -> bool:
            with self._lifecycle_lock:
                with self._lock:
                    self._reconnect_glib_id = None
                    self._reconnect_timer = None
                    if generation != self._generation or self._endpoint is None:
                        return False
                    ep = self._endpoint
                self._start_pipeline(ep)
            return False

        if self._dispatch_on_main_loop:
            self._reconnect_glib_id = GLib.timeout_add(
                int(max(50, delay_s * 1000)), _do_reconnect
            )
        else:
            timer = threading.Timer(delay_s, _do_reconnect)
            timer.daemon = True
            self._reconnect_timer = timer
            timer.start()

    def _cancel_reconnect_locked(self) -> None:
        if self._reconnect_glib_id is not None:
            try:
                GLib.source_remove(self._reconnect_glib_id)
            except Exception:
                pass
            self._reconnect_glib_id = None
        if self._reconnect_timer is not None:
            self._reconnect_timer.cancel()
            self._reconnect_timer = None

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _set_state_locked(self, new_state: CameraState) -> None:
        if self._state == new_state:
            return
        self._state = new_state
        self._dispatch(self.on_state_change, new_state)

    def _dispatch(self, callback: Callable[..., Any] | None, *args: Any) -> None:
        if callback is None:
            return
        if self._dispatch_on_main_loop:
            def _invoke() -> bool:
                try:
                    callback(*args)
                except Exception:
                    logger.exception("Error in GstCameraPlayer callback")
                return False

            GLib.idle_add(_invoke)
        else:
            try:
                callback(*args)
            except Exception:
                logger.exception("Error in GstCameraPlayer callback")

    @staticmethod
    def _safe_error_text(text: str, endpoint: StreamEndpoint | None) -> str:
        cleaned = redact_uri(text)
        if endpoint is not None and endpoint.uri and not endpoint.is_gst_pipeline:
            replacement = endpoint.redacted_uri or redact_uri(endpoint.uri)
            cleaned = cleaned.replace(endpoint.uri, replacement)
        return cleaned

    @staticmethod
    def _convert_sample_to_png(sample: Gst.Sample, *, timeout_s: float) -> bytes | None:
        try:
            png_caps = Gst.Caps.from_string("image/png")
            converted = GstVideo.video_convert_sample(
                sample, png_caps, int(max(0.5, timeout_s) * Gst.SECOND)
            )
            if converted is None:
                return None
            buf = converted.get_buffer()
            if buf is None:
                return None
            ok, mapinfo = buf.map(Gst.MapFlags.READ)
            if not ok:
                return None
            try:
                return bytes(mapinfo.data)
            finally:
                buf.unmap(mapinfo)
        except Exception:
            logger.debug("GstVideo.video_convert_sample to PNG failed", exc_info=True)
            return None

    @staticmethod
    def _snapshot_paintable_to_texture(
        paintable: Gdk.Paintable,
    ) -> Gdk.Texture | None:
        width = paintable.get_intrinsic_width()
        height = paintable.get_intrinsic_height()
        if width <= 0 or height <= 0:
            return None
        try:
            gi.require_version("Gdk", "4.0")
            gi.require_version("Gtk", "4.0")
            gi.require_version("Gsk", "4.0")
            from gi.repository import Gdk, Gsk, Gtk
        except Exception:
            return None
        snapshot = Gtk.Snapshot.new()
        paintable.snapshot(snapshot, float(width), float(height))
        node = snapshot.to_node()
        if node is None:
            return None
        display = Gdk.Display.get_default()
        if display is None:
            return None
        # Gsk renderer snapshot is display-backed only when a surface exists;
        # kept best-effort for DMABuf frames where video_convert_sample fails.
        try:
            renderer = Gsk.CairoRenderer.new()
            renderer.realize_for_display(display)
            try:
                return renderer.render_texture(node, None)
            finally:
                renderer.unrealize()
        except Exception:
            return None


__all__ = [
    "GstCameraPlayer",
    "ensure_gst_initialized",
    "has_gdk_display",
    "redact_uri",
    "validate_mock_pipeline",
]

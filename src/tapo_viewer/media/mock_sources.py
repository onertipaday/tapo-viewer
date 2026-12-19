"""Deterministic mock cameras and Tapo C460 sleep-state simulator.

Provides realistic, zero-network synthetic GStreamer video sources for:
- Tapo C210 (Indoor wired): instant live `SUB` (640x360) and `MAIN` (1920x1080)
  pipelines with dynamic PTZ pan/tilt crop shifting, 3 presets, and privacy mode.
- Tapo C460 KIT (Outdoor battery + solar): strict on-demand wake simulator with
  injectable failure scenarios (`MockC460Scenario`), session-only battery/solar
  telemetry capture, and `wake_count` / `active_session_count` /
  `clean_teardown_count` counters for automated battery-safety assertions.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from enum import StrEnum
from typing import Any

from tapo_viewer.contracts import (
    CameraState,
    ControlAdapter,
    SessionTelemetry,
    StreamAdapter,
    StreamEndpoint,
    StreamQuality,
)


class MockCameraError(RuntimeError):
    """Base error raised by deterministic mock camera adapters."""


class MockAuthError(MockCameraError):
    """Simulated Tapo authentication / credential rejection."""


class MockEncryptedStreamError(MockCameraError):
    """Simulated zero-byte encrypted stream (reproduces X-If-Encrypt: 1)."""

    def __init__(self, message: str, *, x_if_encrypt: bool = True) -> None:
        super().__init__(message)
        self.x_if_encrypt = x_if_encrypt


class MockTeardownError(MockCameraError):
    """Simulated failure to confirm remote C460 session teardown."""


class MockC460Scenario(StrEnum):
    """Injectable deterministic scenarios for the C460 battery/solar simulator."""

    NORMAL = "normal"
    DELAYED_WAKE = "delayed_wake"
    AUTH_FAILURE = "auth_failure"
    ZERO_BYTE_ENCRYPTED = "zero_byte_encrypted"
    MID_STREAM_STALL = "mid_stream_stall"
    CANCEL_DURING_WAKE = "cancel_during_wake"
    FAILED_TEARDOWN = "failed_teardown"

    @classmethod
    def from_cli(cls, value: str) -> MockC460Scenario:
        """Map CLI shorthand (e.g. `zero_byte`, `stall`) to MockC460Scenario."""
        normalized = value.strip().lower().replace("-", "_")
        aliases = {
            "normal": cls.NORMAL,
            "delayed_wake": cls.DELAYED_WAKE,
            "delayed": cls.DELAYED_WAKE,
            "auth_failure": cls.AUTH_FAILURE,
            "auth": cls.AUTH_FAILURE,
            "zero_byte": cls.ZERO_BYTE_ENCRYPTED,
            "zero_byte_encrypted": cls.ZERO_BYTE_ENCRYPTED,
            "encrypted": cls.ZERO_BYTE_ENCRYPTED,
            "stall": cls.MID_STREAM_STALL,
            "mid_stream_stall": cls.MID_STREAM_STALL,
            "cancel": cls.CANCEL_DURING_WAKE,
            "cancel_during_wake": cls.CANCEL_DURING_WAKE,
            "failed_teardown": cls.FAILED_TEARDOWN,
            "teardown_failure": cls.FAILED_TEARDOWN,
        }
        if normalized not in aliases:
            valid = ", ".join(s.value for s in cls)
            raise ValueError(f"Unknown C460 mock scenario {value!r} (valid: {valid})")
        return aliases[normalized]


def _escape_gst_text(text: str) -> str:
    """Escape characters that would interfere with GStreamer property quoting."""
    return text.replace("\\", "").replace('"', "'").replace(";", ",").replace("`", "")


def _compute_crop_margins(
    pan: float, tilt: float, total_x: int, total_y: int
) -> tuple[int, int, int, int]:
    """Convert normalized pan/tilt in [-1, 1] into even (left, right, top, bottom)."""
    pan_c = max(-1.0, min(1.0, float(pan)))
    tilt_c = max(-1.0, min(1.0, float(tilt)))
    left = int(round(((pan_c + 1.0) * 0.5) * total_x)) & ~1
    left = max(0, min(total_x, left))
    right = total_x - left
    top = int(round(((1.0 - tilt_c) * 0.5) * total_y)) & ~1
    top = max(0, min(total_y, top))
    bottom = total_y - top
    return left, right, top, bottom


class MockC210StreamAdapter(StreamAdapter):
    """Deterministic wired indoor Tapo C210 synthetic live stream adapter."""

    def __init__(
        self,
        *,
        fps: int = 15,
        on_state_change: Callable[[CameraState], None] | None = None,
    ) -> None:
        self._fps = max(1, int(fps))
        self._state: CameraState = CameraState.SLEEPING
        self._quality: StreamQuality = StreamQuality.SUB
        self._privacy_mode: bool = False
        self._pan: float = 0.0
        self._tilt: float = 0.0
        self._active_preset_name: str | None = None
        self._on_state_change = on_state_change

    @property
    def pan(self) -> float:
        return self._pan

    @property
    def tilt(self) -> float:
        return self._tilt

    @property
    def privacy_mode(self) -> bool:
        return self._privacy_mode

    def set_ptz_offset(
        self, pan: float, tilt: float, preset_name: str | None = None
    ) -> None:
        self._pan = max(-1.0, min(1.0, float(pan)))
        self._tilt = max(-1.0, min(1.0, float(tilt)))
        self._active_preset_name = preset_name

    def set_privacy_state(self, enabled: bool) -> None:
        self._privacy_mode = bool(enabled)
        if self._privacy_mode:
            self._set_state(CameraState.PRIVACY)
        elif self._state == CameraState.PRIVACY:
            self._set_state(CameraState.SLEEPING)

    def build_hud_label(self, quality: StreamQuality) -> str:
        base = (
            "TAPO C210 · INDOOR · HD 3MP"
            if quality == StreamQuality.MAIN
            else "TAPO C210 · INDOOR · SUB 360p"
        )
        if self._active_preset_name:
            return f"{base} · {self._active_preset_name}"
        if abs(self._pan) > 0.01 or abs(self._tilt) > 0.01:
            return f"{base} · PTZ ({self._pan:+.2f}, {self._tilt:+.2f})"
        return base

    async def open_stream(self, quality: StreamQuality) -> StreamEndpoint:
        if self._privacy_mode:
            self._set_state(CameraState.PRIVACY)
            raise MockCameraError("Tapo C210 privacy mode is enabled")

        self._quality = quality
        if quality == StreamQuality.MAIN:
            src_w, src_h = 2160, 1216
            out_w, out_h = 1920, 1080
            total_x, total_y = src_w - out_w, src_h - out_h
            label = self.build_hud_label(StreamQuality.MAIN)
            redacted = "mock://tapo-c210/stream1"
        else:
            src_w, src_h = 800, 450
            out_w, out_h = 640, 360
            total_x, total_y = src_w - out_w, src_h - out_h
            label = self.build_hud_label(StreamQuality.SUB)
            redacted = "mock://tapo-c210/stream2"

        left, right, top, bottom = _compute_crop_margins(
            self._pan, self._tilt, total_x, total_y
        )
        safe_hud = _escape_gst_text(label)
        # Moving ball + wavy backdrop + live wall-clock overlay + HUD banner
        pipeline_desc = (
            f"videotestsrc name=src is-live=true pattern=ball "
            f"foreground-color=0xff34d399 background-color=0xff111827 ! "
            f"video/x-raw,format=I420,width={src_w},height={src_h},framerate={self._fps}/1 ! "
            f"videocrop name=ptz_crop left={left} right={right} top={top} bottom={bottom} ! "
            f'clockoverlay name=clock time-format="%Y-%m-%d %H:%M:%S" '
            f'halignment=right valignment=bottom xpad=14 ypad=10 shaded-background=true font-desc="Monospace 9" ! '
            f'textoverlay name=hud text="{safe_hud}" '
            f'halignment=left valignment=bottom xpad=14 ypad=10 shaded-background=true font-desc="Sans Bold 9"'
        )
        self._set_state(CameraState.LIVE)
        return StreamEndpoint(
            uri=pipeline_desc,
            is_gst_pipeline=True,
            quality=quality,
            label=label,
            redacted_uri=redacted,
        )

    async def close_stream(self) -> None:
        if self._privacy_mode:
            self._set_state(CameraState.PRIVACY)
        else:
            self._set_state(CameraState.SLEEPING)

    def get_state(self) -> CameraState:
        return self._state

    def get_last_telemetry(self) -> SessionTelemetry | None:
        # C210 is AC-powered; never reports battery telemetry.
        return None

    def _set_state(self, new_state: CameraState) -> None:
        self._state = new_state
        if self._on_state_change is not None:
            self._on_state_change(new_state)


class MockC210ControlAdapter(ControlAdapter):
    """In-process async PTZ + presets + privacy shutter simulator for Tapo C210."""

    DEFAULT_PRESETS: dict[str, tuple[str, float, float]] = {
        "1": ("Living Room", 0.0, 0.0),
        "2": ("Front Door", -0.75, 0.25),
        "3": ("Window", 0.75, -0.15),
    }

    def __init__(
        self,
        *,
        stream_adapter: MockC210StreamAdapter | None = None,
        on_ptz_change: Callable[[float, float, str | None], None] | None = None,
        on_privacy_change: Callable[[bool], None] | None = None,
        presets: dict[str, tuple[str, float, float]] | None = None,
    ) -> None:
        self._stream_adapter = stream_adapter
        self._on_ptz_change = on_ptz_change
        self._on_privacy_change = on_privacy_change
        self._presets = dict(presets or self.DEFAULT_PRESETS)

        self._pan: float = 0.0
        self._tilt: float = 0.0
        self._moving: bool = False
        self._privacy_mode: bool = False
        self._active_preset: str | None = "1"
        self.move_history: list[tuple[float, float, float]] = []

    @property
    def pan(self) -> float:
        return self._pan

    @property
    def tilt(self) -> float:
        return self._tilt

    @property
    def is_moving(self) -> bool:
        return self._moving

    @property
    def active_preset(self) -> str | None:
        return self._active_preset

    async def move_ptz(
        self, pan: float, tilt: float, duration_s: float = 0.25
    ) -> None:
        if self._privacy_mode:
            raise MockCameraError("Cannot move PTZ while privacy mode is enabled")
        self._moving = True
        # Scale step cleanly by duration_s so short taps nudge smoothly.
        scale = max(0.05, min(1.0, float(duration_s)))
        step_x = max(-1.0, min(1.0, float(pan))) * scale
        step_y = max(-1.0, min(1.0, float(tilt))) * scale
        self._pan = round(max(-1.0, min(1.0, self._pan + step_x)), 3)
        self._tilt = round(max(-1.0, min(1.0, self._tilt + step_y)), 3)
        self._active_preset = None
        self.move_history.append((self._pan, self._tilt, duration_s))
        self._sync_stream_ptz(preset_name=None)
        self._moving = False

    async def stop_ptz(self) -> None:
        self._moving = False

    async def list_presets(self) -> list[tuple[str, str]]:
        return [(pid, name) for pid, (name, _, _) in self._presets.items()]

    async def goto_preset(self, preset_id: str) -> None:
        if self._privacy_mode:
            raise MockCameraError("Cannot move to preset while privacy mode is enabled")
        if preset_id not in self._presets:
            raise KeyError(f"Unknown PTZ preset: {preset_id!r}")
        name, target_pan, target_tilt = self._presets[preset_id]
        self._pan = target_pan
        self._tilt = target_tilt
        self._active_preset = preset_id
        self._sync_stream_ptz(preset_name=name)

    async def get_privacy_mode(self) -> bool | None:
        return self._privacy_mode

    async def set_privacy_mode(self, enabled: bool) -> bool:
        self._privacy_mode = bool(enabled)
        if self._stream_adapter is not None:
            self._stream_adapter.set_privacy_state(self._privacy_mode)
        if self._on_privacy_change is not None:
            self._on_privacy_change(self._privacy_mode)
        return self._privacy_mode

    def _sync_stream_ptz(self, *, preset_name: str | None) -> None:
        if self._stream_adapter is not None:
            self._stream_adapter.set_ptz_offset(
                self._pan, self._tilt, preset_name=preset_name
            )
            label = self._stream_adapter.build_hud_label(self._stream_adapter._quality)
        else:
            label = preset_name
        if self._on_ptz_change is not None:
            self._on_ptz_change(self._pan, self._tilt, label)


class MockC460StreamAdapter(StreamAdapter):
    """Deterministic Tapo C460 KIT (battery + solar) sleep-state simulator.

    Starts strictly in `CameraState.SLEEPING` with `wake_count == 0`,
    `active_session_count == 0`, and `get_last_telemetry() is None`.
    Telemetry (`battery_percent`, `solar_charging`, `captured_at`) is populated
    ONLY when a live session successfully wakes.
    """

    def __init__(
        self,
        *,
        scenario: MockC460Scenario = MockC460Scenario.NORMAL,
        wake_delay_s: float = 1.5,
        delayed_wake_s: float = 4.5,
        stall_after_s: float = 1.5,
        fps: int = 12,
        battery_percent: int = 94,
        solar_charging: bool = True,
        main_resolution: tuple[int, int] = (3840, 2160),
        sub_resolution: tuple[int, int] = (1280, 720),
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._scenario = scenario
        self._wake_delay_s = max(0.0, float(wake_delay_s))
        self._delayed_wake_s = max(self._wake_delay_s, float(delayed_wake_s))
        self._stall_after_s = max(0.2, float(stall_after_s))
        self._fps = max(1, int(fps))
        self._battery_percent = max(0, min(100, int(battery_percent)))
        self._solar_charging = bool(solar_charging)
        self._main_resolution = main_resolution
        self._sub_resolution = sub_resolution
        self._clock = clock

        self._state: CameraState = CameraState.SLEEPING
        self._last_telemetry: SessionTelemetry | None = None
        self._waking_task: asyncio.Task[Any] | None = None
        self._cancel_requested: bool = False

        # Public counters for automated battery-safety assertions
        self.wake_count: int = 0
        self.active_session_count: int = 0
        self.clean_teardown_count: int = 0
        self.failed_teardown_count: int = 0

    @property
    def scenario(self) -> MockC460Scenario:
        return self._scenario

    def set_scenario(self, scenario: MockC460Scenario) -> None:
        self._scenario = scenario

    async def open_stream(self, quality: StreamQuality) -> StreamEndpoint:
        self._cancel_requested = False
        self._state = CameraState.WAKING
        self.wake_count += 1
        scenario = self._scenario

        try:
            if scenario == MockC460Scenario.AUTH_FAILURE:
                await asyncio.sleep(min(self._wake_delay_s, 0.2))
                self._state = CameraState.ERROR
                raise MockAuthError(
                    "Tapo C460 authentication failed: verify Tapo Cloud credentials"
                )

            if scenario == MockC460Scenario.ZERO_BYTE_ENCRYPTED:
                await asyncio.sleep(min(self._wake_delay_s, 0.25))
                self._state = CameraState.ERROR
                raise MockEncryptedStreamError(
                    "C460 stream returned 0 decoded bytes (X-If-Encrypt: 1 detected). "
                    "Use subtype=1 (720p) or update go2rtc.",
                    x_if_encrypt=True,
                )

            if scenario == MockC460Scenario.CANCEL_DURING_WAKE:
                delay = max(self._delayed_wake_s, 30.0)
            elif scenario == MockC460Scenario.DELAYED_WAKE:
                delay = self._delayed_wake_s
            else:
                delay = self._wake_delay_s

            if delay > 0:
                await asyncio.sleep(delay)

            if self._cancel_requested:
                raise asyncio.CancelledError("C460 wake cancelled by user")

        except asyncio.CancelledError:
            self._state = CameraState.SLEEPING
            self.active_session_count = 0
            self.clean_teardown_count += 1
            raise

        # Successful wake -> capture telemetry strictly during active session
        self._last_telemetry = SessionTelemetry(
            battery_percent=self._battery_percent,
            solar_charging=self._solar_charging,
            captured_at=self._clock(),
        )
        self.active_session_count = 1
        self._state = CameraState.LIVE

        return self._build_stream_endpoint(quality, scenario=scenario)

    async def close_stream(self) -> None:
        was_active_or_waking = self.active_session_count > 0 or self._state in (
            CameraState.WAKING,
            CameraState.LIVE,
            CameraState.CONNECTING,
        )
        self._cancel_requested = True

        if not was_active_or_waking:
            self._state = CameraState.SLEEPING
            return

        if (
            self._scenario == MockC460Scenario.FAILED_TEARDOWN
            and self.active_session_count > 0
        ):
            self.active_session_count = 0
            self.failed_teardown_count += 1
            self._state = CameraState.ERROR
            raise MockTeardownError(
                "C460 failed to acknowledge session teardown; camera may remain awake "
                "until its firmware idle timeout expires."
            )

        self.active_session_count = 0
        self.clean_teardown_count += 1
        self._state = CameraState.SLEEPING

    def get_state(self) -> CameraState:
        return self._state

    def get_last_telemetry(self) -> SessionTelemetry | None:
        return self._last_telemetry

    def _build_stream_endpoint(
        self, quality: StreamQuality, *, scenario: MockC460Scenario
    ) -> StreamEndpoint:
        if quality == StreamQuality.MAIN:
            width, height = self._main_resolution
            fps = min(self._fps, 10)
            res_tag = "4K MAIN" if width >= 3840 else f"{height}p MAIN"
            redacted = "mock://tapo-c460/subtype0"
        else:
            width, height = self._sub_resolution
            fps = self._fps
            res_tag = f"{height}p SUB"
            redacted = "mock://tapo-c460/subtype1"

        solar_tag = "SOLAR" if self._solar_charging else "BAT"
        hud_text = (
            f"TAPO C460 · {res_tag} · {self._battery_percent}% {solar_tag}"
        )
        safe_hud = _escape_gst_text(hud_text)

        extra_src_props = ""
        if scenario == MockC460Scenario.MID_STREAM_STALL:
            stall_buffers = max(4, int(round(self._stall_after_s * fps)))
            extra_src_props = f" num-buffers={stall_buffers}"

        pipeline_desc = (
            f"videotestsrc name=src is-live=true pattern=circular{extra_src_props} "
            f"foreground-color=0xfff59e0b background-color=0xff0f172a ! "
            f"video/x-raw,format=I420,width={width},height={height},framerate={fps}/1 ! "
            f'clockoverlay name=clock time-format="%Y-%m-%d %H:%M:%S" '
            f'halignment=right valignment=bottom xpad=16 ypad=12 shaded-background=true font-desc="Monospace 9" ! '
            f'textoverlay name=hud text="{safe_hud}" '
            f'halignment=left valignment=bottom xpad=16 ypad=12 shaded-background=true font-desc="Sans Bold 9"'
        )
        return StreamEndpoint(
            uri=pipeline_desc,
            is_gst_pipeline=True,
            quality=quality,
            label=hud_text,
            redacted_uri=redacted,
        )


def has_rtsp_server_support() -> bool:
    """Return True if GStreamer's GstRtspServer GI typelib is installed."""
    try:
        import gi

        gi.require_version("GstRtspServer", "1.0")
        from gi.repository import GstRtspServer  # noqa: F401

        return True
    except Exception:
        return False


class LocalMockRtspServer:
    """Optional loopback-only local RTSP server when GstRtspServer is available."""

    def __init__(self, *, port: int = 8554, mount_path: str = "/stream2") -> None:
        if not has_rtsp_server_support():
            raise RuntimeError(
                "GstRtspServer GI typelib is not installed; use synthetic "
                "is_gst_pipeline=True endpoints instead."
            )
        import gi

        gi.require_version("Gst", "1.0")
        gi.require_version("GstRtspServer", "1.0")
        from gi.repository import Gst, GstRtspServer

        Gst.init(None)
        self._port = int(port)
        self._mount_path = mount_path
        self._server = GstRtspServer.RTSPServer()
        self._server.set_address("127.0.0.1")
        self._server.set_service(str(self._port))
        factory = GstRtspServer.RTSPMediaFactory()
        factory.set_launch(
            "( videotestsrc is-live=true pattern=ball ! "
            "video/x-raw,width=640,height=360,framerate=15/1 ! "
            "x264enc tune=zerolatency ! rtph264pay name=pay0 pt=96 )"
        )
        factory.set_shared(True)
        self._server.get_mount_points().add_factory(self._mount_path, factory)
        self._source_id: int | None = None

    @property
    def uri(self) -> str:
        return f"rtsp://127.0.0.1:{self._port}{self._mount_path}"

    def start(self) -> int:
        self._source_id = self._server.attach(None)
        return self._source_id

    def stop(self) -> None:
        if self._source_id is not None:
            from gi.repository import GLib

            GLib.source_remove(self._source_id)
            self._source_id = None


__all__ = [
    "LocalMockRtspServer",
    "MockAuthError",
    "MockC210ControlAdapter",
    "MockC210StreamAdapter",
    "MockC460Scenario",
    "MockC460StreamAdapter",
    "MockCameraError",
    "MockEncryptedStreamError",
    "MockTeardownError",
    "has_rtsp_server_support",
]

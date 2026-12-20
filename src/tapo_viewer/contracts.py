"""Canonical data contracts and adapter interfaces for Tapo Viewer."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum


class CameraKind(StrEnum):
    """Supported Tapo camera hardware categories."""

    C210_WIRED = "c210_wired"
    C460_BATTERY = "c460_battery"


class StreamQuality(StrEnum):
    """Requested video stream profile."""

    SUB = "sub"
    MAIN = "main"


class ConnectionMode(StrEnum):
    """Transport selection policy for home LAN vs. remote Tapo Cloud Relay."""

    AUTO = "auto"
    LAN = "lan"
    CLOUD = "cloud"


class CameraState(StrEnum):
    """Lifecycle states for a camera stream or battery session."""

    SLEEPING = "sleeping"
    WAKING = "waking"
    CONNECTING = "connecting"
    LIVE = "live"
    RECONNECTING = "reconnecting"
    STOPPING = "stopping"
    ERROR = "error"
    PRIVACY = "privacy"


@dataclass(slots=True)
class CameraConfig:
    """Persistent camera configuration (never stores passwords or tokens)."""

    camera_id: str
    name: str
    kind: CameraKind
    host: str
    rtsp_port: int = 554
    onvif_port: int = 2020
    c460_adapter: str = "mock"
    c460_subtype: int = 1
    c460_session_seconds: int = 120
    c460_max_session_seconds: int = 600
    username: str = ""


@dataclass(slots=True)
class StreamEndpoint:
    """Resolved media endpoint handed to the GStreamer player."""

    uri: str = field(repr=False)
    is_gst_pipeline: bool = False
    quality: StreamQuality = StreamQuality.SUB
    label: str = ""
    redacted_uri: str = ""


@dataclass(slots=True)
class SessionTelemetry:
    """Battery/solar telemetry captured strictly during an active C460 session."""

    battery_percent: int | None = None
    solar_charging: bool | None = None
    captured_at: float | None = None


@dataclass(slots=True)
class PlaybackMetrics:
    """Live GStreamer pipeline diagnostics."""

    decoder_element: str = ""
    memory_caps: str = ""
    codec: str = ""
    resolution: str = ""
    fps: float = 0.0
    time_to_first_frame_ms: float | None = None


@dataclass(slots=True)
class SessionSnapshot:
    """Immutable-style snapshot of C460 session state for UI rendering."""

    state: CameraState
    remaining_seconds: float
    max_remaining_seconds: float
    telemetry: SessionTelemetry | None
    last_error: str | None = None
    active_endpoint: StreamEndpoint | None = None


@dataclass(slots=True)
class RecordingClip:
    """Single SD-card recording segment returned by a Tapo camera."""

    start_ts: int
    end_ts: int
    video_type: int = 2  # 1 = continuous, 2 = motion/event

    @property
    def duration_seconds(self) -> int:
        return max(0, int(self.end_ts) - int(self.start_ts))

    @property
    def is_motion(self) -> bool:
        return self.video_type != 1


class StreamAdapter(ABC):
    """Abstract media stream adapter for wired or on-demand battery cameras."""

    @abstractmethod
    async def open_stream(self, quality: StreamQuality) -> StreamEndpoint:
        """Open or prepare a media stream and return its playback endpoint."""

    @abstractmethod
    async def close_stream(self) -> None:
        """Close the active stream and release any underlying resources."""

    @abstractmethod
    def get_state(self) -> CameraState:
        """Return the adapter's current camera state."""

    @abstractmethod
    def get_last_telemetry(self) -> SessionTelemetry | None:
        """Return the last telemetry captured during an active session, if any."""


class ControlAdapter(ABC):
    """Abstract PTZ and privacy control interface (primarily for C210)."""

    @abstractmethod
    async def move_ptz(self, pan: float, tilt: float, duration_s: float = 0.25) -> None:
        """Perform a bounded pan/tilt movement."""

    @abstractmethod
    async def stop_ptz(self) -> None:
        """Stop any ongoing PTZ movement."""

    @abstractmethod
    async def list_presets(self) -> list[tuple[str, str]]:
        """List saved PTZ presets as (preset_id, name) tuples."""

    @abstractmethod
    async def goto_preset(self, preset_id: str) -> None:
        """Move camera to the specified PTZ preset."""

    @abstractmethod
    async def get_privacy_mode(self) -> bool | None:
        """Query current privacy/lens-mask mode, or None if unavailable."""

    @abstractmethod
    async def set_privacy_mode(self, enabled: bool) -> bool:
        """Enable or disable privacy/lens-mask mode and return the resulting state."""


__all__ = [
    "CameraConfig",
    "CameraKind",
    "CameraState",
    "ConnectionMode",
    "ControlAdapter",
    "PlaybackMetrics",
    "RecordingClip",
    "SessionSnapshot",
    "SessionTelemetry",
    "StreamAdapter",
    "StreamEndpoint",
    "StreamQuality",
]

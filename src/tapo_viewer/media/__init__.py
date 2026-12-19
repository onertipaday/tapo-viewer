"""Media playback and deterministic mock camera sources for Tapo Viewer."""

from tapo_viewer.media.mock_sources import (
    LocalMockRtspServer,
    MockAuthError,
    MockC210ControlAdapter,
    MockC210StreamAdapter,
    MockC460Scenario,
    MockC460StreamAdapter,
    MockCameraError,
    MockEncryptedStreamError,
    MockTeardownError,
    has_rtsp_server_support,
)
from tapo_viewer.media.player import (
    GstCameraPlayer,
    ensure_gst_initialized,
    has_gdk_display,
    redact_uri,
    validate_mock_pipeline,
)

__all__ = [
    "GstCameraPlayer",
    "LocalMockRtspServer",
    "MockAuthError",
    "MockC210ControlAdapter",
    "MockC210StreamAdapter",
    "MockC460Scenario",
    "MockC460StreamAdapter",
    "MockCameraError",
    "MockEncryptedStreamError",
    "MockTeardownError",
    "ensure_gst_initialized",
    "has_gdk_display",
    "has_rtsp_server_support",
    "redact_uri",
    "validate_mock_pipeline",
]

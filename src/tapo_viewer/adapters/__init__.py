"""Camera stream, control, discovery, and battery session-guard adapters."""

from __future__ import annotations

from tapo_viewer.adapters.c210_rtsp import (
    C210ControlAdapter,
    C210RtspAdapter,
    ControlUnavailableError,
    build_rtsp_uri,
)
from tapo_viewer.adapters.c460_go2rtc import (
    C460Go2RtcAdapter,
    allocate_ephemeral_loopback_port,
    build_go2rtc_tapo_source,
    render_go2rtc_config,
)
from tapo_viewer.adapters.c460_hybrid import C460HybridAdapter
from tapo_viewer.adapters.c460_pytapo import (
    C460PyTapoAdapter,
    PyTapoUnavailableError,
)
from tapo_viewer.adapters.c460_session import C460SessionGuard
from tapo_viewer.adapters.discovery import (
    DiscoveredCamera,
    async_discover_onvif_cameras,
    discover_onvif_cameras,
)
from tapo_viewer.adapters.tapo_cloud import (
    CloudRelayBridge,
    TapoCloudClient,
    TapoCloudControlAdapter,
    TapoCloudError,
    TapoCloudMfaRequiredError,
    TapoCloudStreamAdapter,
    create_cloud_ssl_context,
)

__all__ = [
    "C210ControlAdapter",
    "C210RtspAdapter",
    "C460Go2RtcAdapter",
    "C460HybridAdapter",
    "C460PyTapoAdapter",
    "C460SessionGuard",
    "CloudRelayBridge",
    "ControlUnavailableError",
    "DiscoveredCamera",
    "PyTapoUnavailableError",
    "TapoCloudClient",
    "TapoCloudControlAdapter",
    "TapoCloudError",
    "TapoCloudMfaRequiredError",
    "TapoCloudStreamAdapter",
    "allocate_ephemeral_loopback_port",
    "async_discover_onvif_cameras",
    "build_go2rtc_tapo_source",
    "build_rtsp_uri",
    "create_cloud_ssl_context",
    "discover_onvif_cameras",
    "render_go2rtc_config",
]

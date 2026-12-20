"""On-demand ``pytapo`` local probe & future direct stream bridge for Tapo C460.

Design invariants:
- Strictly on-demand: NEVER connects to or polls C460 in the background.
- Captures battery/solar ``SessionTelemetry`` ONLY during an active session.
- Gracefully reports when optional dependency ``pytapo`` is not installed.
- All returned metadata and error strings are scrubbed via ``redact_secrets``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from tapo_viewer.contracts import (
    CameraConfig,
    CameraState,
    SessionTelemetry,
    StreamAdapter,
    StreamEndpoint,
    StreamQuality,
)
from tapo_viewer.platform.keyring import (
    ACCOUNT_C460_CLOUD,
    CredentialStoreBase,
    redact_secrets,
)

logger = logging.getLogger(__name__)


class PyTapoUnavailableError(RuntimeError):
    """Raised when optional ``pytapo`` package is not installed."""


def _extract_telemetry_from_info(info: dict[str, Any], captured_at: float) -> SessionTelemetry:
    """Best-effort extraction of battery % and solar charging flag from Tapo info."""
    battery_pct: int | None = None
    solar_charging: bool | None = None

    def _walk(node: Any) -> None:
        nonlocal battery_pct, solar_charging
        if isinstance(node, dict):
            for key, value in node.items():
                low = str(key).lower()
                if battery_pct is None and low in {
                    "battery_percentage",
                    "battery_percent",
                    "battery",
                    "bat_percent",
                }:
                    try:
                        pct = int(value)
                        if 0 <= pct <= 100:
                            battery_pct = pct
                    except (TypeError, ValueError):
                        pass
                if solar_charging is None and low in {
                    "is_charging",
                    "charging",
                    "solar_charging",
                    "power_charging",
                    "charge_status",
                    "battery_charging",
                }:
                    if isinstance(value, bool):
                        solar_charging = value
                    elif isinstance(value, (int, float)):
                        solar_charging = bool(value)
                    elif isinstance(value, str):
                        sval = value.strip().lower()
                        if sval in {"0", "false", "off", "no", "normal", "not_charging", "discharging", "none"}:
                            solar_charging = False
                        elif sval in {"1", "true", "on", "yes", "charging", "solar", "solar_charging", "usb_charging", "fast_charging"} or "charg" in sval:
                            solar_charging = True
                if isinstance(value, (dict, list)):
                    _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(info)
    return SessionTelemetry(
        battery_percent=battery_pct,
        solar_charging=solar_charging,
        captured_at=captured_at,
    )


class C460PyTapoAdapter(StreamAdapter):
    """Replaceable on-demand ``pytapo`` adapter scaffolding for C460.

    Supports:
    - On-demand local KLAP/Tapo device handshake & telemetry capture during an
      active session (never polls while sleeping).
    - ``probe_device_info()`` for Phase 0 hardware probing.
    - Future direct local stream bridge once C460 ``pytapo`` media framing is
      validated against home hardware (currently directs live video playback to
      ``C460Go2RtcAdapter`` unless a local relay URI is provided).
    """

    def __init__(
        self,
        config: CameraConfig,
        *,
        password: str | None = None,
        credential_store: CredentialStoreBase | None = None,
        account_type: str = ACCOUNT_C460_CLOUD,
        direct_stream_uri_factory: Any | None = None,
    ) -> None:
        self._config = config
        self._explicit_password = password
        self._credential_store = credential_store
        self._account_type = account_type
        self._direct_stream_uri_factory = direct_stream_uri_factory

        self._state: CameraState = CameraState.SLEEPING
        self._client: Any | None = None
        self._last_telemetry: SessionTelemetry | None = None
        self._last_device_info: dict[str, Any] | None = None

    def _resolve_password(self) -> str:
        if self._explicit_password is not None:
            return self._explicit_password
        if self._credential_store is not None:
            stored = self._credential_store.get_password(
                self._config.camera_id,
                account_type=self._account_type,
            )
            if stored:
                return stored
        return ""

    def _connect_blocking(self) -> tuple[Any, dict[str, Any]]:
        try:
            from pytapo import Tapo  # type: ignore[import-not-found]
        except ImportError as exc:
            raise PyTapoUnavailableError(
                "Optional dependency 'pytapo' is not installed. "
                "Install it in ~/.local/share/tapo-viewer/venv (`pip install pytapo`) "
                "or use the default go2rtc C460 adapter."
            ) from exc

        host = self._config.host.strip()
        if not host:
            raise ValueError("C460 host must not be empty")
        password = self._resolve_password()
        if not password:
            raise ValueError("C460 cloud password is required for pytapo handshake")

        raw_user = self._config.username.strip()
        # Tapo local API uses "admin" + Tapo Cloud password (not the cloud email).
        user = "admin" if (not raw_user or "@" in raw_user) else raw_user
        try:
            client = Tapo(host, user, password, cloudPassword=password)
            info: dict[str, Any] = {}
            if hasattr(client, "getBasicInfo"):
                basic = client.getBasicInfo()
                if isinstance(basic, dict):
                    info["basic_info"] = basic
            for method_name in ("getBatteryInfo", "getPowerMode", "getChargingStatus"):
                fn = getattr(client, method_name, None)
                if callable(fn):
                    try:
                        res = fn()
                        if isinstance(res, dict):
                            info[method_name] = res
                    except Exception:
                        pass
            return client, info
        except PyTapoUnavailableError:
            raise
        except Exception as exc:
            safe_msg = redact_secrets(str(exc), [password])
            raise RuntimeError(f"pytapo C460 handshake failed: {safe_msg}") from None

    async def probe_device_info(self) -> dict[str, Any]:
        """Connect on-demand, read basic device + battery info, and immediately disconnect."""
        self._state = CameraState.WAKING
        try:
            client, info = await asyncio.to_thread(self._connect_blocking)
            self._client = client
            self._last_device_info = info
            self._last_telemetry = _extract_telemetry_from_info(info, time.time())
            return info
        except Exception:
            self._state = CameraState.ERROR
            raise
        finally:
            await self.close_stream()

    async def open_stream(self, quality: StreamQuality = StreamQuality.SUB) -> StreamEndpoint:
        """Open an on-demand ``pytapo`` session and capture battery/solar telemetry.

        Note: Direct raw H.264/H.265 socket bridging from ``pytapo`` is scaffolded
        behind ``direct_stream_uri_factory`` pending Phase 0 home-LAN verification.
        Without a custom factory, this validates the KLAP/Tapo session, captures
        active-session telemetry, and raises an actionable error directing the
        caller to ``C460Go2RtcAdapter``.
        """
        self._state = CameraState.WAKING
        try:
            client, info = await asyncio.to_thread(self._connect_blocking)
            self._client = client
            self._last_device_info = info
            self._last_telemetry = _extract_telemetry_from_info(info, time.time())
        except Exception:
            self._state = CameraState.ERROR
            raise

        if callable(self._direct_stream_uri_factory):
            uri = str(self._direct_stream_uri_factory(client, quality))
            redacted = redact_secrets(uri, [self._resolve_password()])
            self._state = CameraState.LIVE
            return StreamEndpoint(
                uri=uri,
                is_gst_pipeline=False,
                quality=quality,
                label=f"{self._config.name} · pytapo ({quality.value})",
                redacted_uri=redacted,
            )

        await self.close_stream()
        raise NotImplementedError(
            "Direct pytapo video stream bridging is scaffolded for Phase 0 validation; "
            "use c460_adapter='go2rtc' for live video streaming (telemetry probe succeeded)."
        )

    async def close_stream(self) -> None:
        self._state = CameraState.STOPPING
        self._client = None
        self._state = CameraState.SLEEPING

    def get_state(self) -> CameraState:
        return self._state

    def get_last_telemetry(self) -> SessionTelemetry | None:
        return self._last_telemetry


__all__ = [
    "C460PyTapoAdapter",
    "PyTapoUnavailableError",
]

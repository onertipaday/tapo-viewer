"""Hybrid Home-LAN (720p) + Tapo Cloud 4K UHD adapter for Tapo C460 KIT.

Why hybrid:
- On Home LAN, Tapo C460 FW 1.2.2 decodes ``subtype=1`` (720p) reliably via
  ephemeral local ``go2rtc``, while local ``subtype=0`` (4K) stalls due to
  firmware stream encryption/framing quirks.
- Over Tapo Cloud Relay, C460 delivers **full 4K UHD (3840x2160 H.265)**
  decoded cleanly in hardware (``nvh265dec`` / ``vah265dec``) alongside live
  ``getDeviceInfo`` battery % and solar charging telemetry.

This adapter combines the best of both worlds strictly under ``C460SessionGuard``:
- ``StreamQuality.SUB`` -> direct Home LAN ``go2rtc`` (``subtype=1``) + active-only
  battery/solar telemetry read.
- ``StreamQuality.MAIN`` -> on-demand Tapo Cloud Relay **4K UHD** (``HD``).
- Never wakes on ``__init__``, never polls in background, and immediately tears
  down whichever backend is active on ``close_stream()`` / ``close_sync()``.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from collections.abc import Callable

from tapo_viewer.contracts import (
    CameraState,
    SessionTelemetry,
    StreamAdapter,
    StreamEndpoint,
    StreamQuality,
)

logger = logging.getLogger(__name__)


class C460HybridAdapter(StreamAdapter):
    """Routes C460 SUB to local LAN ``go2rtc`` and MAIN to Tapo Cloud 4K UHD."""

    def __init__(
        self,
        *,
        lan_adapter: StreamAdapter,
        cloud_4k_adapter: StreamAdapter | None = None,
        lan_host: str = "",
        lan_wake_port: int = 8800,
        lan_check_timeout_s: float = 1.5,
        telemetry_fetcher: Callable[[], SessionTelemetry | None] | None = None,
    ) -> None:
        self._lan_adapter = lan_adapter
        self._cloud_4k_adapter = cloud_4k_adapter
        self._lan_host = lan_host.strip()
        self._lan_wake_port = int(lan_wake_port)
        self._lan_check_timeout_s = max(0.2, float(lan_check_timeout_s))
        self._telemetry_fetcher = telemetry_fetcher

        self._active_adapter: StreamAdapter | None = None
        self._state: CameraState = CameraState.SLEEPING
        self._last_telemetry: SessionTelemetry | None = None

    def _is_lan_awake_sync(self) -> bool:
        if not self._lan_host:
            return True
        try:
            with socket.create_connection(
                (self._lan_host, self._lan_wake_port),
                timeout=self._lan_check_timeout_s,
            ):
                return True
        except OSError:
            return False

    @property
    def active_backend(self) -> str:
        if self._active_adapter is None:
            return "none"
        if self._active_adapter is self._cloud_4k_adapter:
            return "cloud_4k"
        return "lan"

    async def _close_other(self, target: StreamAdapter) -> None:
        if self._active_adapter is not None and self._active_adapter is not target:
            prev = self._active_adapter
            self._active_adapter = None
            try:
                await prev.close_stream()
            except Exception:
                logger.debug("Ignoring error closing prior C460 hybrid backend", exc_info=True)

    async def _refresh_telemetry_bounded(self, timeout_s: float = 4.0) -> None:
        if self._telemetry_fetcher is None:
            return
        try:
            tel = await asyncio.wait_for(
                asyncio.to_thread(self._telemetry_fetcher),
                timeout=timeout_s,
            )
            if tel is not None:
                self._last_telemetry = tel
        except Exception:
            logger.debug("Active-session C460 telemetry read skipped/failed", exc_info=True)

    async def open_stream(self, quality: StreamQuality = StreamQuality.SUB) -> StreamEndpoint:
        use_cloud = False
        if self._cloud_4k_adapter is not None:
            if quality == StreamQuality.MAIN:
                use_cloud = True
            elif self._lan_host:
                # If the battery camera is in deep sleep and unreachable on LAN port 8800,
                # seamlessly wake & stream via Tapo Cloud Relay instead of failing with 404.
                lan_awake = await asyncio.to_thread(self._is_lan_awake_sync)
                if not lan_awake:
                    logger.info(
                        "C460 %s:%s asleep/unreachable on LAN; waking via Tapo Cloud Relay",
                        self._lan_host,
                        self._lan_wake_port,
                    )
                    use_cloud = True

        target = self._cloud_4k_adapter if use_cloud else self._lan_adapter
        assert target is not None

        await self._close_other(target)
        self._state = CameraState.WAKING

        try:
            if use_cloud:
                endpoint = await target.open_stream(quality)
                tel = target.get_last_telemetry()
                if tel is not None:
                    self._last_telemetry = tel
            else:
                # Start local LAN go2rtc and best-effort active telemetry in parallel
                # so real battery % + solar status arrives with zero extra wake latency.
                ep_task = asyncio.create_task(target.open_stream(quality))
                tel_task = asyncio.create_task(self._refresh_telemetry_bounded(timeout_s=3.5))
                try:
                    endpoint = await ep_task
                finally:
                    if not tel_task.done():
                        try:
                            await asyncio.wait_for(tel_task, timeout=1.5)
                        except Exception:
                            tel_task.cancel()
                lan_tel = target.get_last_telemetry()
                if lan_tel is not None:
                    self._last_telemetry = lan_tel
        except BaseException:
            self._state = CameraState.ERROR
            raise

        self._active_adapter = target
        self._state = CameraState.LIVE
        return endpoint

    def close_sync(self) -> None:
        """Synchronously tear down whichever backend is active."""
        self._state = CameraState.STOPPING
        adapters = [self._active_adapter, self._lan_adapter, self._cloud_4k_adapter]
        self._active_adapter = None
        seen: set[int] = set()
        try:
            for adapter in adapters:
                if adapter is None or id(adapter) in seen:
                    continue
                seen.add(id(adapter))
                close_fn = getattr(adapter, "close_sync", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        logger.debug("Error in hybrid sub-adapter close_sync", exc_info=True)
        finally:
            self._state = CameraState.SLEEPING

    async def close_stream(self) -> None:
        self._state = CameraState.STOPPING
        active = self._active_adapter
        self._active_adapter = None
        try:
            if active is not None:
                await active.close_stream()
        finally:
            self._state = CameraState.SLEEPING

    def get_state(self) -> CameraState:
        if self._active_adapter is not None:
            return self._active_adapter.get_state()
        return self._state

    def get_last_telemetry(self) -> SessionTelemetry | None:
        if self._active_adapter is not None:
            sub_tel = self._active_adapter.get_last_telemetry()
            if sub_tel is not None:
                self._last_telemetry = sub_tel
        return self._last_telemetry


__all__ = ["C460HybridAdapter"]

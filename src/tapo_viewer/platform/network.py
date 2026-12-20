"""Home-LAN vs. Outside-Home network presence detection and live change monitor.

Determines whether the workstation is currently **inside** the home network or
**outside** (mobile hotspot, office, travel, or VPN without LAN access) using:

1. Instant active Wi-Fi connection name check via ``nmcli`` (no Wi-Fi rescan).
   If ``home_wifi_ssid`` is configured and the active Wi-Fi name is known to be
   a *different* network (with no wired Ethernet active), we immediately return
   ``"cloud"`` in <50 ms without waiting for a LAN socket timeout.
2. Bounded TCP reachability probe to the wired C210 camera's LAN RTSP port to
   confirm real local reachability (handles wired Ethernet, subnet collisions on
   remote 192.168.1.x networks, and VPNs blocking LAN routes).
3. Live ``Gio.NetworkMonitor`` ``network-changed`` subscription with debouncing
   so the app automatically switches between **Inside · Home LAN** and
   **Outside · Cloud Relay** as the laptop moves between networks.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import socket
import subprocess
from collections.abc import Callable

logger = logging.getLogger(__name__)


def get_active_network_connections(*, timeout_s: float = 1.5) -> tuple[list[str], bool]:
    """Return ``(active_wifi_names, has_active_ethernet)`` via ``nmcli`` without scanning.

    Uses ``nmcli -t -f NAME,TYPE connection show --active`` which reads
    NetworkManager's in-memory state in ~15 ms without triggering a Wi-Fi scan.
    """
    nmcli = shutil.which("nmcli")
    if not nmcli:
        return [], False
    try:
        proc = subprocess.run(
            [nmcli, "-t", "-f", "NAME,TYPE", "connection", "show", "--active"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return [], False

    if proc.returncode != 0:
        return [], False

    wifi_names: list[str] = []
    has_ethernet = False
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        # nmcli escapes literal colons inside connection names as '\:'; split on last ':'
        name, conn_type = line.rsplit(":", 1)
        clean_name = name.replace("\\:", ":").strip()
        ctype = conn_type.strip().lower()
        if ctype == "802-11-wireless" and clean_name:
            wifi_names.append(clean_name)
        elif ctype == "802-3-ethernet":
            has_ethernet = True
    return wifi_names, has_ethernet


def get_current_wifi_ssid() -> str:
    """Return the first active Wi-Fi SSID/connection name, or empty string."""
    wifis, _ = get_active_network_connections()
    return wifis[0] if wifis else ""


def _tcp_reachable_sync(host: str, port: int, timeout_s: float) -> bool:
    if not host or port <= 0:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


async def detect_transport(
    *,
    c210_host: str,
    c210_port: int = 554,
    home_wifi_ssid: str = "",
    timeout_s: float = 1.0,
) -> tuple[str, str]:
    """Detect whether the workstation is inside Home LAN or outside.

    Returns ``(transport, reason)`` where ``transport`` is ``"lan"`` or ``"cloud"``.
    """
    home_ssid = home_wifi_ssid.strip()
    if home_ssid:
        wifis, has_eth = await asyncio.to_thread(get_active_network_connections)
        if wifis and not has_eth:
            if home_ssid not in wifis:
                return "cloud", f"wifi:{wifis[0]}"

    host = c210_host.strip()
    if not host:
        return "cloud", "no_lan_host"

    lan_ok = await asyncio.to_thread(_tcp_reachable_sync, host, int(c210_port), float(timeout_s))
    if lan_ok:
        return "lan", "lan_reachable"
    return "cloud", "lan_unreachable"


class NetworkChangeMonitor:
    """Subscribes to GLib ``Gio.NetworkMonitor`` ``network-changed`` events."""

    def __init__(
        self,
        on_network_changed: Callable[[bool], None],
        *,
        debounce_ms: int = 1500,
    ) -> None:
        self._callback = on_network_changed
        self._debounce_ms = max(100, int(debounce_ms))
        self._monitor = None
        self._handler_id: int | None = None
        self._debounce_id: int | None = None
        self._started = False
        self._start()

    def _start(self) -> None:
        try:
            import gi

            gi.require_version("Gio", "2.0")
            gi.require_version("GLib", "2.0")
            from gi.repository import Gio

            monitor = Gio.NetworkMonitor.get_default()
            if monitor is None:
                return
            self._monitor = monitor
            self._handler_id = monitor.connect("network-changed", self._on_changed)
            self._started = True
        except Exception:
            logger.debug("Gio.NetworkMonitor unavailable", exc_info=True)

    @property
    def active(self) -> bool:
        return self._started

    def _on_changed(self, _monitor, network_available: bool) -> None:
        try:
            from gi.repository import GLib

            if self._debounce_id is not None:
                GLib.source_remove(self._debounce_id)
                self._debounce_id = None

            def _fire() -> bool:
                self._debounce_id = None
                try:
                    self._callback(bool(network_available))
                except Exception:
                    logger.debug("NetworkChangeMonitor callback error", exc_info=True)
                return GLib.SOURCE_REMOVE

            self._debounce_id = GLib.timeout_add(self._debounce_ms, _fire)
        except Exception:
            logger.debug("Failed to schedule debounced network change", exc_info=True)

    def stop(self) -> None:
        try:
            from gi.repository import GLib

            if self._debounce_id is not None:
                GLib.source_remove(self._debounce_id)
                self._debounce_id = None
        except Exception:
            pass
        if self._monitor is not None and self._handler_id is not None:
            try:
                self._monitor.disconnect(self._handler_id)
            except Exception:
                pass
        self._handler_id = None
        self._monitor = None
        self._started = False


__all__ = [
    "NetworkChangeMonitor",
    "detect_transport",
    "get_active_network_connections",
    "get_current_wifi_ssid",
]

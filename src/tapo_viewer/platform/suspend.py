"""Systemd-logind PrepareForSleep monitor over the D-Bus system bus.

Used to immediately tear down any active battery-camera (Tapo C460) session and
stop GStreamer pipelines right before the laptop suspends, preventing stale
sessions from keeping the outdoor camera awake across lid-close/suspend.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

logger = logging.getLogger(__name__)

_LOGIND_BUS_NAME = "org.freedesktop.login1"
_LOGIND_INTERFACE = "org.freedesktop.login1.Manager"
_LOGIND_OBJECT_PATH = "/org/freedesktop/login1"
_SIGNAL_NAME = "PrepareForSleep"


class SuspendMonitor:
    """Best-effort subscriber to ``org.freedesktop.login1`` ``PrepareForSleep``.

    Fails safely without raising if GLib/Gio or the system D-Bus is unavailable
    (for example inside containers, sandboxes, or headless CI environments).
    """

    def __init__(
        self,
        on_prepare_for_sleep: Callable[[bool], None],
        *,
        auto_start: bool = True,
    ) -> None:
        self._callback = on_prepare_for_sleep
        self._connection = None
        self._subscription_id: int | None = None
        self._active: bool = False
        if auto_start:
            self.start()

    @property
    def active(self) -> bool:
        """Return ``True`` when actively subscribed to logind on the system bus."""
        return self._active

    def start(self) -> bool:
        """Subscribe to ``PrepareForSleep`` on ``Gio.BusType.SYSTEM`` (best-effort)."""
        if self._active:
            return True
        try:
            import gi

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio

            conn = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            sub_id = conn.signal_subscribe(
                _LOGIND_BUS_NAME,
                _LOGIND_INTERFACE,
                _SIGNAL_NAME,
                _LOGIND_OBJECT_PATH,
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_dbus_signal,
            )
            self._connection = conn
            self._subscription_id = int(sub_id)
            self._active = True
            logger.debug("Subscribed to logind PrepareForSleep (sub_id=%s)", sub_id)
            return True
        except Exception as exc:
            logger.debug("SuspendMonitor unavailable (system bus inaccessible): %s", exc)
            self._connection = None
            self._subscription_id = None
            self._active = False
            return False

    def _on_dbus_signal(
        self,
        _connection,
        _sender_name: str,
        _object_path: str,
        _interface_name: str,
        _signal_name: str,
        parameters,
    ) -> None:
        try:
            unpacked = parameters.unpack() if parameters is not None else ()
            going_to_sleep = bool(unpacked[0]) if unpacked else True
        except Exception as exc:
            logger.warning("Failed to unpack PrepareForSleep signal: %s", exc)
            return
        self.simulate_prepare_for_sleep(going_to_sleep)

    def simulate_prepare_for_sleep(self, going_to_sleep: bool) -> None:
        """Invoke the callback directly (used by D-Bus handler and automated tests)."""
        try:
            self._callback(bool(going_to_sleep))
        except Exception:
            logger.exception("Error in SuspendMonitor callback (going_to_sleep=%s)", going_to_sleep)

    def stop(self) -> None:
        """Unsubscribe from D-Bus signals safely (idempotent)."""
        if self._connection is not None and self._subscription_id is not None:
            try:
                self._connection.signal_unsubscribe(self._subscription_id)
            except Exception as exc:
                logger.debug("Ignoring error unsubscribing SuspendMonitor: %s", exc)
        self._subscription_id = None
        self._connection = None
        self._active = False

    def close(self) -> None:
        """Alias for :meth:`stop`."""
        self.stop()

    def __enter__(self) -> SuspendMonitor:
        return self

    def __exit__(self, *_exc_info) -> None:
        self.stop()

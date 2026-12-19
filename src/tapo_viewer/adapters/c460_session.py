"""Battery-safe single-session supervisor for Tapo C460 KIT (battery + solar).

Design invariants:
- NEVER auto-wakes or polls the C460 in the background.
- Enforces a single shared live session at any time (no duplicate streams).
- Uses an injectable monotonic clock so timeout, extension, hard-cap, and
  teardown behavior are 100% deterministic and testable without sleeping.
- Honest teardown naming: ``end_live_view()`` closes the viewer's session and
  releases the camera stream cleanly; it does NOT claim to force hardware sleep.
- Automatically tears down on countdown expiry, app exit, or
  ``on_prepare_for_sleep(True)`` (system suspend), and NEVER wakes on resume.
"""

from __future__ import annotations

import asyncio
import atexit
import logging
import time
import weakref
from collections.abc import Callable

from tapo_viewer.contracts import (
    CameraState,
    SessionSnapshot,
    SessionTelemetry,
    StreamAdapter,
    StreamEndpoint,
    StreamQuality,
)

logger = logging.getLogger(__name__)

_ACTIVE_GUARDS: weakref.WeakSet[C460SessionGuard] = weakref.WeakSet()


def _atexit_close_guards() -> None:
    for guard in list(_ACTIVE_GUARDS):
        try:
            guard.emergency_stop_sync()
        except Exception:
            pass


atexit.register(_atexit_close_guards)


class C460SessionGuard:
    """Coordinates the single on-demand live view session for a battery C460 camera."""

    def __init__(
        self,
        adapter: StreamAdapter,
        *,
        default_seconds: float = 120.0,
        max_session_seconds: float = 600.0,
        max_wake_attempts: int = 2,
        wake_timeout_seconds: float = 20.0,
        clock: Callable[[], float] = time.monotonic,
        on_state_change: Callable[[SessionSnapshot], None] | None = None,
        auto_tick: bool = True,
        tick_interval_seconds: float = 0.25,
    ) -> None:
        if default_seconds <= 0:
            raise ValueError("default_seconds must be positive")
        if max_session_seconds < default_seconds:
            raise ValueError("max_session_seconds must be >= default_seconds")
        if max_wake_attempts < 1:
            raise ValueError("max_wake_attempts must be >= 1")

        self._adapter = adapter
        self._default_seconds = float(default_seconds)
        self._max_session_seconds = float(max_session_seconds)
        self._max_wake_attempts = int(max_wake_attempts)
        self._wake_timeout_seconds = float(wake_timeout_seconds)
        self._clock = clock
        self._auto_tick = auto_tick
        self._tick_interval_seconds = max(0.05, float(tick_interval_seconds))

        self._state: CameraState = CameraState.SLEEPING
        self._active_endpoint: StreamEndpoint | None = None
        self._active_quality: StreamQuality | None = None
        self._last_telemetry: SessionTelemetry | None = None
        self._last_error: str | None = None

        self._session_started_at: float | None = None
        self._deadline: float | None = None
        self._hard_cap_deadline: float | None = None
        self._last_end_reason: str | None = None

        self._wake_task: asyncio.Task[StreamEndpoint] | None = None
        self._watcher_task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._teardown_lock: asyncio.Lock | None = None
        self._listeners: list[Callable[[SessionSnapshot], None]] = []
        if on_state_change is not None:
            self._listeners.append(on_state_change)

        _ACTIVE_GUARDS.add(self)

    @property
    def adapter(self) -> StreamAdapter:
        return self._adapter

    @property
    def state(self) -> CameraState:
        return self._state

    @property
    def default_seconds(self) -> float:
        return self._default_seconds

    @property
    def max_session_seconds(self) -> float:
        return self._max_session_seconds

    @property
    def last_end_reason(self) -> str | None:
        return self._last_end_reason

    @property
    def can_extend(self) -> bool:
        """Return True if the active LIVE session still has headroom under max cap."""
        if self._state != CameraState.LIVE or self._deadline is None or self._hard_cap_deadline is None:
            return False
        return (self._hard_cap_deadline - self._deadline) > 0.5

    def add_listener(self, callback: Callable[[SessionSnapshot], None]) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[SessionSnapshot], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def get_snapshot(self) -> SessionSnapshot:
        """Return a consistent, synchronous snapshot of the C460 session state."""
        now = self._clock()
        if self._state == CameraState.LIVE and self._deadline is not None and self._hard_cap_deadline is not None:
            remaining = max(0.0, self._deadline - now)
            max_remaining = max(0.0, self._hard_cap_deadline - now)
        elif self._state == CameraState.WAKING:
            remaining = self._default_seconds
            max_remaining = self._max_session_seconds
        else:
            remaining = 0.0
            max_remaining = 0.0

        return SessionSnapshot(
            state=self._state,
            remaining_seconds=remaining,
            max_remaining_seconds=max_remaining,
            telemetry=self._last_telemetry,
            last_error=self._last_error,
            active_endpoint=self._active_endpoint,
        )

    def _emit(self) -> SessionSnapshot:
        snap = self.get_snapshot()
        for listener in list(self._listeners):
            try:
                listener(snap)
            except Exception:
                logger.exception("Error in C460SessionGuard state listener")
        return snap

    def _capture_active_telemetry(self) -> None:
        """Read telemetry ONLY while a session is active (never when sleeping)."""
        try:
            telemetry = self._adapter.get_last_telemetry()
        except Exception:
            logger.debug("Ignoring telemetry read failure during active session", exc_info=True)
            return
        if telemetry is not None:
            self._last_telemetry = telemetry

    def _clear_timers(self) -> None:
        self._session_started_at = None
        self._deadline = None
        self._hard_cap_deadline = None

    def _stop_watcher(self) -> None:
        if self._watcher_task is not None and not self._watcher_task.done():
            self._watcher_task.cancel()
        self._watcher_task = None

    def _start_watcher(self) -> None:
        self._stop_watcher()
        if not self._auto_tick:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._loop = loop
        self._watcher_task = loop.create_task(self._watch_deadline(), name="c460-session-watcher")

    async def _watch_deadline(self) -> None:
        try:
            while self._state == CameraState.LIVE:
                if self._deadline is not None and self._clock() >= self._deadline:
                    await self.end_live_view(reason="timeout")
                    return
                await asyncio.sleep(self._tick_interval_seconds)
        except asyncio.CancelledError:
            return

    def _get_lock(self) -> asyncio.Lock:
        if self._teardown_lock is None:
            self._teardown_lock = asyncio.Lock()
        return self._teardown_lock

    async def wake_live_view(
        self,
        quality: StreamQuality = StreamQuality.SUB,
    ) -> SessionSnapshot:
        """Explicitly wake the C460 and start a bounded live-view session.

        Single-session invariant:
        - If already ``LIVE`` with the same quality, returns the current snapshot
          without opening a second stream.
        - If already ``LIVE`` with a different quality, switches quality inside
          the existing session without resetting the hard session cap.
        - If already ``WAKING``, awaits the in-flight wake attempt.
        """
        self._loop = asyncio.get_running_loop()

        if self._state == CameraState.LIVE:
            if self._active_quality == quality and self._active_endpoint is not None:
                return self.get_snapshot()
            # Quality switch inside existing session; keep existing hard cap.
            try:
                endpoint = await asyncio.wait_for(
                    self._adapter.open_stream(quality),
                    timeout=self._wake_timeout_seconds,
                )
            except Exception as exc:
                self._last_error = str(exc) or exc.__class__.__name__
                return await self._fail_to_error(self._last_error)
            self._active_endpoint = endpoint
            self._active_quality = quality
            self._capture_active_telemetry()
            return self._emit()

        if self._state == CameraState.WAKING and self._wake_task is not None:
            try:
                await self._wake_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
            return self.get_snapshot()

        self._last_error = None
        self._last_end_reason = None
        self._active_endpoint = None
        self._active_quality = quality
        self._state = CameraState.WAKING
        self._emit()

        last_exc: Exception | None = None
        for attempt in range(1, self._max_wake_attempts + 1):
            if self._state != CameraState.WAKING:
                # Cancelled while waking between attempts.
                return self.get_snapshot()

            task = asyncio.create_task(
                self._adapter.open_stream(quality),
                name=f"c460-wake-attempt-{attempt}",
            )
            self._wake_task = task
            try:
                endpoint = await asyncio.wait_for(task, timeout=self._wake_timeout_seconds)
            except asyncio.CancelledError:
                self._wake_task = None
                await self._safe_close_adapter()
                self._clear_timers()
                self._active_endpoint = None
                self._active_quality = None
                self._state = CameraState.SLEEPING
                self._last_end_reason = "wake_cancelled"
                return self._emit()
            except TimeoutError as exc:
                self._wake_task = None
                last_exc = TimeoutError(
                    f"C460 wake timed out after {self._wake_timeout_seconds:.0f}s "
                    f"(attempt {attempt}/{self._max_wake_attempts})"
                )
                logger.warning("%s", last_exc)
                await self._safe_close_adapter()
                if attempt < self._max_wake_attempts and self._state == CameraState.WAKING:
                    continue
                break
            except Exception as exc:
                self._wake_task = None
                last_exc = exc
                logger.warning(
                    "C460 wake attempt %d/%d failed: %s",
                    attempt,
                    self._max_wake_attempts,
                    exc,
                )
                await self._safe_close_adapter()
                # Do not retry obvious authentication or encrypted-stream failures.
                lowered = str(exc).lower()
                if any(tok in lowered for tok in ("auth", "credential", "password", "x-if-encrypt", "zero-byte")):
                    break
                if attempt < self._max_wake_attempts and self._state == CameraState.WAKING:
                    continue
                break
            else:
                self._wake_task = None
                if self._state != CameraState.WAKING:
                    # Cancelled just as open_stream completed: immediately close!
                    await self._safe_close_adapter()
                    self._clear_timers()
                    self._active_endpoint = None
                    self._active_quality = None
                    self._state = CameraState.SLEEPING
                    return self._emit()

                now = self._clock()
                self._session_started_at = now
                self._deadline = now + self._default_seconds
                self._hard_cap_deadline = now + self._max_session_seconds
                self._active_endpoint = endpoint
                self._active_quality = quality
                self._state = CameraState.LIVE
                self._last_error = None
                self._capture_active_telemetry()
                self._start_watcher()
                return self._emit()

        error_msg = str(last_exc) if last_exc is not None else "C460 wake failed"
        return await self._fail_to_error(error_msg)

    async def _fail_to_error(self, error_msg: str) -> SessionSnapshot:
        self._stop_watcher()
        self._clear_timers()
        self._active_endpoint = None
        self._active_quality = None
        self._last_error = error_msg
        self._state = CameraState.ERROR
        return self._emit()

    async def _safe_close_adapter(self) -> str | None:
        try:
            await self._adapter.close_stream()
            return None
        except Exception as exc:
            logger.warning("C460 adapter close_stream() failed: %s", exc)
            return str(exc) or exc.__class__.__name__

    def extend(self, extra_seconds: float = 120.0) -> SessionSnapshot:
        """Extend an active LIVE session by ``extra_seconds``, capped at ``max_session_seconds``."""
        if extra_seconds <= 0:
            raise ValueError("extra_seconds must be positive")
        if self._state != CameraState.LIVE or self._deadline is None or self._hard_cap_deadline is None:
            return self.get_snapshot()

        now = self._clock()
        base = max(self._deadline, now)
        self._deadline = min(base + float(extra_seconds), self._hard_cap_deadline)
        self._capture_active_telemetry()
        return self._emit()

    async def cancel_wake(self) -> SessionSnapshot:
        """Cancel an in-flight wake attempt cleanly and return to SLEEPING."""
        return await self.end_live_view(reason="wake_cancelled")

    async def end_live_view(self, reason: str = "user_requested") -> SessionSnapshot:
        """End the active live view (or cancel waking) and release the camera stream.

        Honest naming: this closes the local viewer session and tears down any
        on-demand stream adapter so the camera can return to sleep on its own
        firmware schedule. It never promises forced hardware sleep.
        """
        async with self._get_lock():
            self._stop_watcher()

            if self._state == CameraState.SLEEPING and self._wake_task is None:
                return self.get_snapshot()

            # Capture telemetry one final time while still active.
            if self._state == CameraState.LIVE:
                self._capture_active_telemetry()

            previous_state = self._state
            self._state = CameraState.STOPPING
            self._active_endpoint = None
            self._active_quality = None
            self._clear_timers()
            self._emit()

            if self._wake_task is not None and not self._wake_task.done():
                self._wake_task.cancel()
                try:
                    await self._wake_task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
            self._wake_task = None

            teardown_error = await self._safe_close_adapter()
            self._last_end_reason = reason

            if teardown_error is not None:
                self._last_error = (
                    f"Session teardown error ({reason}): {teardown_error}"
                )
                self._state = CameraState.ERROR
            else:
                if previous_state != CameraState.ERROR:
                    self._last_error = None
                self._state = CameraState.SLEEPING

            return self._emit()

    async def tick(self) -> SessionSnapshot:
        """Advance/check countdown against the injected clock; tear down if expired."""
        if self._state == CameraState.LIVE and self._deadline is not None:
            if self._clock() >= self._deadline:
                return await self.end_live_view(reason="timeout")
            self._capture_active_telemetry()
            return self._emit()
        return self.get_snapshot()

    def is_expired(self) -> bool:
        """Return True if currently LIVE and the injected clock reached the deadline."""
        return (
            self._state == CameraState.LIVE
            and self._deadline is not None
            and self._clock() >= self._deadline
        )

    def on_prepare_for_sleep(self, sleeping: bool) -> None:
        """Hook for ``SuspendMonitor`` (``org.freedesktop.login1`` ``PrepareForSleep``).

        - ``sleeping=True``: immediately tears down any waking or live session.
        - ``sleeping=False``: resume from suspend — strictly a no-op (never auto-wakes!).
        """
        if not sleeping:
            return
        if self._state not in {CameraState.WAKING, CameraState.LIVE, CameraState.CONNECTING}:
            return

        logger.info("System suspending (PrepareForSleep=True); ending C460 live view")
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                loop.create_task(self.end_live_view(reason="system_suspend"))
                return
            if loop.is_running():
                loop.call_soon_threadsafe(
                    lambda: loop.create_task(self.end_live_view(reason="system_suspend"))
                )
                return

        self.emergency_stop_sync(reason="system_suspend")

    def emergency_stop_sync(self, reason: str = "app_exit") -> None:
        """Best-effort synchronous teardown for ``atexit`` or non-loop suspend calls."""
        self._stop_watcher()
        self._clear_timers()
        self._active_endpoint = None
        self._active_quality = None
        if self._state == CameraState.SLEEPING:
            return
        self._last_end_reason = reason
        sync_close = getattr(self._adapter, "close_sync", None)
        if callable(sync_close):
            try:
                sync_close()
            except Exception:
                logger.debug("Adapter close_sync failed during emergency stop", exc_info=True)
        else:
            try:
                asyncio.run(self._adapter.close_stream())
            except RuntimeError:
                # An event loop is already running in this thread; schedule close on it.
                try:
                    asyncio.get_running_loop().create_task(self._adapter.close_stream())
                except Exception:
                    pass
            except Exception:
                logger.debug("Adapter close_stream failed during emergency stop", exc_info=True)
        self._state = CameraState.SLEEPING
        self._emit()


__all__ = ["C460SessionGuard"]

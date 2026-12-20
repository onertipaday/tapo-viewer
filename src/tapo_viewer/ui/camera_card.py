"""Asymmetric camera cards for Tapo C210 (indoor wired) and C460 (outdoor battery + solar)."""

from __future__ import annotations

import datetime as _dt
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gtk

from tapo_viewer.contracts import (
    CameraConfig,
    CameraState,
    SessionSnapshot,
    SessionTelemetry,
)


def format_countdown(seconds: float) -> str:
    """Format remaining seconds as M:SS (clamped at 0:00)."""
    clamped = max(0, int(round(seconds)))
    mins, secs = divmod(clamped, 60)
    return f"{mins}:{secs:02d}"


def format_clock_hhmm(timestamp: float | None) -> str:
    """Format an epoch timestamp as local HH:MM."""
    if timestamp is None:
        return ""
    return _dt.datetime.fromtimestamp(timestamp).strftime("%H:%M")


def format_telemetry_badge(telemetry: SessionTelemetry | None) -> str:
    """Build human-readable session telemetry string for C460."""
    if telemetry is None or telemetry.battery_percent is None:
        return "Sleeping · Tap to view"
    parts = [f"Battery {telemetry.battery_percent}%"]
    if telemetry.solar_charging:
        parts.append("Solar")
    if telemetry.captured_at is not None:
        parts.append(format_clock_hhmm(telemetry.captured_at))
    return " · ".join(parts)


class C460SafetyBar(Gtk.Box):
    """Always-visible top-right safety bar for active C460 live sessions.

    Displays `[● LIVE M:SS] [+2m] [End Live View]` and switches to crimson
    warning styling when fewer than 20 seconds remain.
    """

    def __init__(
        self,
        *,
        on_extend: Callable[[], None] | None = None,
        on_end_live_view: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.add_css_class("safety-bar")
        self.set_valign(Gtk.Align.START)
        self.set_halign(Gtk.Align.END)

        self._on_extend = on_extend
        self._on_end_live_view = on_end_live_view

        self._dot = Gtk.Box()
        self._dot.add_css_class("status-dot")
        self._dot.add_css_class("status-live")
        self._dot.set_valign(Gtk.Align.CENTER)
        self.append(self._dot)

        self._countdown_label = Gtk.Label(label="LIVE 2:00")
        self._countdown_label.add_css_class("safety-countdown")
        self._countdown_label.set_valign(Gtk.Align.CENTER)
        self.append(self._countdown_label)

        self._extend_btn = Gtk.Button(label="+2m")
        self._extend_btn.add_css_class("safety-extend-btn")
        self._extend_btn.set_tooltip_text("Extend live session by 2 minutes")
        self._extend_btn.connect("clicked", self._handle_extend)
        self.append(self._extend_btn)

        self._end_btn = Gtk.Button(label="End Live View")
        self._end_btn.add_css_class("safety-end-btn")
        self._end_btn.set_tooltip_text("Stop C460 stream immediately")
        self._end_btn.connect("clicked", self._handle_end)
        self.append(self._end_btn)

    @property
    def countdown_text(self) -> str:
        return self._countdown_label.get_label()

    @property
    def end_button_label(self) -> str:
        return self._end_btn.get_label() or ""

    @property
    def extend_button(self) -> Gtk.Button:
        return self._extend_btn

    @property
    def end_button(self) -> Gtk.Button:
        return self._end_btn

    def update_countdown(self, remaining_seconds: float, max_remaining_seconds: float) -> None:
        """Update displayed countdown and warning state."""
        text = f"LIVE {format_countdown(remaining_seconds)}"
        self._countdown_label.set_label(text)
        if remaining_seconds < 20.0:
            self.add_css_class("countdown-warning")
        else:
            self.remove_css_class("countdown-warning")

        can_extend = (max_remaining_seconds - remaining_seconds) >= 1.0
        self._extend_btn.set_sensitive(can_extend)

    def _handle_extend(self, _btn: Gtk.Button) -> None:
        if self._on_extend is not None:
            self._on_extend()

    def _handle_end(self, _btn: Gtk.Button) -> None:
        if self._on_end_live_view is not None:
            self._on_end_live_view()


class _BaseCameraCard(Gtk.Box):
    """Shared card frame with 16px rounded clipping, video surface, and badge."""

    def __init__(self, config: CameraConfig, subtitle: str) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.config = config
        self._subtitle = subtitle
        self._muted = True
        self._cover_mode = False
        self._state = CameraState.SLEEPING

        self.add_css_class("camera-card")
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_size_request(280, 172)

        self._overlay = Gtk.Overlay()
        self._overlay.set_hexpand(True)
        self._overlay.set_vexpand(True)
        self.append(self._overlay)

        # Base stack switches cleanly between live video and status surfaces
        self._stage_stack = Gtk.Stack()
        self._stage_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stage_stack.set_transition_duration(180)
        self._stage_stack.add_css_class("video-stage")
        self._stage_stack.set_hexpand(True)
        self._stage_stack.set_vexpand(True)
        self._overlay.set_child(self._stage_stack)

        # Live video picture surface
        self._video_picture = Gtk.Picture()
        self._video_picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self._video_picture.set_can_shrink(True)
        self._video_picture.set_hexpand(True)
        self._video_picture.set_vexpand(True)
        self._stage_stack.add_named(self._video_picture, "live")

        # Top-left translucent header badge
        self._header_badge = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        self._header_badge.add_css_class("glass-pill")
        self._header_badge.set_halign(Gtk.Align.START)
        self._header_badge.set_valign(Gtk.Align.START)
        self._header_badge.set_margin_start(12)
        self._header_badge.set_margin_top(12)

        self._status_dot = Gtk.Box()
        self._status_dot.add_css_class("status-dot")
        self._status_dot.set_valign(Gtk.Align.CENTER)
        self._header_badge.append(self._status_dot)

        self._badge_label = Gtk.Label()
        self._badge_label.add_css_class("glass-badge-title")
        self._badge_label.set_valign(Gtk.Align.CENTER)
        self._header_badge.append(self._badge_label)

        self._state_pill = Gtk.Label()
        self._state_pill.set_valign(Gtk.Align.CENTER)
        self._header_badge.append(self._state_pill)

        self._overlay.add_overlay(self._header_badge)

        # Hover quick-action bar (bottom-right)
        self._action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._action_bar.add_css_class("card-action-bar")
        self._action_bar.set_halign(Gtk.Align.END)
        self._action_bar.set_valign(Gtk.Align.END)
        self._action_bar.set_margin_end(12)
        self._action_bar.set_margin_bottom(12)
        self._action_bar.set_opacity(0.0)

        self._recordings_btn = Gtk.Button.new_from_icon_name("document-open-recent-symbolic")
        self._recordings_btn.add_css_class("card-action-btn")
        self._recordings_btn.set_tooltip_text("SD-Card Recordings (H)")
        self._action_bar.append(self._recordings_btn)

        self._snapshot_btn = Gtk.Button.new_from_icon_name("camera-photo-symbolic")
        self._snapshot_btn.add_css_class("card-action-btn")
        self._snapshot_btn.set_tooltip_text("Take Snapshot (S)")
        self._action_bar.append(self._snapshot_btn)

        self._mute_btn = Gtk.Button.new_from_icon_name("audio-volume-muted-symbolic")
        self._mute_btn.add_css_class("card-action-btn")
        self._mute_btn.set_tooltip_text("Mute / Unmute (M)")
        self._action_bar.append(self._mute_btn)

        self._fit_btn = Gtk.Button.new_from_icon_name("zoom-fit-best-symbolic")
        self._fit_btn.add_css_class("card-action-btn")
        self._fit_btn.set_tooltip_text("Toggle Fit / Fill")
        self._fit_btn.connect("clicked", self._on_toggle_fit)
        self._action_bar.append(self._fit_btn)

        self._expand_btn = Gtk.Button.new_from_icon_name("view-fullscreen-symbolic")
        self._expand_btn.add_css_class("card-action-btn")
        self._expand_btn.set_tooltip_text("Open Focus View")
        self._action_bar.append(self._expand_btn)

        self._overlay.add_overlay(self._action_bar)

        # Hover tracking to reveal quick-action bar smoothly
        motion = Gtk.EventControllerMotion()
        motion.connect("enter", self._on_pointer_enter)
        motion.connect("leave", self._on_pointer_leave)
        self.add_controller(motion)

    @property
    def video_picture(self) -> Gtk.Picture:
        return self._video_picture

    @property
    def camera_state(self) -> CameraState:
        return self._state

    @property
    def badge_text(self) -> str:
        return f"{self._badge_label.get_label()} {self._state_pill.get_label()}".strip()

    def set_paintable(self, paintable: Gdk.Paintable | None) -> None:
        """Bind a Gdk.Paintable (from GstCameraPlayer) to the live video surface."""
        self._video_picture.set_paintable(paintable)

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        icon = "audio-volume-muted-symbolic" if muted else "audio-volume-high-symbolic"
        self._mute_btn.set_icon_name(icon)
        self._mute_btn.set_tooltip_text("Unmute (M)" if muted else "Mute (M)")

    def set_content_fit_cover(self, cover: bool) -> None:
        self._cover_mode = cover
        fit = Gtk.ContentFit.COVER if cover else Gtk.ContentFit.CONTAIN
        self._video_picture.set_content_fit(fit)

    def _on_toggle_fit(self, _btn: Gtk.Button) -> None:
        self.set_content_fit_cover(not self._cover_mode)

    def _set_badge(self, state: CameraState, state_label: str) -> None:
        self._state = state
        if self._subtitle and self._subtitle.lower() not in self.config.name.lower():
            prefix = f"{self.config.name} · {self._subtitle} ·"
        else:
            prefix = f"{self.config.name} ·"
        self._badge_label.set_label(prefix)
        self._state_pill.set_label(state_label)

        for cls in ("status-live", "status-waking", "status-sleeping", "status-error", "status-privacy"):
            self._status_dot.remove_css_class(cls)
        for cls in ("status-pill-live", "status-pill-waking", "status-pill-sleeping", "status-pill-error"):
            self._state_pill.remove_css_class(cls)

        if state == CameraState.LIVE:
            self._status_dot.add_css_class("status-live")
            self._state_pill.add_css_class("status-pill-live")
        elif state in (CameraState.WAKING, CameraState.CONNECTING, CameraState.RECONNECTING, CameraState.STOPPING):
            self._status_dot.add_css_class("status-waking")
            self._state_pill.add_css_class("status-pill-waking")
        elif state == CameraState.ERROR:
            self._status_dot.add_css_class("status-error")
            self._state_pill.add_css_class("status-pill-error")
        elif state == CameraState.PRIVACY:
            self._status_dot.add_css_class("status-privacy")
            self._state_pill.add_css_class("status-pill-sleeping")
        else:
            self._status_dot.add_css_class("status-sleeping")
            self._state_pill.add_css_class("status-pill-sleeping")

    def _can_show_action_bar(self) -> bool:
        return self._state == CameraState.LIVE

    def _on_pointer_enter(self, _ctrl: Gtk.EventControllerMotion, _x: float, _y: float) -> None:
        if self._can_show_action_bar():
            self._action_bar.set_opacity(1.0)

    def _on_pointer_leave(self, _ctrl: Gtk.EventControllerMotion) -> None:
        self._action_bar.set_opacity(0.0)


class C210CameraCard(_BaseCameraCard):
    """Indoor wired Tapo C210 card with instant live preview and privacy shield."""

    def __init__(
        self,
        config: CameraConfig,
        *,
        on_expand: Callable[[], None] | None = None,
        on_snapshot: Callable[[], None] | None = None,
        on_recordings: Callable[[], None] | None = None,
        on_toggle_mute: Callable[[], None] | None = None,
        on_toggle_privacy: Callable[[bool], None] | None = None,
        on_disable_privacy: Callable[[], None] | None = None,
        on_retry: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(config, subtitle="Indoor")
        self._on_expand = on_expand
        self._on_snapshot = on_snapshot
        self._on_recordings = on_recordings
        self._on_toggle_mute = on_toggle_mute
        self._on_toggle_privacy = on_toggle_privacy
        self._on_disable_privacy = on_disable_privacy
        self._on_retry = on_retry

        # Top-right 1-click Privacy shutter toggle button
        self._privacy_btn = Gtk.ToggleButton()
        priv_btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        priv_btn_box.append(Gtk.Image.new_from_icon_name("security-high-symbolic"))
        self._privacy_btn_label = Gtk.Label(label="Privacy")
        priv_btn_box.append(self._privacy_btn_label)
        self._privacy_btn.set_child(priv_btn_box)
        self._privacy_btn.add_css_class("glass-button")
        self._privacy_btn.set_tooltip_text("Toggle C210 Privacy Shutter (P)")
        self._privacy_btn.set_halign(Gtk.Align.END)
        self._privacy_btn.set_valign(Gtk.Align.START)
        self._privacy_btn.set_margin_end(12)
        self._privacy_btn.set_margin_top(12)
        self._privacy_signal_id = self._privacy_btn.connect(
            "toggled", self._handle_privacy_toggled
        )
        self._overlay.add_overlay(self._privacy_btn)

        self._recordings_btn.connect(
            "clicked", lambda _b: self._on_recordings and self._on_recordings()
        )
        self._snapshot_btn.connect("clicked", lambda _b: self._on_snapshot and self._on_snapshot())
        self._mute_btn.connect("clicked", lambda _b: self._on_toggle_mute and self._on_toggle_mute())
        self._expand_btn.connect("clicked", lambda _b: self._on_expand and self._on_expand())
        self._expand_btn.set_tooltip_text("Open Focus View (1)")

        # Click live video surface to expand to Focus view
        click = Gtk.GestureClick()
        click.connect("released", self._on_video_clicked)
        self._video_picture.add_controller(click)

        # Connecting / buffering view
        connecting_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        connecting_box.add_css_class("sleep-backdrop")
        connecting_box.set_valign(Gtk.Align.FILL)
        connecting_box.set_halign(Gtk.Align.FILL)
        connecting_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        connecting_inner.set_valign(Gtk.Align.CENTER)
        connecting_inner.set_halign(Gtk.Align.CENTER)
        connecting_inner.set_vexpand(True)
        connecting_spinner = Adw.Spinner()
        connecting_spinner.set_size_request(36, 36)
        connecting_inner.append(connecting_spinner)
        self._connecting_label = Gtk.Label(label="Connecting to indoor stream…")
        self._connecting_label.add_css_class("sleep-subtitle")
        connecting_inner.append(self._connecting_label)
        connecting_box.append(connecting_inner)
        self._stage_stack.add_named(connecting_box, "connecting")

        # Privacy mode placeholder surface
        privacy_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        privacy_box.add_css_class("privacy-backdrop")
        privacy_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        privacy_inner.set_valign(Gtk.Align.CENTER)
        privacy_inner.set_halign(Gtk.Align.CENTER)
        privacy_inner.set_vexpand(True)
        privacy_inner.set_margin_start(20)
        privacy_inner.set_margin_end(20)

        shield_icon = Gtk.Image.new_from_icon_name("security-high-symbolic")
        shield_icon.set_pixel_size(44)
        privacy_inner.append(shield_icon)

        privacy_title = Gtk.Label(label="Privacy Mode Active")
        privacy_title.add_css_class("sleep-title")
        privacy_inner.append(privacy_title)

        self._privacy_sub = Gtk.Label(label="Camera lens is masked and live video is paused.")
        self._privacy_sub.add_css_class("sleep-subtitle")
        self._privacy_sub.set_wrap(True)
        self._privacy_sub.set_justify(Gtk.Justification.CENTER)
        privacy_inner.append(self._privacy_sub)

        self._disable_privacy_btn = Gtk.Button(label="Disable Privacy Mode")
        self._disable_privacy_btn.add_css_class("suggested-action")
        self._disable_privacy_btn.add_css_class("pill")
        self._disable_privacy_btn.set_margin_top(6)
        self._disable_privacy_btn.connect(
            "clicked", lambda _b: self._on_disable_privacy and self._on_disable_privacy()
        )
        privacy_inner.append(self._disable_privacy_btn)
        privacy_box.append(privacy_inner)
        self._stage_stack.add_named(privacy_box, "privacy")

        # Error surface
        error_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        error_box.add_css_class("error-backdrop")
        error_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        error_inner.set_valign(Gtk.Align.CENTER)
        error_inner.set_halign(Gtk.Align.CENTER)
        error_inner.set_vexpand(True)
        error_inner.set_margin_start(20)
        error_inner.set_margin_end(20)

        err_icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        err_icon.set_pixel_size(38)
        error_inner.append(err_icon)

        err_title = Gtk.Label(label="Stream Unavailable")
        err_title.add_css_class("sleep-title")
        error_inner.append(err_title)

        self._error_detail = Gtk.Label(label="Unable to reach camera.")
        self._error_detail.add_css_class("error-detail")
        self._error_detail.set_wrap(True)
        self._error_detail.set_justify(Gtk.Justification.CENTER)
        error_inner.append(self._error_detail)

        retry_btn = Gtk.Button(label="Reconnect")
        retry_btn.add_css_class("pill")
        retry_btn.set_margin_top(4)
        retry_btn.connect("clicked", lambda _b: self._on_retry and self._on_retry())
        error_inner.append(retry_btn)
        error_box.append(error_inner)
        self._stage_stack.add_named(error_box, "error")

        self.set_camera_state(CameraState.CONNECTING)

    @property
    def disable_privacy_button(self) -> Gtk.Button:
        return self._disable_privacy_btn

    @property
    def privacy_button(self) -> Gtk.ToggleButton:
        return self._privacy_btn

    @property
    def privacy_subtitle(self) -> str:
        return self._privacy_sub.get_label()

    @property
    def active_page_name(self) -> str:
        return self._stage_stack.get_visible_child_name() or ""

    def set_privacy_state(self, enabled: bool, *, auto_at_home: bool = False) -> None:
        """Synchronize the 1-click privacy toggle button and shield subtitle."""
        self._privacy_btn.handler_block(self._privacy_signal_id)
        try:
            self._privacy_btn.set_active(bool(enabled))
        finally:
            self._privacy_btn.handler_unblock(self._privacy_signal_id)
        if enabled:
            self._privacy_btn.add_css_class("toggled-active")
            self._privacy_btn_label.set_label("Privacy On")
            if auto_at_home:
                self._privacy_sub.set_label(
                    "Auto-privacy active (Home LAN). Lens is masked and recording is paused."
                )
            else:
                self._privacy_sub.set_label("Camera lens is masked and live video is paused.")
        else:
            self._privacy_btn.remove_css_class("toggled-active")
            self._privacy_btn_label.set_label("Privacy")
            self._privacy_sub.set_label("Camera lens is masked and live video is paused.")

    def _handle_privacy_toggled(self, btn: Gtk.ToggleButton) -> None:
        active = bool(btn.get_active())
        if self._on_toggle_privacy is not None:
            self._on_toggle_privacy(active)
        elif not active and self._on_disable_privacy is not None:
            self._on_disable_privacy()

    def set_camera_state(self, state: CameraState, message: str | None = None) -> None:
        if state == CameraState.LIVE:
            self._set_badge(state, "LIVE")
            self._stage_stack.set_visible_child_name("live")
        elif state == CameraState.PRIVACY:
            self._set_badge(state, "PRIVACY")
            self._action_bar.set_opacity(0.0)
            self._stage_stack.set_visible_child_name("privacy")
        elif state == CameraState.ERROR:
            self._set_badge(state, "ERROR")
            self._action_bar.set_opacity(0.0)
            if message:
                self._error_detail.set_label(message)
            self._stage_stack.set_visible_child_name("error")
        elif state == CameraState.RECONNECTING:
            self._set_badge(state, "RECONNECTING")
            self._action_bar.set_opacity(0.0)
            self._connecting_label.set_label(message or "Reconnecting to indoor stream…")
            self._stage_stack.set_visible_child_name("connecting")
        else:
            self._set_badge(state, state.value.upper())
            self._action_bar.set_opacity(0.0)
            self._connecting_label.set_label(message or "Connecting to indoor stream…")
            self._stage_stack.set_visible_child_name("connecting")

    def _on_video_clicked(
        self, _gesture: Gtk.GestureClick, _n_press: int, _x: float, _y: float
    ) -> None:
        if self._state == CameraState.LIVE and self._on_expand is not None:
            self._on_expand()


class C460CameraCard(_BaseCameraCard):
    """Outdoor battery + solar Tapo C460 card with strict Click-to-Wake UX.

    Defaults to SLEEPING on launch (never auto-wakes). Keeps a memory-only
    timestamped last frame preview that is cleared immediately when privacy
    mode is activated.
    """

    def __init__(
        self,
        config: CameraConfig,
        *,
        on_wake: Callable[[], None] | None = None,
        on_cancel_wake: Callable[[], None] | None = None,
        on_extend: Callable[[], None] | None = None,
        on_end_live_view: Callable[[], None] | None = None,
        on_expand: Callable[[], None] | None = None,
        on_snapshot: Callable[[], None] | None = None,
        on_recordings: Callable[[], None] | None = None,
        on_toggle_mute: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(config, subtitle="Outdoor")
        self._on_wake = on_wake
        self._on_cancel_wake = on_cancel_wake
        self._on_extend = on_extend
        self._on_end_live_view = on_end_live_view
        self._on_expand = on_expand
        self._on_snapshot = on_snapshot
        self._on_recordings = on_recordings
        self._on_toggle_mute = on_toggle_mute

        # Memory-only cached last frame (NEVER persisted to disk)
        self._cached_texture: Gdk.Texture | None = None
        self._cached_seen_at: float | None = None
        self._last_telemetry: SessionTelemetry | None = None

        self._recordings_btn.connect(
            "clicked", lambda _b: self._on_recordings and self._on_recordings()
        )
        self._snapshot_btn.connect("clicked", lambda _b: self._on_snapshot and self._on_snapshot())
        self._mute_btn.connect("clicked", lambda _b: self._on_toggle_mute and self._on_toggle_mute())
        self._expand_btn.connect("clicked", lambda _b: self._on_expand and self._on_expand())
        self._expand_btn.set_tooltip_text("Open Focus View (2)")

        # Click live video surface to expand to Focus view
        click = Gtk.GestureClick()
        click.connect("released", self._on_video_clicked)
        self._video_picture.add_controller(click)

        # Always-visible top-right safety bar (visible ONLY when LIVE, never auto-fades!)
        self._safety_bar = C460SafetyBar(
            on_extend=self._on_extend,
            on_end_live_view=self._on_end_live_view,
        )
        self._safety_bar.set_margin_end(12)
        self._safety_bar.set_margin_top(12)
        self._safety_bar.set_visible(False)
        self._overlay.add_overlay(self._safety_bar)

        # --- SLEEPING surface (overlay of optional memory-only cached frame + CTA) ---
        sleep_overlay = Gtk.Overlay()
        sleep_overlay.add_css_class("sleep-backdrop")
        sleep_overlay.set_hexpand(True)
        sleep_overlay.set_vexpand(True)

        self._cached_picture = Gtk.Picture()
        self._cached_picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self._cached_picture.set_can_shrink(True)
        self._cached_picture.set_visible(False)
        sleep_overlay.set_child(self._cached_picture)

        self._sleep_scrim = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._sleep_scrim.set_hexpand(True)
        self._sleep_scrim.set_vexpand(True)

        sleep_center = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sleep_center.set_valign(Gtk.Align.CENTER)
        sleep_center.set_halign(Gtk.Align.CENTER)
        sleep_center.set_vexpand(True)
        sleep_center.set_margin_start(20)
        sleep_center.set_margin_end(20)

        self._sleep_icon = Gtk.Image.new_from_icon_name("weather-clear-night-symbolic")
        self._sleep_icon.set_pixel_size(40)
        sleep_center.append(self._sleep_icon)

        self._sleep_title = Gtk.Label(label="Battery Camera Sleeping")
        self._sleep_title.add_css_class("sleep-title")
        sleep_center.append(self._sleep_title)

        self._telemetry_label = Gtk.Label(label="Sleeping · Tap to view")
        self._telemetry_label.add_css_class("telemetry-pill")
        sleep_center.append(self._telemetry_label)

        self._wake_btn = Gtk.Button(label="Wake Live View")
        self._wake_btn.add_css_class("suggested-action")
        self._wake_btn.add_css_class("pill")
        self._wake_btn.add_css_class("wake-cta-btn")
        self._wake_btn.set_margin_top(6)
        self._wake_btn.connect("clicked", lambda _b: self._on_wake and self._on_wake())
        sleep_center.append(self._wake_btn)

        self._sleep_recordings_btn = Gtk.Button(label="SD Recordings")
        self._sleep_recordings_btn.add_css_class("flat")
        self._sleep_recordings_btn.add_css_class("pill")
        self._sleep_recordings_btn.set_tooltip_text("Browse & download C460 SD-card clips (on-demand)")
        self._sleep_recordings_btn.connect(
            "clicked", lambda _b: self._on_recordings and self._on_recordings()
        )
        sleep_center.append(self._sleep_recordings_btn)

        self._sleep_scrim.append(sleep_center)
        sleep_overlay.add_overlay(self._sleep_scrim)

        # Top-right "Last seen HH:MM" pill shown ONLY when a cached frame exists
        self._last_seen_pill = Gtk.Label(label="")
        self._last_seen_pill.add_css_class("last-seen-pill")
        self._last_seen_pill.set_halign(Gtk.Align.END)
        self._last_seen_pill.set_valign(Gtk.Align.START)
        self._last_seen_pill.set_margin_end(12)
        self._last_seen_pill.set_margin_top(12)
        self._last_seen_pill.set_visible(False)
        sleep_overlay.add_overlay(self._last_seen_pill)

        self._stage_stack.add_named(sleep_overlay, "sleeping")

        # --- WAKING surface ---
        waking_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        waking_box.add_css_class("sleep-backdrop")
        waking_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        waking_inner.set_valign(Gtk.Align.CENTER)
        waking_inner.set_halign(Gtk.Align.CENTER)
        waking_inner.set_vexpand(True)

        self._waking_spinner = Adw.Spinner()
        self._waking_spinner.set_size_request(40, 40)
        waking_inner.append(self._waking_spinner)

        self._waking_label = Gtk.Label(label="Waking camera…")
        self._waking_label.add_css_class("sleep-title")
        waking_inner.append(self._waking_label)

        waking_hint = Gtk.Label(label="Battery camera wakes on demand (2–6s on LAN)")
        waking_hint.add_css_class("sleep-subtitle")
        waking_inner.append(waking_hint)

        self._cancel_btn = Gtk.Button(label="Cancel")
        self._cancel_btn.add_css_class("pill")
        self._cancel_btn.set_margin_top(4)
        self._cancel_btn.connect(
            "clicked", lambda _b: self._on_cancel_wake and self._on_cancel_wake()
        )
        waking_inner.append(self._cancel_btn)

        waking_box.append(waking_inner)
        self._stage_stack.add_named(waking_box, "waking")

        # --- ERROR surface ---
        error_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        error_box.add_css_class("error-backdrop")
        error_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        error_inner.set_valign(Gtk.Align.CENTER)
        error_inner.set_halign(Gtk.Align.CENTER)
        error_inner.set_vexpand(True)
        error_inner.set_margin_start(20)
        error_inner.set_margin_end(20)

        err_icon = Gtk.Image.new_from_icon_name("dialog-error-symbolic")
        err_icon.set_pixel_size(38)
        error_inner.append(err_icon)

        err_title = Gtk.Label(label="Live View Failed")
        err_title.add_css_class("sleep-title")
        error_inner.append(err_title)

        self._error_label = Gtk.Label(label="Could not wake outdoor camera.")
        self._error_label.add_css_class("error-detail")
        self._error_label.set_wrap(True)
        self._error_label.set_justify(Gtk.Justification.CENTER)
        error_inner.append(self._error_label)

        err_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        err_actions.set_halign(Gtk.Align.CENTER)
        err_actions.set_margin_top(4)

        retry_btn = Gtk.Button(label="Wake Live View")
        retry_btn.add_css_class("suggested-action")
        retry_btn.add_css_class("pill")
        retry_btn.connect("clicked", lambda _b: self._on_wake and self._on_wake())
        err_actions.append(retry_btn)

        dismiss_btn = Gtk.Button(label="Dismiss")
        dismiss_btn.add_css_class("pill")
        dismiss_btn.connect("clicked", lambda _b: self._return_to_sleeping())
        err_actions.append(dismiss_btn)

        error_inner.append(err_actions)
        error_box.append(error_inner)
        self._stage_stack.add_named(error_box, "error")

        # Start strictly in SLEEPING state (NEVER auto-wake)
        self._set_badge(CameraState.SLEEPING, "SLEEPING")
        self._stage_stack.set_visible_child_name("sleeping")

    @property
    def safety_bar(self) -> C460SafetyBar:
        return self._safety_bar

    @property
    def wake_button(self) -> Gtk.Button:
        return self._wake_btn

    @property
    def cancel_button(self) -> Gtk.Button:
        return self._cancel_btn

    @property
    def active_page_name(self) -> str:
        return self._stage_stack.get_visible_child_name() or ""

    @property
    def has_cached_frame(self) -> bool:
        return self._cached_texture is not None

    @property
    def last_seen_text(self) -> str:
        return self._last_seen_pill.get_label()

    @property
    def telemetry_text(self) -> str:
        return self._telemetry_label.get_label()

    def set_cached_frame(self, texture: Gdk.Texture | None, seen_at: float | None = None) -> None:
        """Store a memory-only preview frame with timestamp (never written to disk)."""
        self._cached_texture = texture
        self._cached_seen_at = seen_at
        if texture is not None:
            self._cached_picture.set_paintable(texture)
            self._cached_picture.set_visible(True)
            self._sleep_scrim.add_css_class("sleep-scrim")
            self._sleep_icon.set_visible(False)
            ts_str = format_clock_hhmm(seen_at) if seen_at is not None else "--:--"
            self._last_seen_pill.set_label(f"Last seen {ts_str}")
            self._last_seen_pill.set_visible(True)
        else:
            self._cached_picture.set_paintable(None)
            self._cached_picture.set_visible(False)
            self._sleep_scrim.remove_css_class("sleep-scrim")
            self._sleep_icon.set_visible(True)
            self._last_seen_pill.set_label("")
            self._last_seen_pill.set_visible(False)

    def clear_cached_frame(self) -> None:
        """Immediately purge the memory-only cached frame (e.g. when privacy mode activates)."""
        self.set_cached_frame(None, None)

    def apply_session_snapshot(self, snapshot: SessionSnapshot) -> None:
        """Update C460 card UI from a C460SessionGuard snapshot."""
        if snapshot.telemetry is not None:
            self._last_telemetry = snapshot.telemetry
        self._telemetry_label.set_label(format_telemetry_badge(self._last_telemetry))

        state = snapshot.state
        if state == CameraState.LIVE:
            self._set_badge(state, "LIVE")
            self._safety_bar.update_countdown(
                snapshot.remaining_seconds, snapshot.max_remaining_seconds
            )
            self._safety_bar.set_visible(True)
            self._stage_stack.set_visible_child_name("live")
        elif state in (CameraState.WAKING, CameraState.CONNECTING):
            self._set_badge(state, "WAKING")
            self._safety_bar.set_visible(False)
            self._action_bar.set_opacity(0.0)
            self._waking_label.set_label(
                "Waking camera…" if state == CameraState.WAKING else "Connecting stream…"
            )
            self._stage_stack.set_visible_child_name("waking")
        elif state == CameraState.STOPPING:
            self._set_badge(state, "STOPPING")
            self._safety_bar.set_visible(False)
            self._action_bar.set_opacity(0.0)
            self._waking_label.set_label("Ending live view…")
            self._stage_stack.set_visible_child_name("waking")
        elif state == CameraState.ERROR:
            self._set_badge(state, "ERROR")
            self._safety_bar.set_visible(False)
            self._action_bar.set_opacity(0.0)
            self._error_label.set_label(
                snapshot.last_error or "Could not wake outdoor camera."
            )
            self._stage_stack.set_visible_child_name("error")
        else:
            self._set_badge(CameraState.SLEEPING, "SLEEPING")
            self._safety_bar.set_visible(False)
            self._action_bar.set_opacity(0.0)
            self._stage_stack.set_visible_child_name("sleeping")

    def _return_to_sleeping(self) -> None:
        self._set_badge(CameraState.SLEEPING, "SLEEPING")
        self._safety_bar.set_visible(False)
        self._stage_stack.set_visible_child_name("sleeping")

    def _on_video_clicked(
        self, _gesture: Gtk.GestureClick, _n_press: int, _x: float, _y: float
    ) -> None:
        if self._state == CameraState.LIVE and self._on_expand is not None:
            self._on_expand()

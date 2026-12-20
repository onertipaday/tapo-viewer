"""Single-camera Focus & Fullscreen view with auto-fading HUD and diagnostics."""

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, GLib, Gtk

from tapo_viewer.contracts import (
    CameraConfig,
    CameraKind,
    CameraState,
    PlaybackMetrics,
    SessionSnapshot,
    StreamQuality,
)
from tapo_viewer.ui.camera_card import C460SafetyBar


class FocusView(Gtk.Box):
    """Focused single-camera viewer with floating HUD, PTZ controls, and diagnostics."""

    HUD_IDLE_TIMEOUT_MS = 3000

    def __init__(
        self,
        *,
        on_back: Callable[[], None] | None = None,
        on_snapshot: Callable[[], None] | None = None,
        on_recordings: Callable[[], None] | None = None,
        on_toggle_mute: Callable[[], None] | None = None,
        on_toggle_fullscreen: Callable[[], None] | None = None,
        on_ptz_move: Callable[[float, float], None] | None = None,
        on_ptz_stop: Callable[[], None] | None = None,
        on_goto_preset: Callable[[str, str], None] | None = None,
        on_toggle_privacy: Callable[[bool], None] | None = None,
        on_toggle_c460_quality: Callable[[StreamQuality], None] | None = None,
        on_c460_extend: Callable[[], None] | None = None,
        on_c460_end_live_view: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("focus-stage")
        self.set_hexpand(True)
        self.set_vexpand(True)

        self._on_back = on_back
        self._on_snapshot = on_snapshot
        self._on_recordings = on_recordings
        self._on_toggle_mute = on_toggle_mute
        self._on_toggle_fullscreen = on_toggle_fullscreen
        self._on_ptz_move = on_ptz_move
        self._on_ptz_stop = on_ptz_stop
        self._on_goto_preset = on_goto_preset
        self._on_toggle_privacy = on_toggle_privacy
        self._on_toggle_c460_quality = on_toggle_c460_quality
        self._on_c460_extend = on_c460_extend
        self._on_c460_end_live_view = on_c460_end_live_view

        self._active_camera: CameraConfig | None = None
        self._muted = True
        self._fullscreen = False
        self._privacy_enabled = False
        self._c460_quality = StreamQuality.SUB
        self._cover_mode = False
        self._hud_timer_id: int | None = None
        self._hud_visible = True
        self._popover_open = False

        self._overlay = Gtk.Overlay()
        self._overlay.set_hexpand(True)
        self._overlay.set_vexpand(True)
        self.append(self._overlay)

        # Stage stack (live video vs privacy shield)
        self._stage_stack = Gtk.Stack()
        self._stage_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stage_stack.set_transition_duration(180)
        self._stage_stack.set_hexpand(True)
        self._stage_stack.set_vexpand(True)
        self._overlay.set_child(self._stage_stack)

        self._video_picture = Gtk.Picture()
        self._video_picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self._video_picture.set_can_shrink(True)
        self._video_picture.set_hexpand(True)
        self._video_picture.set_vexpand(True)
        self._stage_stack.add_named(self._video_picture, "live")

        # Privacy shield surface for C210 in focus view
        privacy_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        privacy_box.add_css_class("privacy-backdrop")
        privacy_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        privacy_inner.set_valign(Gtk.Align.CENTER)
        privacy_inner.set_halign(Gtk.Align.CENTER)
        privacy_inner.set_vexpand(True)

        shield_icon = Gtk.Image.new_from_icon_name("security-high-symbolic")
        shield_icon.set_pixel_size(56)
        privacy_inner.append(shield_icon)

        priv_title = Gtk.Label(label="Privacy Mode Active")
        priv_title.add_css_class("sleep-title")
        privacy_inner.append(priv_title)

        priv_sub = Gtk.Label(label="Lens shutter is closed. Live stream is hidden.")
        priv_sub.add_css_class("sleep-subtitle")
        privacy_inner.append(priv_sub)

        disable_priv_btn = Gtk.Button(label="Disable Privacy Mode")
        disable_priv_btn.add_css_class("suggested-action")
        disable_priv_btn.add_css_class("pill")
        disable_priv_btn.connect("clicked", lambda _b: self._trigger_privacy(False))
        privacy_inner.append(disable_priv_btn)
        privacy_box.append(privacy_inner)
        self._stage_stack.add_named(privacy_box, "privacy")
        self._stage_stack.set_visible_child_name("live")

        # --- Top-left Back + camera badge (auto-fades with HUD) ---
        self._top_left_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._top_left_bar.set_halign(Gtk.Align.START)
        self._top_left_bar.set_valign(Gtk.Align.START)
        self._top_left_bar.set_margin_start(16)
        self._top_left_bar.set_margin_top(16)

        self._back_btn = Gtk.Button()
        back_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        back_content.append(Gtk.Image.new_from_icon_name("go-previous-symbolic"))
        back_content.append(Gtk.Label(label="Dashboard"))
        self._back_btn.set_child(back_content)
        self._back_btn.add_css_class("glass-button")
        self._back_btn.set_tooltip_text("Return to Dashboard (Esc)")
        self._back_btn.connect("clicked", lambda _b: self._on_back and self._on_back())
        self._top_left_bar.append(self._back_btn)

        self._camera_pill = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._camera_pill.add_css_class("glass-pill")
        self._title_dot = Gtk.Box()
        self._title_dot.add_css_class("status-dot")
        self._title_dot.add_css_class("status-live")
        self._title_dot.set_valign(Gtk.Align.CENTER)
        self._camera_pill.append(self._title_dot)

        self._title_label = Gtk.Label(label="")
        self._title_label.add_css_class("glass-badge-title")
        self._camera_pill.append(self._title_label)

        self._quality_badge = Gtk.Label(label="")
        self._quality_badge.add_css_class("glass-badge-subtitle")
        self._camera_pill.append(self._quality_badge)

        self._top_left_bar.append(self._camera_pill)
        self._overlay.add_overlay(self._top_left_bar)

        # --- Top-right C460 ALWAYS-VISIBLE safety bar (NEVER auto-fades!) ---
        self._safety_bar = C460SafetyBar(
            on_extend=self._on_c460_extend,
            on_end_live_view=self._on_c460_end_live_view,
        )
        self._safety_bar.set_margin_end(16)
        self._safety_bar.set_margin_top(16)
        self._safety_bar.set_visible(False)
        self._overlay.add_overlay(self._safety_bar)

        # --- Right-side Glassmorphic PTZ D-pad (C210 only, fades with HUD) ---
        self._ptz_pad = self._build_ptz_pad()
        self._ptz_pad.set_halign(Gtk.Align.END)
        self._ptz_pad.set_valign(Gtk.Align.CENTER)
        self._ptz_pad.set_margin_end(18)
        self._overlay.add_overlay(self._ptz_pad)

        # --- Bottom floating HUD bar (fades after 3s of pointer inactivity) ---
        self._hud_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._hud_container.set_halign(Gtk.Align.CENTER)
        self._hud_container.set_valign(Gtk.Align.END)
        self._hud_container.set_margin_bottom(18)
        self._hud_container.set_margin_start(16)
        self._hud_container.set_margin_end(16)

        # Preset chip strip (C210 only, populated lazily)
        self._presets_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._presets_box.set_halign(Gtk.Align.CENTER)
        self._presets_box.set_visible(False)
        self._hud_container.append(self._presets_box)

        # Main action HUD bar
        self._hud_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._hud_bar.add_css_class("focus-hud")
        self._hud_bar.set_halign(Gtk.Align.CENTER)

        # C460 quality toggle pill (720p Sub / 4K Main)
        self._c460_quality_btn = Gtk.Button(label="720p Sub")
        self._c460_quality_btn.add_css_class("quality-pill")
        self._c460_quality_btn.set_tooltip_text("Switch between 720p Sub and 4K Main stream")
        self._c460_quality_btn.connect("clicked", self._handle_c460_quality_toggle)
        self._hud_bar.append(self._c460_quality_btn)

        # C210 privacy shutter toggle
        self._privacy_btn = Gtk.ToggleButton()
        priv_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        priv_box.append(Gtk.Image.new_from_icon_name("security-high-symbolic"))
        priv_box.append(Gtk.Label(label="Privacy"))
        self._privacy_btn.set_child(priv_box)
        self._privacy_btn.add_css_class("glass-button")
        self._privacy_btn.set_tooltip_text("Toggle Camera Privacy Shutter")
        self._privacy_signal_id = self._privacy_btn.connect("toggled", self._handle_privacy_toggled)
        self._hud_bar.append(self._privacy_btn)

        # Snapshot button
        self._snapshot_btn = Gtk.Button()
        snap_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        snap_box.append(Gtk.Image.new_from_icon_name("camera-photo-symbolic"))
        snap_box.append(Gtk.Label(label="Snapshot"))
        self._snapshot_btn.set_child(snap_box)
        self._snapshot_btn.add_css_class("glass-button")
        self._snapshot_btn.set_tooltip_text("Save PNG snapshot to ~/Pictures/Tapo (S)")
        self._snapshot_btn.connect("clicked", lambda _b: self._on_snapshot and self._on_snapshot())
        self._hud_bar.append(self._snapshot_btn)

        # SD-Card Recordings button
        self._recordings_btn = Gtk.Button()
        rec_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        rec_box.append(Gtk.Image.new_from_icon_name("document-open-recent-symbolic"))
        rec_box.append(Gtk.Label(label="Recordings"))
        self._recordings_btn.set_child(rec_box)
        self._recordings_btn.add_css_class("glass-button")
        self._recordings_btn.set_tooltip_text("Browse & download SD-card recordings (H)")
        self._recordings_btn.connect("clicked", lambda _b: self._on_recordings and self._on_recordings())
        self._hud_bar.append(self._recordings_btn)

        # Mute toggle
        self._mute_btn = Gtk.Button.new_from_icon_name("audio-volume-muted-symbolic")
        self._mute_btn.add_css_class("glass-button")
        self._mute_btn.set_tooltip_text("Unmute (M)")
        self._mute_btn.connect("clicked", lambda _b: self._on_toggle_mute and self._on_toggle_mute())
        self._hud_bar.append(self._mute_btn)

        # Contain / Cover toggle
        self._fit_btn = Gtk.Button.new_from_icon_name("zoom-fit-best-symbolic")
        self._fit_btn.add_css_class("glass-button")
        self._fit_btn.set_tooltip_text("Toggle Fit / Fill")
        self._fit_btn.connect("clicked", self._handle_toggle_fit)
        self._hud_bar.append(self._fit_btn)

        # Expandable stream diagnostics popover
        self._diag_btn, self._diag_labels = self._build_diagnostics_button()
        self._hud_bar.append(self._diag_btn)

        # Fullscreen toggle
        self._fullscreen_btn = Gtk.Button.new_from_icon_name("view-fullscreen-symbolic")
        self._fullscreen_btn.add_css_class("glass-button")
        self._fullscreen_btn.set_tooltip_text("Toggle Fullscreen (F)")
        self._fullscreen_btn.connect(
            "clicked", lambda _b: self._on_toggle_fullscreen and self._on_toggle_fullscreen()
        )
        self._hud_bar.append(self._fullscreen_btn)

        self._hud_container.append(self._hud_bar)
        self._overlay.add_overlay(self._hud_container)

        # Pointer motion wakes HUD and resets 3s auto-fade timer
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_pointer_activity)
        motion.connect("enter", self._on_pointer_activity)
        self.add_controller(motion)

    @property
    def active_camera(self) -> CameraConfig | None:
        return self._active_camera

    @property
    def video_picture(self) -> Gtk.Picture:
        return self._video_picture

    @property
    def safety_bar(self) -> C460SafetyBar:
        return self._safety_bar

    @property
    def ptz_pad(self) -> Gtk.Widget:
        return self._ptz_pad

    @property
    def hud_visible(self) -> bool:
        return self._hud_visible

    @property
    def c460_quality(self) -> StreamQuality:
        return self._c460_quality

    @property
    def diagnostics_values(self) -> dict[str, str]:
        return {k: lbl.get_label() for k, lbl in self._diag_labels.items()}

    def set_camera(
        self,
        config: CameraConfig,
        paintable: Gdk.Paintable | None,
        *,
        quality: StreamQuality = StreamQuality.MAIN,
        muted: bool = True,
        privacy_enabled: bool = False,
    ) -> None:
        """Bind FocusView to a specific camera and adapt controls to its kind."""
        self._active_camera = config
        self._video_picture.set_paintable(paintable)
        self.set_muted(muted)
        self.set_privacy_mode(privacy_enabled)

        is_c210 = config.kind == CameraKind.C210_WIRED
        self._title_label.set_label(config.name)
        self._ptz_pad.set_visible(is_c210)
        self._privacy_btn.set_visible(is_c210)
        self._presets_box.set_visible(False)
        self._c460_quality_btn.set_visible(not is_c210)

        if is_c210:
            self._safety_bar.set_visible(False)
            self._quality_badge.set_label("3MP HD" if quality == StreamQuality.MAIN else "360p Sub")
        else:
            self._c460_quality = quality
            self._sync_c460_quality_label()

        self.wake_hud()

    def set_paintable(self, paintable: Gdk.Paintable | None) -> None:
        self._video_picture.set_paintable(paintable)

    def set_top_overlay_visible(self, visible: bool) -> None:
        """Show floating top-left Back/title overlay only when HeaderBar is hidden (fullscreen)."""
        self._top_left_bar.set_visible(visible)

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        icon = "audio-volume-muted-symbolic" if muted else "audio-volume-high-symbolic"
        self._mute_btn.set_icon_name(icon)
        self._mute_btn.set_tooltip_text("Unmute (M)" if muted else "Mute (M)")

    def set_fullscreen_state(self, is_fullscreen: bool) -> None:
        self._fullscreen = is_fullscreen
        icon = "view-restore-symbolic" if is_fullscreen else "view-fullscreen-symbolic"
        self._fullscreen_btn.set_icon_name(icon)
        self._fullscreen_btn.set_tooltip_text(
            "Exit Fullscreen (F)" if is_fullscreen else "Fullscreen (F)"
        )

    def set_privacy_mode(self, enabled: bool) -> None:
        self._privacy_enabled = enabled
        self._privacy_btn.handler_block(self._privacy_signal_id)
        try:
            self._privacy_btn.set_active(enabled)
        finally:
            self._privacy_btn.handler_unblock(self._privacy_signal_id)
        if enabled:
            self._privacy_btn.add_css_class("toggled-active")
            self._stage_stack.set_visible_child_name("privacy")
        else:
            self._privacy_btn.remove_css_class("toggled-active")
            self._stage_stack.set_visible_child_name("live")

    def set_presets(self, presets: list[tuple[str, str]]) -> None:
        """Populate C210 PTZ preset chips cleanly."""
        child = self._presets_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._presets_box.remove(child)
            child = nxt

        if not presets or (
            self._active_camera is not None
            and self._active_camera.kind != CameraKind.C210_WIRED
        ):
            self._presets_box.set_visible(False)
            return

        for preset_id, preset_name in presets:
            chip = Gtk.Button(label=preset_name)
            chip.add_css_class("preset-chip")
            chip.connect(
                "clicked",
                lambda _b, pid=preset_id, pname=preset_name: self._on_goto_preset
                and self._on_goto_preset(pid, pname),
            )
            self._presets_box.append(chip)
        self._presets_box.set_visible(True)

    def apply_c460_snapshot(self, snapshot: SessionSnapshot) -> None:
        """Keep the always-visible C460 safety bar synchronized in focus mode."""
        if (
            self._active_camera is None
            or self._active_camera.kind != CameraKind.C460_BATTERY
        ):
            self._safety_bar.set_visible(False)
            return

        if snapshot.state == CameraState.LIVE:
            self._safety_bar.update_countdown(
                snapshot.remaining_seconds, snapshot.max_remaining_seconds
            )
            self._safety_bar.set_visible(True)
        else:
            self._safety_bar.set_visible(False)

    def update_metrics(
        self, metrics: PlaybackMetrics, stream_label: str = ""
    ) -> None:
        """Update the expandable diagnostics popover (never displays credentials)."""
        self._diag_labels["decoder"].set_label(metrics.decoder_element or "—")
        self._diag_labels["memory"].set_label(metrics.memory_caps or "—")
        self._diag_labels["codec"].set_label(metrics.codec or "—")
        self._diag_labels["resolution"].set_label(metrics.resolution or "—")
        fps_str = f"{metrics.fps:.1f} fps" if metrics.fps > 0 else "—"
        self._diag_labels["fps"].set_label(fps_str)
        ttff_str = (
            f"{metrics.time_to_first_frame_ms:.0f} ms"
            if metrics.time_to_first_frame_ms is not None
            else "—"
        )
        self._diag_labels["ttff"].set_label(ttff_str)
        if stream_label:
            self._diag_labels["stream"].set_label(stream_label)

    def wake_hud(self) -> None:
        """Show auto-fading HUD controls and restart the 3s inactivity timer."""
        self._set_hud_visible(True)
        self._reset_hud_timer()

    def hide_hud(self) -> None:
        """Fade out HUD controls while keeping C460 safety bar ALWAYS visible."""
        if self._popover_open:
            return
        self._set_hud_visible(False)

    def stop_hud_timer(self) -> None:
        if self._hud_timer_id is not None:
            GLib.source_remove(self._hud_timer_id)
            self._hud_timer_id = None

    def _set_hud_visible(self, visible: bool) -> None:
        self._hud_visible = visible
        for widget in (self._hud_container, self._top_left_bar, self._ptz_pad):
            if visible:
                widget.remove_css_class("hud-hidden")
            else:
                widget.add_css_class("hud-hidden")
        # Deliberately NEVER touches self._safety_bar — C460 countdown stays ALWAYS visible.

    def _reset_hud_timer(self) -> None:
        self.stop_hud_timer()
        self._hud_timer_id = GLib.timeout_add(
            self.HUD_IDLE_TIMEOUT_MS, self._on_hud_timeout
        )

    def _on_hud_timeout(self) -> bool:
        self._hud_timer_id = None
        self.hide_hud()
        return GLib.SOURCE_REMOVE

    def _on_pointer_activity(self, *_args: object) -> None:
        self.wake_hud()

    def _build_ptz_pad(self) -> Gtk.Grid:
        grid = Gtk.Grid(row_spacing=4, column_spacing=4)
        grid.add_css_class("ptz-pad")

        def make_btn(icon: str, tooltip: str, pan: float, tilt: float) -> Gtk.Button:
            btn = Gtk.Button.new_from_icon_name(icon)
            btn.add_css_class("ptz-btn")
            btn.set_tooltip_text(tooltip)
            btn.connect(
                "clicked",
                lambda _b: self._on_ptz_move and self._on_ptz_move(pan, tilt),
            )
            return btn

        up_btn = make_btn("go-up-symbolic", "Tilt Up (W / ↑)", 0.0, 0.6)
        down_btn = make_btn("go-down-symbolic", "Tilt Down (Shift+S / ↓)", 0.0, -0.6)
        left_btn = make_btn("go-previous-symbolic", "Pan Left (A / ←)", -0.6, 0.0)
        right_btn = make_btn("go-next-symbolic", "Pan Right (D / →)", 0.6, 0.0)

        stop_btn = Gtk.Button.new_from_icon_name("media-playback-stop-symbolic")
        stop_btn.add_css_class("ptz-btn")
        stop_btn.add_css_class("ptz-center-btn")
        stop_btn.set_tooltip_text("Stop PTZ")
        stop_btn.connect("clicked", lambda _b: self._on_ptz_stop and self._on_ptz_stop())

        grid.attach(up_btn, 1, 0, 1, 1)
        grid.attach(left_btn, 0, 1, 1, 1)
        grid.attach(stop_btn, 1, 1, 1, 1)
        grid.attach(right_btn, 2, 1, 1, 1)
        grid.attach(down_btn, 1, 2, 1, 1)
        return grid

    def _build_diagnostics_button(self) -> tuple[Gtk.MenuButton, dict[str, Gtk.Label]]:
        popover = Gtk.Popover()
        popover.connect("show", self._on_popover_show)
        popover.connect("closed", self._on_popover_closed)

        grid = Gtk.Grid(row_spacing=6, column_spacing=14)
        grid.add_css_class("diag-grid")

        rows = [
            ("stream", "Stream"),
            ("decoder", "Decoder"),
            ("memory", "Memory Caps"),
            ("codec", "Codec"),
            ("resolution", "Resolution"),
            ("fps", "Frame Rate"),
            ("ttff", "Time to First Frame"),
        ]
        labels: dict[str, Gtk.Label] = {}
        for idx, (key, title) in enumerate(rows):
            k_lbl = Gtk.Label(label=title, xalign=0.0)
            k_lbl.add_css_class("diag-key")
            v_lbl = Gtk.Label(label="—", xalign=1.0)
            v_lbl.add_css_class("diag-val")
            v_lbl.set_selectable(True)
            grid.attach(k_lbl, 0, idx, 1, 1)
            grid.attach(v_lbl, 1, idx, 1, 1)
            labels[key] = v_lbl

        popover.set_child(grid)

        btn = Gtk.MenuButton()
        btn.set_icon_name("dialog-information-symbolic")
        btn.add_css_class("glass-button")
        btn.set_tooltip_text("Stream Diagnostics")
        btn.set_popover(popover)
        return btn, labels

    def _on_popover_show(self, _popover: Gtk.Popover) -> None:
        self._popover_open = True
        self.stop_hud_timer()
        self._set_hud_visible(True)

    def _on_popover_closed(self, _popover: Gtk.Popover) -> None:
        self._popover_open = False
        self._reset_hud_timer()

    def _handle_toggle_fit(self, _btn: Gtk.Button) -> None:
        self._cover_mode = not self._cover_mode
        fit = Gtk.ContentFit.COVER if self._cover_mode else Gtk.ContentFit.CONTAIN
        self._video_picture.set_content_fit(fit)

    def _handle_privacy_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._trigger_privacy(btn.get_active())

    def _trigger_privacy(self, enabled: bool) -> None:
        if self._on_toggle_privacy is not None:
            self._on_toggle_privacy(enabled)

    def _handle_c460_quality_toggle(self, _btn: Gtk.Button) -> None:
        new_quality = (
            StreamQuality.MAIN
            if self._c460_quality == StreamQuality.SUB
            else StreamQuality.SUB
        )
        self._c460_quality = new_quality
        self._sync_c460_quality_label()
        if self._on_toggle_c460_quality is not None:
            self._on_toggle_c460_quality(new_quality)

    def _sync_c460_quality_label(self) -> None:
        if self._c460_quality == StreamQuality.MAIN:
            self._c460_quality_btn.set_label("4K UHD")
            self._quality_badge.set_label("4K UHD")
        else:
            self._c460_quality_btn.set_label("720p Sub")
            self._quality_badge.set_label("720p Sub")

"""Native Libadwaita SD-Card Recordings Timeline & One-Click MP4 Downloader Dialog."""

from __future__ import annotations

import datetime as _dt
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")

from gi.repository import Adw, Gio, GLib, Gtk

from tapo_viewer.adapters.tapo_cloud import TapoCloudClient, TapoCloudMfaRequiredError
from tapo_viewer.contracts import CameraConfig, CameraKind, RecordingClip
from tapo_viewer.platform.keyring import redact_secrets
from tapo_viewer.platform.paths import recordings_dir, runtime_dir

logger = logging.getLogger(__name__)


def format_clip_duration(seconds: int) -> str:
    """Format recording clip duration cleanly (e.g. '49s' or '1m 53s')."""
    secs = max(0, int(seconds))
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {rem:02d}s"
    hours, mins = divmod(mins, 60)
    return f"{hours}h {mins:02d}m {rem:02d}s"


def format_date_label(yyyymmdd: str) -> str:
    """Format 'YYYYMMDD' as a friendly local calendar label."""
    try:
        dt = _dt.datetime.strptime(yyyymmdd, "%Y%m%d")
        return dt.strftime("%a %d %b %Y")
    except ValueError:
        return yyyymmdd


def format_clip_time_range(clip: RecordingClip) -> str:
    """Format clip start/end epoch seconds as local HH:MM:SS – HH:MM:SS."""
    start_s = _dt.datetime.fromtimestamp(clip.start_ts).strftime("%H:%M:%S")
    end_s = _dt.datetime.fromtimestamp(clip.end_ts).strftime("%H:%M:%S")
    return f"{start_s} – {end_s}"


class TapoRecordingsDialog(Adw.Dialog):
    """Browse SD-card recording dates/clips and play or save MP4s (works LAN & Remote)."""

    def __init__(
        self,
        camera: CameraConfig,
        *,
        cloud_client: TapoCloudClient | None = None,
        mock_mode: bool = False,
        on_toast: Callable[[str], None] | None = None,
        on_mfa_required: Callable[[TapoCloudMfaRequiredError], None] | None = None,
    ) -> None:
        super().__init__()
        self._camera = camera
        self._cloud_client = cloud_client
        self._mock_mode = bool(mock_mode)
        self._on_toast = on_toast
        self._on_mfa_required = on_mfa_required

        self._dates: list[str] = []
        self._all_clips: list[RecordingClip] = []
        self._cloud_device: dict | None = None
        self._cancel_event: threading.Event | None = None
        self._downloading = False
        self._closed = False
        self._date_signal_blocked = False

        self.set_title(f"{camera.name} · Recordings")
        self.set_content_width(560)
        self.set_content_height(620)
        self.connect("closed", self._on_dialog_closed)

        self._build_ui()
        GLib.idle_add(self._load_dates)

    def _build_ui(self) -> None:
        toolbar_view = Adw.ToolbarView()

        header = Adw.HeaderBar()
        title_widget = Adw.WindowTitle(
            title=f"{self._camera.name}",
            subtitle="SD-Card Recordings",
        )
        self._title_widget = title_widget
        header.set_title_widget(title_widget)

        self._refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self._refresh_btn.set_tooltip_text("Refresh recordings")
        self._refresh_btn.connect("clicked", lambda _b: self._load_dates())
        header.pack_start(self._refresh_btn)

        open_dir_btn = Gtk.Button.new_from_icon_name("folder-videos-symbolic")
        open_dir_btn.set_tooltip_text("Open ~/Videos/Tapo folder")
        open_dir_btn.connect("clicked", lambda _b: self._open_recordings_folder())
        header.pack_end(open_dir_btn)

        toolbar_view.add_top_bar(header)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root.set_margin_top(12)
        root.set_margin_bottom(14)
        root.set_margin_start(16)
        root.set_margin_end(16)

        if self._camera.kind == CameraKind.C460_BATTERY:
            note = Gtk.Label(
                label="Battery-safe: Tapo C460 only wakes while loading dates or downloading a clip.",
                xalign=0.0,
            )
            note.add_css_class("dim-label")
            note.add_css_class("caption")
            note.set_wrap(True)
            root.append(note)

        # Date selector + Motion filter row
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        date_lbl = Gtk.Label(label="Day:")
        date_lbl.add_css_class("heading")
        controls.append(date_lbl)

        self._date_model = Gtk.StringList()
        self._date_dropdown = Gtk.DropDown(model=self._date_model)
        self._date_dropdown.set_hexpand(True)
        self._date_dropdown.set_sensitive(False)
        self._date_dropdown.connect("notify::selected", self._on_date_selected)
        controls.append(self._date_dropdown)

        self._motion_only_btn = Gtk.ToggleButton(label="Motion Only")
        self._motion_only_btn.set_tooltip_text("Show only motion/event clips")
        self._motion_only_btn.connect("toggled", lambda _b: self._render_clip_list())
        controls.append(self._motion_only_btn)
        root.append(controls)

        # Download progress bar (visible only during active Play/Save)
        self._progress_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._progress_box.set_visible(False)
        prog_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._progress_label = Gtk.Label(label="Preparing…", xalign=0.0)
        self._progress_label.set_hexpand(True)
        self._progress_label.add_css_class("caption")
        prog_top.append(self._progress_label)

        self._cancel_dl_btn = Gtk.Button(label="Cancel")
        self._cancel_dl_btn.add_css_class("destructive-action")
        self._cancel_dl_btn.connect("clicked", self._on_cancel_download)
        prog_top.append(self._cancel_dl_btn)
        self._progress_box.append(prog_top)

        self._progress_bar = Gtk.ProgressBar()
        self._progress_bar.set_fraction(0.0)
        self._progress_box.append(self._progress_bar)
        root.append(self._progress_box)

        # Status / spinner / clip list stack
        self._stack = Gtk.Stack()
        self._stack.set_vexpand(True)
        self._stack.set_hexpand(True)

        loading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        loading_box.set_valign(Gtk.Align.CENTER)
        loading_box.set_halign(Gtk.Align.CENTER)
        self._spinner = Gtk.Spinner()
        self._spinner.set_size_request(32, 32)
        loading_box.append(self._spinner)
        self._loading_label = Gtk.Label(label="Loading SD-card dates…")
        self._loading_label.add_css_class("dim-label")
        loading_box.append(self._loading_label)
        self._stack.add_named(loading_box, "loading")

        self._empty_page = Adw.StatusPage(
            icon_name="folder-videos-symbolic",
            title="No Recordings Found",
            description="No SD-card recordings available for this day.",
        )
        self._stack.add_named(self._empty_page, "empty")

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_hexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self._clips_list = Gtk.ListBox()
        self._clips_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self._clips_list.add_css_class("boxed-list")
        scrolled.set_child(self._clips_list)
        self._stack.add_named(scrolled, "clips")

        self._stack.set_visible_child_name("loading")
        root.append(self._stack)

        toolbar_view.set_content(root)
        self.set_child(toolbar_view)

    def _on_dialog_closed(self, _dialog: Adw.Dialog) -> None:
        self._closed = True
        if self._cancel_event is not None:
            self._cancel_event.set()

    def _set_loading(self, text: str) -> None:
        self._loading_label.set_label(text)
        self._spinner.start()
        self._stack.set_visible_child_name("loading")

    def _load_dates(self) -> bool:
        if self._closed:
            return GLib.SOURCE_REMOVE
        self._refresh_btn.set_sensitive(False)
        self._date_dropdown.set_sensitive(False)
        self._set_loading("Loading SD-card recording dates…")

        if self._mock_mode or self._cloud_client is None:
            now_day = _dt.datetime.now().strftime("%Y%m%d")
            prev_day = (_dt.datetime.now() - _dt.timedelta(days=1)).strftime("%Y%m%d")
            self._apply_dates_loaded(
                True,
                [now_day, prev_day],
                {"total_space": "64.0GB", "free_space": "18.2GB", "status": "mock"},
            )
            return GLib.SOURCE_REMOVE

        client = self._cloud_client

        def _worker() -> None:
            try:
                device = client.find_camera(self._camera)
                self._cloud_device = device
                sd_ok, dates, sd_info = client.get_sd_recording_dates(device, days=14)
                GLib.idle_add(self._apply_dates_loaded, sd_ok, dates, sd_info)
            except TapoCloudMfaRequiredError as exc:
                GLib.idle_add(self._handle_mfa, exc)
            except Exception as exc:
                msg = redact_secrets(str(exc))
                GLib.idle_add(self._show_error, "Unable to Load Recordings", msg)

        threading.Thread(target=_worker, daemon=True, name="tapo-rec-dates").start()
        return GLib.SOURCE_REMOVE

    def _handle_mfa(self, exc: TapoCloudMfaRequiredError) -> bool:
        self._spinner.stop()
        self._refresh_btn.set_sensitive(True)
        self._show_error(
            "Verification Required",
            "Complete Tapo Cloud MFA verification, then click Refresh.",
        )
        if self._on_mfa_required is not None:
            self._on_mfa_required(exc)
        return GLib.SOURCE_REMOVE

    def _show_error(self, title: str, description: str) -> bool:
        if self._closed:
            return GLib.SOURCE_REMOVE
        self._spinner.stop()
        self._refresh_btn.set_sensitive(True)
        self._empty_page.set_title(title)
        self._empty_page.set_description(description)
        self._stack.set_visible_child_name("empty")
        return GLib.SOURCE_REMOVE

    def _apply_dates_loaded(
        self,
        sd_ok: bool,
        dates: list[str],
        sd_info: dict[str, str],
    ) -> bool:
        if self._closed:
            return GLib.SOURCE_REMOVE
        self._spinner.stop()
        self._refresh_btn.set_sensitive(True)

        total = sd_info.get("total_space", "")
        free = sd_info.get("free_space", "")
        if total and free:
            self._title_widget.set_subtitle(f"SD Card · {total} total ({free} free)")
        elif total:
            self._title_widget.set_subtitle(f"SD Card · {total}")
        else:
            self._title_widget.set_subtitle("SD-Card Recordings")

        self._dates = list(dates)
        self._date_signal_blocked = True
        try:
            self._date_model.splice(0, self._date_model.get_n_items(), [format_date_label(d) for d in dates])
            if dates:
                self._date_dropdown.set_selected(0)
        finally:
            self._date_signal_blocked = False

        if not sd_ok or not dates:
            self._date_dropdown.set_sensitive(False)
            self._show_error(
                "No SD Recordings",
                "No SD card detected or no recordings found in the last 14 days.",
            )
            return GLib.SOURCE_REMOVE

        self._date_dropdown.set_sensitive(True)
        self._load_clips_for_date(dates[0])
        return GLib.SOURCE_REMOVE

    def _on_date_selected(self, _dropdown: Gtk.DropDown, _pspec) -> None:
        if self._date_signal_blocked or not self._dates:
            return
        idx = int(self._date_dropdown.get_selected())
        if 0 <= idx < len(self._dates):
            self._load_clips_for_date(self._dates[idx])

    def _load_clips_for_date(self, date_yyyymmdd: str) -> None:
        if self._closed:
            return
        self._set_loading(f"Loading clips for {format_date_label(date_yyyymmdd)}…")

        if self._mock_mode or self._cloud_client is None:
            now = int(time.time())
            sample = [
                RecordingClip(start_ts=now - 300, end_ts=now - 245, video_type=2),
                RecordingClip(start_ts=now - 1800, end_ts=now - 1720, video_type=2),
                RecordingClip(start_ts=now - 5400, end_ts=now - 5280, video_type=1),
            ]
            self._apply_clips_loaded(sample)
            return

        client = self._cloud_client
        device = self._cloud_device

        def _worker() -> None:
            try:
                dev = device if device is not None else client.find_camera(self._camera)
                self._cloud_device = dev
                clips = client.list_recordings_for_day(dev, date_yyyymmdd)
                GLib.idle_add(self._apply_clips_loaded, clips)
            except Exception as exc:
                msg = redact_secrets(str(exc))
                GLib.idle_add(self._show_error, "Failed to Load Clips", msg)

        threading.Thread(target=_worker, daemon=True, name="tapo-rec-day").start()

    def _apply_clips_loaded(self, clips: list[RecordingClip]) -> bool:
        if self._closed:
            return GLib.SOURCE_REMOVE
        self._spinner.stop()
        self._all_clips = list(clips)
        self._render_clip_list()
        return GLib.SOURCE_REMOVE

    def _render_clip_list(self) -> None:
        while True:
            child = self._clips_list.get_first_child()
            if child is None:
                break
            self._clips_list.remove(child)

        motion_only = self._motion_only_btn.get_active()
        visible = [c for c in self._all_clips if (not motion_only or c.is_motion)]

        if not visible:
            self._empty_page.set_title("No Matching Clips")
            self._empty_page.set_description(
                "No motion clips on this day — try turning off 'Motion Only'."
                if motion_only and self._all_clips
                else "No recordings found for this day."
            )
            self._stack.set_visible_child_name("empty")
            return

        for clip in visible:
            kind_lbl = "Motion Event" if clip.is_motion else "Continuous"
            row = Adw.ActionRow(
                title=format_clip_time_range(clip),
                subtitle=f"{format_clip_duration(clip.duration_seconds)} · {kind_lbl}",
            )
            btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            btn_box.set_valign(Gtk.Align.CENTER)

            play_btn = Gtk.Button()
            play_btn.set_icon_name("media-playback-start-symbolic")
            play_btn.set_tooltip_text("Download & play in video player")
            play_btn.set_sensitive(not self._downloading)
            play_btn.connect("clicked", lambda _b, c=clip: self._start_clip_download(c, play_after=True))
            btn_box.append(play_btn)

            save_btn = Gtk.Button(label="Save MP4")
            save_btn.add_css_class("suggested-action")
            save_btn.set_tooltip_text("Save lossless MP4 to ~/Videos/Tapo")
            save_btn.set_sensitive(not self._downloading)
            save_btn.connect("clicked", lambda _b, c=clip: self._start_clip_download(c, play_after=False))
            btn_box.append(save_btn)

            row.add_suffix(btn_box)
            self._clips_list.append(row)

        self._stack.set_visible_child_name("clips")

    def _start_clip_download(self, clip: RecordingClip, *, play_after: bool) -> None:
        if self._downloading:
            return
        if self._mock_mode or self._cloud_client is None:
            if self._on_toast is not None:
                self._on_toast("Mock Mode: connect to real Tapo Cloud to download SD clips")
            return

        stamp = _dt.datetime.fromtimestamp(clip.start_ts).strftime("%Y%m%d_%H%M%S")
        safe_cam = self._camera.camera_id.replace("/", "_")
        if play_after:
            out_path = runtime_dir(create=True) / f"play_{safe_cam}_{stamp}.mp4"
        else:
            out_path = recordings_dir(create=True) / f"{safe_cam}_{stamp}.mp4"

        self._downloading = True
        self._cancel_event = threading.Event()
        self._progress_box.set_visible(True)
        self._progress_bar.set_fraction(0.05)
        self._progress_label.set_label("Connecting to camera playback relay…")
        self._render_clip_list()

        client = self._cloud_client
        device = self._cloud_device
        cancel_ev = self._cancel_event

        def _on_progress(pct: int, text: str) -> None:
            def _upd() -> bool:
                if not self._closed:
                    self._progress_bar.set_fraction(max(0.0, min(1.0, pct / 100.0)))
                    self._progress_label.set_label(f"{text} ({pct}%)")
                return GLib.SOURCE_REMOVE

            GLib.idle_add(_upd)

        def _worker() -> None:
            try:
                dev = device if device is not None else client.find_camera(self._camera)
                saved = client.download_recording_mp4(
                    dev,
                    clip.start_ts,
                    clip.end_ts,
                    out_path,
                    progress=_on_progress,
                    cancel_event=cancel_ev,
                )
                GLib.idle_add(self._on_download_finished, saved, play_after, None)
            except Exception as exc:
                GLib.idle_add(self._on_download_finished, None, play_after, redact_secrets(str(exc)))

        threading.Thread(target=_worker, daemon=True, name="tapo-rec-download").start()

    def _on_cancel_download(self, _btn: Gtk.Button) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self._progress_label.set_label("Cancelling…")

    def _on_download_finished(
        self,
        saved_path: Path | None,
        play_after: bool,
        error: str | None,
    ) -> bool:
        self._downloading = False
        self._cancel_event = None
        if self._closed:
            return GLib.SOURCE_REMOVE
        self._progress_box.set_visible(False)
        self._render_clip_list()

        if error is not None or saved_path is None:
            if self._on_toast is not None:
                self._on_toast(f"Recording download failed: {error or 'unknown error'}")
            return GLib.SOURCE_REMOVE

        if play_after:
            try:
                Gio.AppInfo.launch_default_for_uri(saved_path.as_uri(), None)
                if self._on_toast is not None:
                    self._on_toast(f"Playing {saved_path.name}")
            except Exception as exc:
                if self._on_toast is not None:
                    self._on_toast(f"Saved {saved_path.name}, failed to launch player: {exc}")
        else:
            if self._on_toast is not None:
                self._on_toast(f"Saved MP4: {saved_path}")
        return GLib.SOURCE_REMOVE

    def _open_recordings_folder(self) -> None:
        try:
            folder = recordings_dir(create=True)
            Gio.AppInfo.launch_default_for_uri(folder.as_uri(), None)
        except Exception as exc:
            if self._on_toast is not None:
                self._on_toast(f"Could not open recordings folder: {exc}")


__all__ = [
    "TapoRecordingsDialog",
    "format_clip_duration",
    "format_clip_time_range",
    "format_date_label",
]

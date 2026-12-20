"""Main Adw.ApplicationWindow coordinating 2-up dashboard, Focus view, and safety teardown."""

from __future__ import annotations

import asyncio
import datetime as _dt
import logging
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable, Coroutine

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gio", "2.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from tapo_viewer.adapters.c210_rtsp import C210ControlAdapter, C210RtspAdapter
from tapo_viewer.adapters.c460_go2rtc import C460Go2RtcAdapter
from tapo_viewer.adapters.c460_hybrid import C460HybridAdapter
from tapo_viewer.adapters.c460_pytapo import C460PyTapoAdapter
from tapo_viewer.adapters.c460_session import C460SessionGuard
from tapo_viewer.adapters.tapo_cloud import (
    TapoCloudClient,
    TapoCloudControlAdapter,
    TapoCloudMfaRequiredError,
    TapoCloudStreamAdapter,
)
from tapo_viewer.contracts import (
    CameraConfig,
    CameraKind,
    CameraState,
    ConnectionMode,
    ControlAdapter,
    PlaybackMetrics,
    SessionSnapshot,
    SessionTelemetry,
    StreamAdapter,
    StreamEndpoint,
    StreamQuality,
)
from tapo_viewer.media.mock_sources import (
    MockC210ControlAdapter,
    MockC210StreamAdapter,
    MockC460Scenario,
    MockC460StreamAdapter,
)
from tapo_viewer.media.player import GstCameraPlayer
from tapo_viewer.platform.config import AppConfig, default_cameras, save_config
from tapo_viewer.platform.keyring import (
    ACCOUNT_C210_CAMERA,
    ACCOUNT_C460_CLOUD,
    CredentialStore,
    CredentialStoreBase,
    MemoryCredentialStore,
    redact_secrets,
)
from tapo_viewer.platform.network import NetworkChangeMonitor, detect_transport
from tapo_viewer.platform.paths import assert_not_in_dropbox, snapshots_dir
from tapo_viewer.platform.suspend import SuspendMonitor
from tapo_viewer.ui.camera_card import C210CameraCard, C460CameraCard
from tapo_viewer.ui.focus_view import FocusView
from tapo_viewer.ui.preferences import TapoPreferencesDialog
from tapo_viewer.ui.recordings import TapoRecordingsDialog

logger = logging.getLogger(__name__)

_STYLE_CSS_PATH = Path(__file__).with_name("style.css")
_CSS_INSTALLED_DISPLAYS: set[int] = set()


def load_app_css() -> None:
    """Install Tapo Viewer's GTK4 stylesheet onto the default GDK display once."""
    display = Gdk.Display.get_default()
    if display is None:
        return
    display_id = id(display)
    if display_id in _CSS_INSTALLED_DISPLAYS:
        return
    provider = Gtk.CssProvider()
    provider.load_from_path(str(_STYLE_CSS_PATH))
    Gtk.StyleContext.add_provider_for_display(
        display,
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )
    _CSS_INSTALLED_DISPLAYS.add(display_id)


class _AsyncBridge:
    """Dedicated background asyncio event loop marshalling callbacks back to GLib."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._closed = False
        self._thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name="tapo-async-loop",
        )
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            if pending:
                try:
                    self._loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
                except Exception:
                    pass
            self._loop.close()

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        return self._loop

    def submit(
        self,
        coro: Coroutine[Any, Any, Any],
        *,
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> Future[Any] | None:
        if self._closed or self._loop.is_closed():
            coro.close()
            return None

        future = asyncio.run_coroutine_threadsafe(coro, self._loop)

        if on_done is not None or on_error is not None:

            def _completed(fut: Future[Any]) -> None:
                if fut.cancelled():
                    return
                exc = fut.exception()
                if exc is not None:
                    if on_error is not None:
                        GLib.idle_add(self._invoke_cb, on_error, exc)
                    else:
                        logger.debug("Async task error: %s", exc)
                elif on_done is not None:
                    result = fut.result()
                    GLib.idle_add(self._invoke_cb, on_done, result)

            future.add_done_callback(_completed)
        return future

    @staticmethod
    def _invoke_cb(fn: Callable[[Any], None], arg: Any) -> bool:
        try:
            fn(arg)
        except Exception:
            logger.exception("Error in GLib-marshalled async callback")
        return GLib.SOURCE_REMOVE

    def shutdown(self, timeout_s: float = 2.0) -> None:
        if self._closed:
            return
        self._closed = True
        if not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=timeout_s)


class TapoViewerWindow(Adw.ApplicationWindow):
    """Main responsive GTK4 + Libadwaita window for Tapo C210 & C460 KIT."""

    NORMAL_WIDTH = 1280
    NORMAL_HEIGHT = 480
    COMPACT_WIDTH = 680
    COMPACT_HEIGHT = 420

    def __init__(
        self,
        application: Adw.Application | None = None,
        *,
        config: AppConfig | None = None,
        credential_store: CredentialStoreBase | None = None,
        mock_mode: bool | None = None,
        compact_mode: bool | None = None,
        connection_mode: str | None = None,
        mock_scenario: str | None = None,
        mock_wake_delay_s: float = 1.2,
        force_headless: bool = False,
        persist_config: bool = True,
        auto_start_c210: bool = True,
        lan_probe_timeout_s: float = 1.0,
    ) -> None:
        super().__init__(application=application)
        load_app_css()

        self._config = config or AppConfig()
        self._persist_config = persist_config
        self._force_headless = force_headless
        self._mock_wake_delay_s = mock_wake_delay_s
        self._lan_probe_timeout_s = max(0.2, float(lan_probe_timeout_s))
        self._shutting_down = False
        self._cloud_client: TapoCloudClient | None = None
        self._mfa_dialog_open = False
        self._auto_probe_inflight = False
        self._last_auto_fallback_ts = 0.0

        # Credential store: real GNOME Keyring if available, else safe in-memory fallback
        if credential_store is not None:
            self._cred_store = credential_store
        else:
            real_store = CredentialStore()
            self._cred_store = real_store if real_store.available else MemoryCredentialStore()

        # Determine mock mode: explicit CLI flag, config flag, or clean first-run default
        defaults = default_cameras()
        c210_cfg = self._config.get_by_kind(CameraKind.C210_WIRED) or defaults[0]
        c460_cfg = self._config.get_by_kind(CameraKind.C460_BATTERY) or defaults[1]
        self._c210_config = c210_cfg
        self._c460_config = c460_cfg

        self._first_run_auto_mock = False
        raw_conn = (connection_mode or self._config.connection_mode or "auto").strip().lower()
        self._connection_mode: str = (
            raw_conn if raw_conn in ("auto", "lan", "cloud") else "auto"
        )
        if mock_mode is not None:
            self._mock_mode = bool(mock_mode)
        elif self._config.mock_mode:
            self._mock_mode = True
        elif not c210_cfg.host and not c460_cfg.host and self._connection_mode != "cloud":
            self._mock_mode = True
            self._first_run_auto_mock = True
        else:
            self._mock_mode = False

        if self._mock_mode:
            self._active_transport = "mock"
        elif self._connection_mode == "cloud":
            self._active_transport = "cloud"
        else:
            self._active_transport = "lan"

        scenario_str = mock_scenario or self._config.mock_scenario or "normal"
        try:
            self._mock_scenario = MockC460Scenario.from_cli(scenario_str)
        except ValueError:
            self._mock_scenario = MockC460Scenario.NORMAL

        self._compact_mode = (
            bool(compact_mode) if compact_mode is not None else bool(self._config.compact_mode)
        )
        self._is_fullscreen = False
        self._focused_kind: CameraKind | None = None
        self._c210_quality = StreamQuality.SUB
        self._c460_quality = (
            StreamQuality.MAIN if c460_cfg.c460_subtype == 0 else StreamQuality.SUB
        )
        self._privacy_enabled = False
        self._privacy_manual_override_transport: str | None = None
        self._privacy_auto_active = False
        self._c210_presets_loaded = False
        self._c460_tick_id: int | None = None
        self._last_c460_endpoint_label = ""
        self._last_c210_endpoint_label = ""

        # Background asyncio bridge
        self._async = _AsyncBridge()

        # Apply color scheme immediately (dark mode default)
        self._apply_color_scheme()

        # Window chrome & sizing
        self.set_title("Tapo Viewer")
        self.set_icon_name("io.github.onertipaday.TapoViewer")
        if self._compact_mode:
            self.set_default_size(self.COMPACT_WIDTH, self.COMPACT_HEIGHT)
            self.add_css_class("compact-window")
        else:
            self.set_default_size(self.NORMAL_WIDTH, self.NORMAL_HEIGHT)

        # Build players & adapters
        self._c210_player = GstCameraPlayer(
            camera_kind=CameraKind.C210_WIRED,
            muted=bool(self._config.muted_by_default),
            force_headless=self._force_headless,
            dispatch_on_main_loop=True,
            on_state_change=self._on_c210_player_state,
            on_metrics_update=self._on_c210_metrics,
            on_error=self._on_c210_error,
        )
        self._c460_player = GstCameraPlayer(
            camera_kind=CameraKind.C460_BATTERY,
            muted=bool(self._config.muted_by_default),
            auto_reconnect=False,
            force_headless=self._force_headless,
            dispatch_on_main_loop=True,
            on_state_change=self._on_c460_player_state,
            on_metrics_update=self._on_c460_metrics,
            on_error=self._on_c460_error,
        )

        self._c210_stream_adapter: StreamAdapter
        self._c210_control_adapter: ControlAdapter
        self._c460_stream_adapter: StreamAdapter
        self._c460_guard: C460SessionGuard
        self._build_adapters()

        # Build UI hierarchy
        self._build_ui()

        # Bind paintables immediately
        self._c210_card.set_paintable(self._c210_player.paintable)
        self._c460_card.set_paintable(self._c460_player.paintable)
        self._c210_card.set_muted(self._c210_player.muted)
        self._c460_card.set_muted(self._c460_player.muted)

        # Keyboard shortcuts controller
        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

        # Systemd-logind PrepareForSleep suspend monitor (tears down C460 & pipelines)
        self._suspend_monitor = SuspendMonitor(self._on_prepare_for_sleep)

        # Live GLib NetworkMonitor watcher for automatic Inside/Outside switching
        self._network_monitor = NetworkChangeMonitor(self._on_network_changed)

        # Clean teardown on window close
        self.connect("close-request", self._on_close_request)

        # Start C210 live preview automatically; C460 strictly stays SLEEPING!
        if auto_start_c210:
            GLib.idle_add(self._start_c210_initial)

        if self._first_run_auto_mock:
            GLib.idle_add(self._show_first_run_toast)

    # ------------------------------------------------------------------
    # Public Properties (also used by automated smoke & E2E tests)
    # ------------------------------------------------------------------

    @property
    def c210_card(self) -> C210CameraCard:
        return self._c210_card

    @property
    def c460_card(self) -> C460CameraCard:
        return self._c460_card

    @property
    def focus_view(self) -> FocusView:
        return self._focus_view

    @property
    def c210_player(self) -> GstCameraPlayer:
        return self._c210_player

    @property
    def c460_player(self) -> GstCameraPlayer:
        return self._c460_player

    @property
    def c210_stream_adapter(self) -> StreamAdapter:
        return self._c210_stream_adapter

    @property
    def c210_control_adapter(self) -> ControlAdapter:
        return self._c210_control_adapter

    @property
    def c460_stream_adapter(self) -> StreamAdapter:
        return self._c460_stream_adapter

    @property
    def c460_guard(self) -> C460SessionGuard:
        return self._c460_guard

    @property
    def suspend_monitor(self) -> SuspendMonitor:
        return self._suspend_monitor

    @property
    def mock_mode(self) -> bool:
        return self._mock_mode

    @property
    def connection_mode(self) -> str:
        return self._connection_mode

    @property
    def active_transport(self) -> str:
        return self._active_transport

    @property
    def compact_mode(self) -> bool:
        return self._compact_mode

    @property
    def active_view(self) -> str:
        return self._view_stack.get_visible_child_name() or "dashboard"

    @property
    def focused_camera_kind(self) -> CameraKind | None:
        return self._focused_kind

    @property
    def privacy_enabled(self) -> bool:
        return self._privacy_enabled

    @property
    def auto_privacy_c210_at_home(self) -> bool:
        return bool(self._config.auto_privacy_c210_at_home)

    @property
    def dashboard_orientation(self) -> Gtk.Orientation:
        return self._grid_box.get_orientation()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self._toolbar_view = Adw.ToolbarView()

        # Minimal Adw.HeaderBar
        self._header_bar = Adw.HeaderBar()
        self._header_bar.set_show_end_title_buttons(True)
        self._header_bar.set_show_start_title_buttons(True)

        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        title_box.set_valign(Gtk.Align.CENTER)
        self._header_title_lbl = Gtk.Label(label="Tapo Viewer")
        self._header_title_lbl.add_css_class("heading")
        title_box.append(self._header_title_lbl)

        self._mode_badge = Gtk.Label()
        self._mode_badge.add_css_class("mode-pill")

        self._mode_popover = Gtk.Popover()
        mode_menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        mode_menu_box.set_margin_top(6)
        mode_menu_box.set_margin_bottom(6)
        mode_menu_box.set_margin_start(6)
        mode_menu_box.set_margin_end(6)
        for mode_val, mode_label in (
            (ConnectionMode.AUTO.value, "Auto (Home LAN → Cloud)"),
            (ConnectionMode.LAN.value, "Home LAN Only"),
            (ConnectionMode.CLOUD.value, "Tapo Cloud Relay (Remote)"),
        ):
            btn = Gtk.Button(label=mode_label)
            btn.add_css_class("flat")
            btn.connect("clicked", self._on_mode_menu_clicked, mode_val)
            mode_menu_box.append(btn)
        self._mode_popover.set_child(mode_menu_box)

        self._mode_btn = Gtk.MenuButton()
        self._mode_btn.add_css_class("mode-pill-btn")
        self._mode_btn.set_child(self._mode_badge)
        self._mode_btn.set_popover(self._mode_popover)
        self._mode_btn.set_tooltip_text("Switch connection mode (Auto / Home LAN / Cloud Relay)")
        title_box.append(self._mode_btn)
        self._update_mode_badge()
        self._header_bar.set_title_widget(title_box)

        # HeaderBar Back button (shown in windowed Focus View so video top-left stays clear)
        self._header_back_btn = Gtk.Button()
        hb_back_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        hb_back_box.append(Gtk.Image.new_from_icon_name("go-previous-symbolic"))
        hb_back_box.append(Gtk.Label(label="Dashboard"))
        self._header_back_btn.set_child(hb_back_box)
        self._header_back_btn.set_tooltip_text("Return to Dashboard (Esc)")
        self._header_back_btn.connect("clicked", lambda _b: self.exit_focus())
        self._header_back_btn.set_visible(False)
        self._header_bar.pack_start(self._header_back_btn)

        # Compact "Glance" window toggle (Ctrl+G)
        self._compact_btn = Gtk.ToggleButton()
        self._compact_btn.set_icon_name("view-grid-symbolic")
        self._compact_btn.set_tooltip_text("Compact Glance Window (Ctrl+G)")
        self._compact_btn.set_active(self._compact_mode)
        self._compact_signal_id = self._compact_btn.connect(
            "toggled", self._on_compact_toggled
        )
        self._header_bar.pack_end(self._compact_btn)

        # Fullscreen toggle (F)
        self._fullscreen_btn = Gtk.Button.new_from_icon_name("view-fullscreen-symbolic")
        self._fullscreen_btn.set_tooltip_text("Toggle Fullscreen (F)")
        self._fullscreen_btn.connect("clicked", lambda _b: self.toggle_fullscreen())
        self._header_bar.pack_end(self._fullscreen_btn)

        # Preferences button (Ctrl+,)
        self._prefs_btn = Gtk.Button.new_from_icon_name("emblem-system-symbolic")
        self._prefs_btn.set_tooltip_text("Preferences (Ctrl+,)")
        self._prefs_btn.connect("clicked", lambda _b: self.open_preferences())
        self._header_bar.pack_end(self._prefs_btn)

        self._toolbar_view.add_top_bar(self._header_bar)

        # Toast overlay wrapping Dashboard / Focus stack
        self._toast_overlay = Adw.ToastOverlay()
        self._view_stack = Gtk.Stack()
        self._view_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._view_stack.set_transition_duration(200)
        self._toast_overlay.set_child(self._view_stack)

        # Dashboard 2-up responsive grid
        dash_root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        dash_root.add_css_class("dashboard-root")
        dash_root.set_hexpand(True)
        dash_root.set_vexpand(True)

        self._grid_box = Gtk.Box(
            orientation=(
                Gtk.Orientation.VERTICAL
                if self._compact_mode
                else Gtk.Orientation.HORIZONTAL
            ),
            spacing=14,
        )
        self._grid_box.set_homogeneous(True)
        self._grid_box.set_hexpand(True)
        self._grid_box.set_vexpand(True)

        self._c210_card = C210CameraCard(
            self._c210_config,
            on_expand=lambda: self.enter_focus(CameraKind.C210_WIRED),
            on_snapshot=lambda: self.take_snapshot(CameraKind.C210_WIRED),
            on_recordings=lambda: self.open_recordings(CameraKind.C210_WIRED),
            on_toggle_mute=lambda: self.toggle_mute(CameraKind.C210_WIRED),
            on_toggle_privacy=lambda enabled: self.set_privacy_mode(enabled, manual=True),
            on_disable_privacy=lambda: self.set_privacy_mode(False, manual=True),
            on_retry=self._reconnect_c210,
        )
        self._c460_card = C460CameraCard(
            self._c460_config,
            on_wake=self.wake_c460,
            on_cancel_wake=self.cancel_c460_wake,
            on_extend=self.extend_c460,
            on_end_live_view=self.end_c460_live_view,
            on_expand=lambda: self.enter_focus(CameraKind.C460_BATTERY),
            on_snapshot=lambda: self.take_snapshot(CameraKind.C460_BATTERY),
            on_recordings=lambda: self.open_recordings(CameraKind.C460_BATTERY),
            on_toggle_mute=lambda: self.toggle_mute(CameraKind.C460_BATTERY),
        )

        self._grid_box.append(self._c210_card)
        self._grid_box.append(self._c460_card)
        dash_root.append(self._grid_box)
        self._view_stack.add_named(dash_root, "dashboard")

        # Focus single-camera view
        self._focus_view = FocusView(
            on_back=self.exit_focus,
            on_snapshot=lambda: self.take_snapshot(self._focused_kind),
            on_recordings=lambda: self.open_recordings(self._focused_kind or CameraKind.C210_WIRED),
            on_toggle_mute=lambda: self.toggle_mute(self._focused_kind),
            on_toggle_fullscreen=self.toggle_fullscreen,
            on_ptz_move=self._on_ptz_move,
            on_ptz_stop=self._on_ptz_stop,
            on_goto_preset=self._on_goto_preset,
            on_toggle_privacy=lambda enabled: self.set_privacy_mode(enabled, manual=True),
            on_toggle_c460_quality=self._on_c460_quality_changed,
            on_c460_extend=self.extend_c460,
            on_c460_end_live_view=self.end_c460_live_view,
        )
        self._view_stack.add_named(self._focus_view, "focus")
        self._view_stack.set_visible_child_name("dashboard")

        self._toolbar_view.set_content(self._toast_overlay)
        self.set_content(self._toolbar_view)

        # Responsive Libadwaita breakpoint: stack vertically below 760sp width
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 760sp"))
        bp.add_setter(self._grid_box, "orientation", Gtk.Orientation.VERTICAL)
        self.add_breakpoint(bp)

    def _update_mode_badge(self) -> None:
        self._mode_badge.remove_css_class("mode-pill-mock")
        self._mode_badge.remove_css_class("mode-pill-lan")
        self._mode_badge.remove_css_class("mode-pill-cloud")
        if self._mock_mode:
            scen = self._mock_scenario.value
            label = "Mock Mode" if scen == "normal" else f"Mock · {scen}"
            self._mode_badge.set_label(label)
            self._mode_badge.add_css_class("mode-pill-mock")
            self._mode_btn.set_sensitive(False)
        elif self._active_transport == "cloud":
            label = "Outside · Cloud Relay" if self._connection_mode == "auto" else "Cloud Relay"
            self._mode_badge.set_label(label)
            self._mode_badge.add_css_class("mode-pill-cloud")
            self._mode_btn.set_sensitive(True)
        else:
            label = "Inside · Home LAN" if self._connection_mode == "auto" else "Home LAN"
            self._mode_badge.set_label(label)
            self._mode_badge.add_css_class("mode-pill-lan")
            self._mode_btn.set_sensitive(True)

    def _on_mode_menu_clicked(self, _btn: Gtk.Button, mode: str) -> None:
        self._mode_popover.popdown()
        self.set_connection_mode(mode)

    def _resolve_cloud_email(self) -> str:
        if self._config.cloud_email and self._config.cloud_email.strip():
            return self._config.cloud_email.strip()
        for cam in (self._c460_config, self._c210_config):
            if cam.username and "@" in cam.username:
                return cam.username.strip()
        return ""

    def _get_cloud_client(self) -> TapoCloudClient:
        email = self._resolve_cloud_email()
        if self._cloud_client is None:
            self._cloud_client = TapoCloudClient(
                email=email,
                credential_store=self._cred_store,
                password_camera_id=self._c460_config.camera_id,
            )
        else:
            self._cloud_client.email = email
        return self._cloud_client

    def set_connection_mode(self, mode: str) -> None:
        """Switch connection transport mode (`auto`, `lan`, `cloud`) cleanly."""
        normalized = mode.strip().lower()
        if normalized not in ("auto", "lan", "cloud"):
            return
        if self._mock_mode:
            return
        self._connection_mode = normalized
        self._config.connection_mode = normalized
        if self._persist_config:
            try:
                save_config(self._config)
            except Exception as exc:
                logger.warning("Failed to save connection_mode: %s", exc)

        self._privacy_manual_override_transport = None
        if normalized == "cloud":
            self._active_transport = "cloud"
            self._rebuild_adapters_after_config_change(start_c210=False)
            self._update_mode_badge()
            self.show_toast("Switched to Tapo Cloud Relay (Remote)")
            if not self._apply_auto_privacy_for_transport("cloud"):
                self._open_c210_stream(self._c210_quality)
        elif normalized == "lan":
            self._active_transport = "lan"
            self._rebuild_adapters_after_config_change(start_c210=False)
            self._update_mode_badge()
            self.show_toast("Switched to Home LAN")
            if not self._apply_auto_privacy_for_transport("lan"):
                self._open_c210_stream(self._c210_quality)
        else:
            # Auto: probe LAN first, fall back to Cloud Relay if unreachable.
            self._active_transport = "lan"
            self._rebuild_adapters_after_config_change(start_c210=False)
            self._update_mode_badge()
            self._start_auto_transport_probe()

    def _apply_color_scheme(self) -> None:
        style_mgr = Adw.StyleManager.get_default()
        if self._config.dark_mode:
            style_mgr.set_color_scheme(Adw.ColorScheme.PREFER_DARK)
        else:
            style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)

    # ------------------------------------------------------------------
    # Adapter Construction
    # ------------------------------------------------------------------

    def _build_adapters(self) -> None:
        if self._mock_mode:
            c210_stream = MockC210StreamAdapter()
            c210_ctrl = MockC210ControlAdapter(
                stream_adapter=c210_stream,
                on_ptz_change=self._on_mock_ptz_changed,
                on_privacy_change=self._on_mock_privacy_changed,
            )
            c460_stream: StreamAdapter = MockC460StreamAdapter(
                scenario=self._mock_scenario,
                wake_delay_s=self._mock_wake_delay_s,
            )
        else:
            if self._active_transport == "cloud":
                cloud_client = self._get_cloud_client()
                c210_stream = TapoCloudStreamAdapter(self._c210_config, cloud_client)
                c210_ctrl = TapoCloudControlAdapter(self._c210_config, cloud_client)
                c460_stream = TapoCloudStreamAdapter(self._c460_config, cloud_client)
            else:
                c210_stream = C210RtspAdapter(
                    self._c210_config,
                    credential_store=self._cred_store,
                    account_type=ACCOUNT_C210_CAMERA,
                )
                cloud_email = self._resolve_cloud_email()
                c210_privacy_fallback = (
                    TapoCloudControlAdapter(self._c210_config, self._get_cloud_client())
                    if cloud_email
                    else None
                )
                c210_ctrl = C210ControlAdapter(
                    self._c210_config,
                    credential_store=self._cred_store,
                    account_type=ACCOUNT_C210_CAMERA,
                    privacy_fallback=c210_privacy_fallback,
                )
                if self._c460_config.c460_adapter == "pytapo":
                    c460_stream = C460PyTapoAdapter(
                        self._c460_config,
                        credential_store=self._cred_store,
                        account_type=ACCOUNT_C460_CLOUD,
                    )
                elif self._c460_config.c460_adapter == "mock":
                    c460_stream = MockC460StreamAdapter(
                        scenario=self._mock_scenario,
                        wake_delay_s=self._mock_wake_delay_s,
                    )
                else:
                    lan_c460 = C460Go2RtcAdapter(
                        self._c460_config,
                        credential_store=self._cred_store,
                        account_type=ACCOUNT_C460_CLOUD,
                    )
                    cloud_email = self._resolve_cloud_email()
                    if cloud_email:
                        cloud_client = self._get_cloud_client()
                        cloud_4k = TapoCloudStreamAdapter(self._c460_config, cloud_client)

                        def _fetch_c460_telemetry() -> SessionTelemetry | None:
                            try:
                                dev = cloud_client.find_camera(self._c460_config)
                                return cloud_client.get_device_telemetry(dev)
                            except Exception:
                                return None

                        c460_stream = C460HybridAdapter(
                            lan_adapter=lan_c460,
                            cloud_4k_adapter=cloud_4k,
                            lan_host=self._c460_config.host,
                            telemetry_fetcher=_fetch_c460_telemetry,
                        )
                    else:
                        c460_stream = lan_c460

        self._c210_stream_adapter = c210_stream
        self._c210_control_adapter = c210_ctrl
        self._c460_stream_adapter = c460_stream
        self._c460_guard = C460SessionGuard(
            c460_stream,
            default_seconds=float(self._config.default_c460_seconds),
            max_session_seconds=float(
                max(self._config.default_c460_seconds, self._c460_config.c460_max_session_seconds)
            ),
            on_state_change=self._on_c460_guard_state_from_loop,
        )

    # ------------------------------------------------------------------
    # C210 Lifecycle (Wired Indoor — Always Live on Launch)
    # ------------------------------------------------------------------

    def _start_c210_initial(self) -> bool:
        if not self._shutting_down:
            if not self._mock_mode and self._connection_mode == "auto":
                self._start_auto_transport_probe()
            elif not self._apply_auto_privacy_for_transport(self._active_transport):
                self._open_c210_stream(StreamQuality.SUB)
        return GLib.SOURCE_REMOVE

    def _apply_auto_privacy_for_transport(
        self,
        transport: str,
        *,
        force: bool = False,
    ) -> bool:
        """Apply automatic C210 privacy when Inside Home LAN and re-arm when Outside.

        Returns True when auto-privacy takes ownership of the C210 state (so the
        caller should not immediately open an RTSP stream while closing privacy).
        """
        if not self._config.auto_privacy_c210_at_home:
            return False
        if transport not in ("lan", "cloud"):
            return False
        if not force and self._privacy_manual_override_transport == transport:
            return False

        if transport == "lan":
            if self._privacy_enabled and self._privacy_auto_active:
                return True
            self._privacy_auto_active = True
            self.set_privacy_mode(True, manual=False, reason="home_lan")
            return True

        # Away from home ("cloud"): re-arm C210 automatically if currently shielded.
        if self._privacy_enabled:
            self._privacy_auto_active = False
            self.set_privacy_mode(False, manual=False, reason="away_cloud")
            return True
        self._privacy_auto_active = False
        return False

    def _start_auto_transport_probe(self, *, start_c210_if_unchanged: bool = True) -> None:
        """Detect Inside (Home LAN) vs Outside (Cloud Relay) and switch seamlessly."""
        if self._auto_probe_inflight or self._shutting_down or self._mock_mode:
            return
        self._auto_probe_inflight = True
        if start_c210_if_unchanged and not self._privacy_enabled:
            self._c210_card.set_camera_state(CameraState.CONNECTING)

        async def _probe() -> tuple[str, str]:
            return await detect_transport(
                c210_host=self._c210_config.host,
                c210_port=self._c210_config.rtsp_port,
                home_wifi_ssid=self._config.home_wifi_ssid,
                timeout_s=self._lan_probe_timeout_s,
            )

        def _on_probed(result: tuple[str, str]) -> None:
            self._auto_probe_inflight = False
            if self._shutting_down or self._mock_mode or self._connection_mode != "auto":
                return
            desired, _reason = result
            if desired != self._active_transport:
                self._privacy_manual_override_transport = None
                self._active_transport = desired
                self._rebuild_adapters_after_config_change(start_c210=False)
                self._update_mode_badge()
                if desired == "cloud":
                    self.show_toast("Outside home — switched to Tapo Cloud Relay")
                else:
                    self.show_toast("Inside home — switched to Home LAN")
                if not self._apply_auto_privacy_for_transport(desired):
                    self._open_c210_stream(self._c210_quality)
            elif start_c210_if_unchanged:
                self._update_mode_badge()
                if not self._apply_auto_privacy_for_transport(desired):
                    self._open_c210_stream(self._c210_quality)

        def _on_err(_exc: Exception) -> None:
            self._auto_probe_inflight = False
            if self._shutting_down:
                return
            if start_c210_if_unchanged and not self._privacy_enabled:
                self._open_c210_stream(self._c210_quality)

        self._async.submit(_probe(), on_done=_on_probed, on_error=_on_err)

    def _on_network_changed(self, network_available: bool) -> None:
        """Re-evaluate Inside/Outside transport when the workstation switches networks."""
        if self._shutting_down or self._mock_mode or self._connection_mode != "auto":
            return
        if not network_available:
            return
        need_restart = (not self._privacy_enabled) and self._c210_player.state in (
            CameraState.ERROR,
            CameraState.SLEEPING,
            CameraState.RECONNECTING,
        )
        self._start_auto_transport_probe(start_c210_if_unchanged=need_restart)

    def _reconnect_c210(self) -> None:
        self._open_c210_stream(self._c210_quality)

    def _open_c210_stream(self, quality: StreamQuality) -> None:
        if self._privacy_enabled:
            self._c210_card.set_camera_state(CameraState.PRIVACY)
            return
        self._c210_quality = quality
        self._c210_card.set_camera_state(CameraState.CONNECTING)

        def _on_endpoint(endpoint: StreamEndpoint) -> None:
            if self._shutting_down or self._privacy_enabled:
                return
            self._last_c210_endpoint_label = endpoint.label or endpoint.redacted_uri
            if self._c210_player.current_endpoint is None:
                self._c210_player.play(endpoint)
            else:
                self._c210_player.switch_endpoint(endpoint)

        def _on_err(exc: Exception) -> None:
            if self._shutting_down:
                return
            if isinstance(exc, TapoCloudMfaRequiredError):
                self._prompt_cloud_mfa(exc, retry_callback=lambda: self._open_c210_stream(quality))
                return
            msg = redact_secrets(str(exc))
            self._c210_card.set_camera_state(CameraState.ERROR, msg)

        self._async.submit(
            self._c210_stream_adapter.open_stream(quality),
            on_done=_on_endpoint,
            on_error=_on_err,
        )

    def _on_c210_player_state(self, state: CameraState) -> None:
        if self._shutting_down:
            return
        if self._privacy_enabled:
            self._c210_card.set_camera_state(CameraState.PRIVACY)
            return
        self._c210_card.set_camera_state(state)

    def _on_c210_metrics(self, metrics: PlaybackMetrics) -> None:
        if self._focused_kind == CameraKind.C210_WIRED:
            self._focus_view.update_metrics(metrics, self._last_c210_endpoint_label)

    def _on_c210_error(self, message: str) -> None:
        if self._shutting_down or self._privacy_enabled:
            return
        safe_msg = redact_secrets(message)
        self._c210_card.set_camera_state(CameraState.ERROR, safe_msg)
        # In Auto mode, if Home LAN fails mid-session (e.g., VPN enabled or left home),
        # automatically re-probe and fail over to Tapo Cloud Relay.
        if (
            not self._mock_mode
            and self._connection_mode == "auto"
            and self._active_transport == "lan"
            and (time.monotonic() - self._last_auto_fallback_ts) >= 15.0
        ):
            self._last_auto_fallback_ts = time.monotonic()
            self._start_auto_transport_probe(start_c210_if_unchanged=False)
            return
        self.show_toast(f"C210 stream error: {safe_msg}")

    # ------------------------------------------------------------------
    # C460 Lifecycle (Battery + Solar — Strict Click-to-Wake)
    # ------------------------------------------------------------------

    def wake_c460(self, quality: StreamQuality | None = None) -> None:
        """Explicitly wake the C460 battery camera (NEVER called on launch)."""
        if self._shutting_down:
            return
        target_quality = quality or self._c460_quality
        self._c460_quality = target_quality
        self._async.submit(self._c460_guard.wake_live_view(target_quality))

    def cancel_c460_wake(self) -> None:
        """Cancel an in-flight C460 wake attempt cleanly."""
        if self._shutting_down:
            return
        self._async.submit(self._c460_guard.cancel_wake())

    def extend_c460(self) -> None:
        """Extend an active C460 live session by +2m (capped at max_session_seconds)."""
        if self._shutting_down:
            return

        async def _do_extend() -> SessionSnapshot:
            return self._c460_guard.extend(120.0)

        self._async.submit(_do_extend())

    def end_c460_live_view(self, reason: str = "user_requested") -> None:
        """Immediately end the active C460 live session and cache last frame in memory."""
        if self._shutting_down:
            return
        # Capture memory-only last frame right before stopping GStreamer pipeline
        # (unless privacy mode is currently enabled!).
        self._cache_c460_last_frame_in_memory()
        self._c460_player.stop()
        self._stop_c460_ui_tick()
        def _on_end_done(snap: SessionSnapshot) -> None:
            if snap.state == CameraState.SLEEPING:
                self.show_toast("Tapo C460 live view ended")

        self._async.submit(
            self._c460_guard.end_live_view(reason=reason),
            on_done=_on_end_done,
        )
        if self._focused_kind == CameraKind.C460_BATTERY:
            self.exit_focus()

    def _cache_c460_last_frame_in_memory(self) -> None:
        if self._privacy_enabled:
            self._c460_card.clear_cached_frame()
            return
        if self._c460_player.state == CameraState.LIVE:
            texture = self._c460_player.capture_paintable_texture(timeout_s=1.0)
            if texture is not None:
                self._c460_card.set_cached_frame(texture, seen_at=time.time())

    def _on_c460_guard_state_from_loop(self, snapshot: SessionSnapshot) -> None:
        """Marshal C460SessionGuard state snapshots onto the GTK main thread."""
        GLib.idle_add(self._apply_c460_snapshot_on_main, snapshot)

    def _apply_c460_snapshot_on_main(self, snapshot: SessionSnapshot) -> bool:
        if self._shutting_down:
            return GLib.SOURCE_REMOVE

        self._c460_card.apply_session_snapshot(snapshot)
        self._focus_view.apply_c460_snapshot(snapshot)

        if snapshot.state == CameraState.LIVE and snapshot.active_endpoint is not None:
            endpoint = snapshot.active_endpoint
            self._last_c460_endpoint_label = endpoint.label or endpoint.redacted_uri
            if self._c460_player.current_endpoint != endpoint:
                self._c460_player.play(endpoint)
            self._start_c460_ui_tick()
        elif snapshot.state in (CameraState.SLEEPING, CameraState.ERROR):
            if self._c460_player.state == CameraState.LIVE:
                self._cache_c460_last_frame_in_memory()
            self._c460_player.stop()
            self._stop_c460_ui_tick()
            if snapshot.state == CameraState.ERROR and snapshot.last_error:
                self.show_toast(f"C460: {redact_secrets(snapshot.last_error)}")
            if self._focused_kind == CameraKind.C460_BATTERY:
                self.exit_focus()

        return GLib.SOURCE_REMOVE

    def _start_c460_ui_tick(self) -> None:
        if self._c460_tick_id is not None:
            return
        self._c460_tick_id = GLib.timeout_add(250, self._on_c460_ui_tick)

    def _stop_c460_ui_tick(self) -> None:
        if self._c460_tick_id is not None:
            GLib.source_remove(self._c460_tick_id)
            self._c460_tick_id = None

    def _on_c460_ui_tick(self) -> bool:
        if self._shutting_down or self._c460_guard.state != CameraState.LIVE:
            self._c460_tick_id = None
            return GLib.SOURCE_REMOVE
        snap = self._c460_guard.get_snapshot()
        self._c460_card.apply_session_snapshot(snap)
        self._focus_view.apply_c460_snapshot(snap)
        if self._focused_kind == CameraKind.C460_BATTERY:
            self._focus_view.update_metrics(
                self._c460_player.get_metrics(), self._last_c460_endpoint_label
            )
        return GLib.SOURCE_CONTINUE

    def _on_c460_player_state(self, state: CameraState) -> None:
        if self._shutting_down:
            return
        if state == CameraState.ERROR and self._c460_guard.state == CameraState.LIVE:
            # Never auto-wake/reconnect on mid-stream stall — end live view cleanly!
            self._cache_c460_last_frame_in_memory()
            self._c460_player.stop()
            self._async.submit(self._c460_guard.end_live_view(reason="stream_stall"))
            self.show_toast("Tapo C460 stream stalled — live view ended cleanly")

    def _on_c460_metrics(self, metrics: PlaybackMetrics) -> None:
        if self._focused_kind == CameraKind.C460_BATTERY:
            self._focus_view.update_metrics(metrics, self._last_c460_endpoint_label)

    def _on_c460_error(self, message: str) -> None:
        if self._shutting_down:
            return
        safe_msg = redact_secrets(message)
        if self._c460_guard.state == CameraState.LIVE:
            self._cache_c460_last_frame_in_memory()
            self._c460_player.stop()
            self._async.submit(self._c460_guard.end_live_view(reason="stream_error"))
        self.show_toast(f"C460 stream error: {safe_msg}")

    def _on_c460_quality_changed(self, quality: StreamQuality) -> None:
        self._c460_quality = quality
        if self._c460_guard.state == CameraState.LIVE:
            self.wake_c460(quality)

    # ------------------------------------------------------------------
    # Focus View Navigation (1 / 2 / Esc / Card Click)
    # ------------------------------------------------------------------

    def enter_focus(self, kind: CameraKind) -> None:
        """Transition smoothly from 2-up dashboard into single-camera Focus View."""
        if kind == CameraKind.C460_BATTERY:
            if self._c460_guard.state != CameraState.LIVE:
                self.show_toast("Click 'Wake Live View' on Tapo C460 first (battery-safe)")
                return
            self._focused_kind = CameraKind.C460_BATTERY
            self._focus_view.set_camera(
                self._c460_config,
                self._c460_player.paintable,
                quality=self._c460_quality,
                muted=self._c460_player.muted,
                privacy_enabled=False,
            )
            self._focus_view.apply_c460_snapshot(self._c460_guard.get_snapshot())
            self._focus_view.update_metrics(
                self._c460_player.get_metrics(), self._last_c460_endpoint_label
            )
            self._header_back_btn.set_visible(True)
            self._header_title_lbl.set_label(self._c460_config.name)
            self._focus_view.set_top_overlay_visible(self._is_fullscreen)
            self._view_stack.set_visible_child_name("focus")
            return

        # C210 Focus: auto-upgrade from stream2 (SUB) to stream1 (MAIN, 3MP HD)
        self._focused_kind = CameraKind.C210_WIRED
        self._focus_view.set_camera(
            self._c210_config,
            self._c210_player.paintable,
            quality=StreamQuality.MAIN,
            muted=self._c210_player.muted,
            privacy_enabled=self._privacy_enabled,
        )
        self._focus_view.update_metrics(
            self._c210_player.get_metrics(), self._last_c210_endpoint_label
        )
        self._header_back_btn.set_visible(True)
        self._header_title_lbl.set_label(f"{self._c210_config.name} · 3MP HD")
        self._focus_view.set_top_overlay_visible(self._is_fullscreen)
        self._view_stack.set_visible_child_name("focus")
        if not self._privacy_enabled and self._c210_quality != StreamQuality.MAIN:
            self._open_c210_stream(StreamQuality.MAIN)
        self._load_c210_presets_lazily()

    def exit_focus(self) -> None:
        """Return from Focus View to 2-up dashboard, dropping C210 back to stream2."""
        was_c210 = self._focused_kind == CameraKind.C210_WIRED
        self._focused_kind = None
        self._focus_view.stop_hud_timer()
        self._header_back_btn.set_visible(False)
        self._header_title_lbl.set_label("Tapo Viewer")
        self._toolbar_view.set_reveal_top_bars(True)
        self._view_stack.set_visible_child_name("dashboard")
        if was_c210 and not self._privacy_enabled and self._c210_quality != StreamQuality.SUB:
            self._open_c210_stream(StreamQuality.SUB)

    # ------------------------------------------------------------------
    # C210 PTZ, Presets & Privacy Shutter
    # ------------------------------------------------------------------

    def _load_c210_presets_lazily(self) -> None:
        if self._c210_presets_loaded:
            return
        self._c210_presets_loaded = True

        def _done(presets: list[tuple[str, str]]) -> None:
            if not self._shutting_down:
                self._focus_view.set_presets(presets)

        self._async.submit(
            self._c210_control_adapter.list_presets(),
            on_done=_done,
            on_error=lambda exc: logger.debug("Unable to load C210 presets: %s", exc),
        )

    def _on_ptz_move(self, pan: float, tilt: float) -> None:
        self._focus_view.wake_hud()
        self._async.submit(
            self._c210_control_adapter.move_ptz(pan, tilt, duration_s=0.25),
            on_error=lambda exc: self.show_toast(f"PTZ: {redact_secrets(str(exc))}"),
        )

    def _on_ptz_stop(self) -> None:
        self._focus_view.wake_hud()
        self._async.submit(self._c210_control_adapter.stop_ptz())

    def _on_goto_preset(self, preset_id: str, preset_name: str) -> None:
        self._focus_view.wake_hud()
        self._async.submit(
            self._c210_control_adapter.goto_preset(preset_id),
            on_done=lambda _res: self.show_toast(f"Moved to preset: {preset_name}"),
            on_error=lambda exc: self.show_toast(f"Preset error: {redact_secrets(str(exc))}"),
        )

    def _on_mock_ptz_changed(self, pan: float, tilt: float, label: str | None) -> None:
        self._c210_player.update_mock_ptz(pan, tilt, label=label)

    def _on_mock_privacy_changed(self, enabled: bool) -> None:
        GLib.idle_add(self._apply_privacy_ui, enabled)

    def set_privacy_mode(
        self,
        enabled: bool,
        *,
        manual: bool = True,
        reason: str | None = None,
    ) -> None:
        """Toggle C210 privacy shutter and immediately purge any C460 cached frame."""
        if manual:
            self._privacy_manual_override_transport = self._active_transport
            self._privacy_auto_active = False
        if enabled:
            # Privacy invariant: clear memory-only C460 last frame immediately!
            self._c460_card.clear_cached_frame()

        def _done(resulting_state: bool) -> None:
            if not manual:
                self._privacy_auto_active = bool(resulting_state and reason == "home_lan")
            self._apply_privacy_ui(resulting_state)
            if reason == "home_lan" and resulting_state:
                self.show_toast("At home — Tapo C210 privacy shutter closed")
            elif reason == "away_cloud" and not resulting_state:
                self.show_toast("Away from home — Tapo C210 re-armed")
            else:
                self.show_toast(
                    "Privacy mode enabled" if resulting_state else "Privacy mode disabled"
                )

        def _err(exc: Exception) -> None:
            if not manual:
                self._privacy_auto_active = False
            # Revert toggles on failure
            self._focus_view.set_privacy_mode(self._privacy_enabled)
            self._c210_card.set_privacy_state(
                self._privacy_enabled, auto_at_home=self._privacy_auto_active
            )
            if isinstance(exc, TapoCloudMfaRequiredError):
                self._prompt_cloud_mfa(
                    exc,
                    retry_callback=lambda: self.set_privacy_mode(
                        enabled, manual=manual, reason=reason
                    ),
                )
                return
            self.show_toast(redact_secrets(str(exc)))

        self._async.submit(
            self._c210_control_adapter.set_privacy_mode(enabled),
            on_done=_done,
            on_error=_err,
        )

    def _apply_privacy_ui(self, enabled: bool) -> bool:
        self._privacy_enabled = bool(enabled)
        if not self._privacy_enabled:
            self._privacy_auto_active = False
        self._focus_view.set_privacy_mode(self._privacy_enabled)
        self._c210_card.set_privacy_state(
            self._privacy_enabled, auto_at_home=self._privacy_auto_active
        )
        if self._privacy_enabled:
            self._c460_card.clear_cached_frame()
            self._c210_player.stop()
            self._c210_card.set_camera_state(CameraState.PRIVACY)
        else:
            target = (
                StreamQuality.MAIN
                if self._focused_kind == CameraKind.C210_WIRED
                else StreamQuality.SUB
            )
            self._open_c210_stream(target)
        return GLib.SOURCE_REMOVE

    # ------------------------------------------------------------------
    # Audio, Snapshots, Compact Mode, Fullscreen & Preferences
    # ------------------------------------------------------------------

    def toggle_mute(self, kind: CameraKind | None = None) -> bool:
        target = kind or self._focused_kind or CameraKind.C210_WIRED
        if target == CameraKind.C460_BATTERY:
            muted = self._c460_player.toggle_mute()
            self._c460_card.set_muted(muted)
        else:
            muted = self._c210_player.toggle_mute()
            self._c210_card.set_muted(muted)
        if self._focused_kind == target:
            self._focus_view.set_muted(muted)
        return muted

    def take_snapshot(self, kind: CameraKind | None = None) -> Path | None:
        """Save an explicit user-triggered PNG snapshot to ~/Pictures/Tapo."""
        target = kind or self._focused_kind or CameraKind.C210_WIRED
        player = (
            self._c460_player
            if target == CameraKind.C460_BATTERY
            else self._c210_player
        )
        slug = "c460" if target == CameraKind.C460_BATTERY else "c210"
        png_bytes = player.capture_frame_png_bytes(timeout_s=2.0)
        if not png_bytes:
            self.show_toast("No live video frame available to snapshot yet")
            return None

        out_dir = snapshots_dir(create=True)
        assert_not_in_dropbox(out_dir)
        stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = out_dir / f"tapo_{slug}_{stamp}.png"
        out_path.write_bytes(png_bytes)

        toast = Adw.Toast.new(f"Snapshot saved: {out_path.name}")
        toast.set_button_label("Open Folder")
        toast.connect("button-clicked", lambda _t, p=out_dir: self._open_folder(p))
        self._toast_overlay.add_toast(toast)
        return out_path

    def _open_folder(self, folder: Path) -> None:
        try:
            launcher = Gtk.UriLauncher.new(folder.as_uri())
            launcher.launch(self, None, None)
        except Exception as exc:
            logger.debug("Could not open snapshot folder: %s", exc)

    def toggle_compact_mode(self) -> bool:
        self._set_compact_mode(not self._compact_mode)
        return self._compact_mode

    def _on_compact_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._set_compact_mode(btn.get_active())

    def _set_compact_mode(self, enabled: bool) -> None:
        self._compact_mode = bool(enabled)
        self._compact_btn.handler_block(self._compact_signal_id)
        try:
            self._compact_btn.set_active(self._compact_mode)
        finally:
            self._compact_btn.handler_unblock(self._compact_signal_id)

        if self._compact_mode:
            if self._is_fullscreen:
                self.unfullscreen()
                self._is_fullscreen = False
            self.add_css_class("compact-window")
            self._grid_box.set_orientation(Gtk.Orientation.VERTICAL)
            self.set_default_size(self.COMPACT_WIDTH, self.COMPACT_HEIGHT)
        else:
            self.remove_css_class("compact-window")
            self._grid_box.set_orientation(Gtk.Orientation.HORIZONTAL)
            self.set_default_size(self.NORMAL_WIDTH, self.NORMAL_HEIGHT)

    def toggle_fullscreen(self) -> bool:
        if self._is_fullscreen:
            self.unfullscreen()
            self._is_fullscreen = False
            self._toolbar_view.set_reveal_top_bars(True)
            self._fullscreen_btn.set_icon_name("view-fullscreen-symbolic")
        else:
            self.fullscreen()
            self._is_fullscreen = True
            if self.active_view == "focus":
                self._toolbar_view.set_reveal_top_bars(False)
            self._fullscreen_btn.set_icon_name("view-restore-symbolic")
        self._focus_view.set_fullscreen_state(self._is_fullscreen)
        self._focus_view.set_top_overlay_visible(self._is_fullscreen)
        return self._is_fullscreen

    def open_preferences(self) -> TapoPreferencesDialog:
        self._config.mock_mode = self._mock_mode
        self._config.mock_scenario = self._mock_scenario.value
        dialog = TapoPreferencesDialog(
            self._config,
            self._cred_store,
            on_save=self._on_preferences_saved,
        )
        dialog.present(self)
        return dialog

    def open_recordings(self, kind: CameraKind | None = None) -> TapoRecordingsDialog:
        """Open the SD-Card Recordings Timeline & MP4 Downloader for a camera."""
        target_kind = kind or self._focused_kind or CameraKind.C210_WIRED
        cam_cfg = (
            self._c460_config
            if target_kind == CameraKind.C460_BATTERY
            else self._c210_config
        )
        cloud_client = None if self._mock_mode else self._get_cloud_client()
        dialog = TapoRecordingsDialog(
            cam_cfg,
            cloud_client=cloud_client,
            mock_mode=self._mock_mode,
            on_toast=self.show_toast,
            on_mfa_required=lambda exc: self._prompt_cloud_mfa(exc),
        )
        dialog.present(self)
        return dialog

    def _on_preferences_saved(self, updated: AppConfig) -> None:
        prev_mock = self._mock_mode
        prev_scenario = self._mock_scenario
        prev_c210 = self._c210_config
        prev_c460 = self._c460_config
        prev_timeout = int(self._config.default_c460_seconds)
        prev_conn_mode = self._connection_mode
        prev_cloud_email = self._config.cloud_email
        prev_home_wifi = self._config.home_wifi_ssid
        prev_auto_privacy = bool(self._config.auto_privacy_c210_at_home)

        self._config = updated
        if self._persist_config:
            try:
                save_config(updated)
            except Exception as exc:
                logger.warning("Failed to save config: %s", exc)

        self._apply_color_scheme()

        # Update mock scenario live if mock C460 adapter is active
        try:
            new_scen = MockC460Scenario.from_cli(updated.mock_scenario)
        except ValueError:
            new_scen = MockC460Scenario.NORMAL

        self._mock_scenario = new_scen
        if isinstance(self._c460_stream_adapter, MockC460StreamAdapter):
            self._c460_stream_adapter.set_scenario(new_scen)

        defaults = default_cameras()
        new_c210 = updated.get_by_kind(CameraKind.C210_WIRED) or defaults[0]
        new_c460 = updated.get_by_kind(CameraKind.C460_BATTERY) or defaults[1]
        needs_rebuild = (
            updated.mock_mode != prev_mock
            or new_c210 != prev_c210
            or new_c460 != prev_c460
            or int(updated.default_c460_seconds) != prev_timeout
            or (updated.connection_mode or "auto") != prev_conn_mode
            or (updated.cloud_email or "") != (prev_cloud_email or "")
            or (updated.home_wifi_ssid or "") != (prev_home_wifi or "")
        )

        if needs_rebuild:
            self._mock_mode = updated.mock_mode
            self._connection_mode = (
                updated.connection_mode
                if updated.connection_mode in ("auto", "lan", "cloud")
                else "auto"
            )
            if self._mock_mode:
                self._active_transport = "mock"
                self._rebuild_adapters_after_config_change(start_c210=True)
            elif self._connection_mode == "cloud":
                self._active_transport = "cloud"
                self._privacy_manual_override_transport = None
                self._rebuild_adapters_after_config_change(start_c210=False)
                if not self._apply_auto_privacy_for_transport("cloud"):
                    self._open_c210_stream(self._c210_quality)
            elif self._connection_mode == "lan":
                self._active_transport = "lan"
                self._privacy_manual_override_transport = None
                self._rebuild_adapters_after_config_change(start_c210=False)
                if not self._apply_auto_privacy_for_transport("lan"):
                    self._open_c210_stream(self._c210_quality)
            else:
                self._active_transport = "lan"
                self._privacy_manual_override_transport = None
                self._rebuild_adapters_after_config_change(start_c210=False)
                self._start_auto_transport_probe()
        elif bool(updated.auto_privacy_c210_at_home) != prev_auto_privacy:
            self._privacy_manual_override_transport = None
            if updated.auto_privacy_c210_at_home:
                self._apply_auto_privacy_for_transport(self._active_transport, force=True)
            else:
                self._privacy_auto_active = False
                self._c210_card.set_privacy_state(self._privacy_enabled, auto_at_home=False)
        elif new_scen != prev_scenario:
            self._update_mode_badge()
            self.show_toast(f"Mock C460 scenario set to: {new_scen.value}")
            return

        self._update_mode_badge()
        self.show_toast("Preferences saved")

    def _rebuild_adapters_after_config_change(self, *, start_c210: bool = True) -> None:
        self._c460_guard.emergency_stop_sync(reason="config_reload")
        self._c210_player.stop()
        self._c460_player.stop()
        c210_close = getattr(self._c210_stream_adapter, "close_sync", None)
        if callable(c210_close):
            try:
                c210_close()
            except Exception:
                pass
        ctrl_shutdown = getattr(self._c210_control_adapter, "shutdown", None)
        if callable(ctrl_shutdown):
            try:
                ctrl_shutdown()
            except Exception:
                pass
        defaults = default_cameras()
        self._c210_config = self._config.get_by_kind(CameraKind.C210_WIRED) or defaults[0]
        self._c460_config = self._config.get_by_kind(CameraKind.C460_BATTERY) or defaults[1]
        self._c460_quality = (
            StreamQuality.MAIN if self._c460_config.c460_subtype == 0 else StreamQuality.SUB
        )
        self._c210_card.config = self._c210_config
        self._c460_card.config = self._c460_config
        self._c460_card.apply_session_snapshot(
            SessionSnapshot(CameraState.SLEEPING, 0.0, 0.0, None)
        )
        self._c210_presets_loaded = False
        self._build_adapters()
        if start_c210:
            self._open_c210_stream(StreamQuality.SUB)

    def _prompt_cloud_mfa(
        self,
        exc: TapoCloudMfaRequiredError,
        *,
        retry_callback: Callable[[], None] | None = None,
    ) -> None:
        """Present a Libadwaita MFA dialog when Tapo Cloud challenges a new login."""
        if self._mfa_dialog_open or self._shutting_down:
            return
        self._mfa_dialog_open = True
        mfa_type = 2 if 2 in exc.supported_types else exc.supported_types[0]
        client = self._get_cloud_client()

        # Request the MFA code asynchronously right away
        self._async.submit(
            asyncio.to_thread(
                client.request_mfa,
                base_url=exc.base_url,
                mfa_type=mfa_type,
                email=exc.email,
            )
        )

        dialog = Adw.AlertDialog(
            heading="Tapo Cloud Verification Required",
            body=(
                "Enter the 6-digit verification code sent to your email "
                if mfa_type == 2
                else "Enter the verification code from your Tapo mobile app notification"
            ),
        )
        code_entry = Gtk.Entry()
        code_entry.set_placeholder_text("6-digit MFA code")
        dialog.set_extra_child(code_entry)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("verify", "Verify")
        dialog.set_response_appearance("verify", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("verify")

        def _on_response(_dlg: Adw.AlertDialog, response: str) -> None:
            self._mfa_dialog_open = False
            if response != "verify":
                return
            code = code_entry.get_text().strip()
            if not code:
                return

            def _on_verified(_tok: str) -> None:
                self.show_toast("Tapo Cloud verified ✓")
                if retry_callback is not None:
                    retry_callback()

            def _on_verify_err(err: Exception) -> None:
                self.show_toast(f"MFA verification failed: {redact_secrets(str(err))}")

            self._async.submit(
                asyncio.to_thread(
                    client.verify_mfa,
                    base_url=exc.base_url,
                    process_id=exc.process_id,
                    code=code,
                    mfa_type=mfa_type,
                    email=exc.email,
                ),
                on_done=_on_verified,
                on_error=_on_verify_err,
            )

        dialog.connect("response", _on_response)
        dialog.present(self)

    def show_toast(self, message: str, *, timeout: int = 3) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(timeout)
        self._toast_overlay.add_toast(toast)

    def _show_first_run_toast(self) -> bool:
        toast = Adw.Toast.new("No camera IPs configured — running in Mock Mode")
        toast.set_timeout(6)
        toast.set_button_label("Configure…")
        toast.connect("button-clicked", lambda _t: self.open_preferences())
        self._toast_overlay.add_toast(toast)
        return GLib.SOURCE_REMOVE

    # ------------------------------------------------------------------
    # Keyboard Shortcuts
    # ------------------------------------------------------------------

    def _on_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        return self.handle_key_press(keyval, state)

    def handle_key_press(self, keyval: int, state: Gdk.ModifierType) -> bool:
        """Process application keyboard shortcuts cleanly."""
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)

        if ctrl and keyval in (Gdk.KEY_g, Gdk.KEY_G):
            self.toggle_compact_mode()
            return True
        if ctrl and keyval == Gdk.KEY_comma:
            self.open_preferences()
            return True
        if ctrl and keyval in (Gdk.KEY_s, Gdk.KEY_S):
            self.take_snapshot()
            return True

        if keyval == Gdk.KEY_Escape:
            if self.active_view == "focus":
                self.exit_focus()
                return True
            if self._is_fullscreen:
                self.toggle_fullscreen()
                return True
            return False

        if keyval == Gdk.KEY_1 and not ctrl:
            self.enter_focus(CameraKind.C210_WIRED)
            return True
        if keyval == Gdk.KEY_2 and not ctrl:
            self.enter_focus(CameraKind.C460_BATTERY)
            return True
        if keyval in (Gdk.KEY_f, Gdk.KEY_F) and not ctrl:
            self.toggle_fullscreen()
            return True
        if keyval in (Gdk.KEY_m, Gdk.KEY_M) and not ctrl:
            self.toggle_mute()
            return True
        if keyval in (Gdk.KEY_h, Gdk.KEY_H) and not ctrl:
            self.open_recordings(self._focused_kind or CameraKind.C210_WIRED)
            return True
        if keyval in (Gdk.KEY_p, Gdk.KEY_P) and not ctrl:
            self.set_privacy_mode(not self._privacy_enabled, manual=True)
            return True

        # C210 Focus View PTZ controls (Arrows + WASD; Shift+S tilts down so plain S always takes Snapshot)
        if self.active_view == "focus" and self._focused_kind == CameraKind.C210_WIRED:
            if keyval in (Gdk.KEY_Up, Gdk.KEY_w, Gdk.KEY_W):
                self._on_ptz_move(0.0, 0.6)
                return True
            if keyval == Gdk.KEY_Down or (shift and keyval in (Gdk.KEY_s, Gdk.KEY_S)):
                self._on_ptz_move(0.0, -0.6)
                return True
            if keyval in (Gdk.KEY_Left, Gdk.KEY_a, Gdk.KEY_A):
                self._on_ptz_move(-0.6, 0.0)
                return True
            if keyval in (Gdk.KEY_Right, Gdk.KEY_d, Gdk.KEY_D):
                self._on_ptz_move(0.6, 0.0)
                return True

        if keyval in (Gdk.KEY_s, Gdk.KEY_S) and not ctrl:
            self.take_snapshot()
            return True

        return False

    # ------------------------------------------------------------------
    # Suspend & Clean Shutdown Teardown
    # ------------------------------------------------------------------

    def _on_prepare_for_sleep(self, going_to_sleep: bool) -> None:
        """Handle systemd-logind PrepareForSleep (C460 NEVER wakes on resume!)."""
        if going_to_sleep:
            logger.info("PrepareForSleep(True) received — tearing down C460 and media pipelines")
            self._c460_guard.on_prepare_for_sleep(True)
            GLib.idle_add(self._stop_all_pipelines_for_suspend)
            return

        # On resume: keep C460 strictly SLEEPING; in Auto mode, re-detect Inside/Outside
        # after a short delay so Wi-Fi has time to associate at the new location.
        if not self._shutting_down and not self._mock_mode and self._connection_mode == "auto":
            def _resume_probe() -> bool:
                if not self._shutting_down:
                    self._start_auto_transport_probe(
                        start_c210_if_unchanged=not self._privacy_enabled
                    )
                return GLib.SOURCE_REMOVE

            GLib.timeout_add(2000, _resume_probe)

    def _stop_all_pipelines_for_suspend(self) -> bool:
        self._cache_c460_last_frame_in_memory()
        self._c460_player.stop()
        self._c210_player.stop()
        self._stop_c460_ui_tick()
        return GLib.SOURCE_REMOVE

    def _on_close_request(self, _window: Gtk.Window) -> bool:
        self.shutdown()
        return False

    def shutdown(self) -> None:
        """Idempotently end C460 live session, stop pipelines, and release resources."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self._stop_c460_ui_tick()
        self._focus_view.stop_hud_timer()
        self._suspend_monitor.stop()
        self._network_monitor.stop()

        # Immediately tear down C460 session so battery camera is never left active
        try:
            self._c460_guard.emergency_stop_sync(reason="app_exit")
        except Exception:
            logger.debug("C460 emergency stop failed during shutdown", exc_info=True)

        self._c210_player.dispose()
        self._c460_player.dispose()

        c210_close = getattr(self._c210_stream_adapter, "close_sync", None)
        if callable(c210_close):
            try:
                c210_close()
            except Exception:
                pass

        ctrl_shutdown = getattr(self._c210_control_adapter, "shutdown", None)
        if callable(ctrl_shutdown):
            try:
                ctrl_shutdown()
            except Exception:
                pass

        self._async.shutdown(timeout_s=2.0)

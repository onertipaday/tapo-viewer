"""UI smoke tests for Tapo Viewer GTK4 + Libadwaita components."""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


def _has_live_wayland_or_x11_display() -> bool:
    """Return True if an actual Wayland, X11, or Broadway display appears reachable."""
    if os.environ.get("GDK_BACKEND") == "broadway" and os.environ.get("BROADWAY_DISPLAY"):
        return True
    if os.environ.get("DISPLAY"):
        return True
    wl = os.environ.get("WAYLAND_DISPLAY", "")
    rt = os.environ.get("XDG_RUNTIME_DIR", "")
    if wl and rt and Path(rt, wl).exists():
        return True
    return False


_BROADWAY_PROC: subprocess.Popen[bytes] | None = None
_BROADWAY_TMP: tempfile.TemporaryDirectory[str] | None = None


def _bootstrap_headless_broadway_if_needed() -> None:
    """Start an ephemeral gtk4-broadwayd before importing Gtk when running headless."""
    global _BROADWAY_PROC, _BROADWAY_TMP
    if _has_live_wayland_or_x11_display() or not shutil.which("gtk4-broadwayd"):
        return
    tmp = tempfile.TemporaryDirectory(prefix="tapo_broadway_")
    os.chmod(tmp.name, 0o700)
    display_num = f":{(os.getpid() % 40) + 10}"
    os.environ["XDG_RUNTIME_DIR"] = tmp.name
    os.environ["GDK_BACKEND"] = "broadway"
    os.environ["BROADWAY_DISPLAY"] = display_num
    proc = subprocess.Popen(
        ["gtk4-broadwayd", display_num],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=os.environ.copy(),
    )
    _BROADWAY_PROC = proc
    _BROADWAY_TMP = tmp
    time.sleep(0.35)

    def _cleanup() -> None:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
        tmp.cleanup()

    atexit.register(_cleanup)


_bootstrap_headless_broadway_if_needed()

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from tapo_viewer.contracts import (
    CameraConfig,
    CameraKind,
    CameraState,
    PlaybackMetrics,
    SessionSnapshot,
    SessionTelemetry,
    StreamQuality,
)
from tapo_viewer.media.mock_sources import MockC460StreamAdapter
from tapo_viewer.platform.config import AppConfig
from tapo_viewer.platform.keyring import (
    ACCOUNT_C210_CAMERA,
    ACCOUNT_C460_CLOUD,
    MemoryCredentialStore,
)
from tapo_viewer.ui.app import TapoViewerApplication, build_arg_parser
from tapo_viewer.ui.camera_card import (
    C210CameraCard,
    C460CameraCard,
    C460SafetyBar,
    format_countdown,
    format_telemetry_badge,
)
from tapo_viewer.ui.focus_view import FocusView
from tapo_viewer.ui.preferences import TapoPreferencesDialog
from tapo_viewer.ui.window import TapoViewerWindow, _STYLE_CSS_PATH


def _pump_glib(timeout_s: float = 0.25, condition=None) -> bool:
    """Iterate the default GLib main context until `condition()` is True or timeout expires."""
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        if condition is not None and condition():
            return True
        time.sleep(0.01)
    while ctx.pending():
        ctx.iteration(False)
    return bool(condition()) if condition is not None else True


def _ensure_gtk_adw_init() -> bool:
    """Initialize GTK4 + Adwaita safely; return True when a GDK display is available."""
    if not Gtk.is_initialized():
        if not Gtk.init_check():
            return False
    if Gdk.Display.get_default() is None:
        return False
    Adw.init()
    return True


class TestUiSmoke(unittest.TestCase):
    """End-to-end UI widget & state-transition smoke tests."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.has_display = _ensure_gtk_adw_init()

    def _require_display(self) -> None:
        if not self.has_display:
            self.skipTest("No GDK display available for GTK4 widget instantiation")

    def test_style_css_parses_without_errors(self) -> None:
        self._require_display()
        provider = Gtk.CssProvider()
        errors: list[str] = []
        provider.connect(
            "parsing-error",
            lambda _prov, sec, err: errors.append(f"{sec.to_string()}: {err}"),
        )
        provider.load_from_path(str(_STYLE_CSS_PATH))
        self.assertEqual(errors, [], f"GTK CSS parsing errors: {errors}")

    def test_safety_bar_exact_label_and_warning_state(self) -> None:
        self._require_display()
        bar = C460SafetyBar()
        self.assertEqual(bar.end_button_label, "End Live View")
        self.assertNotIn("Sleep Now", bar.end_button_label)

        bar.update_countdown(118.0, 598.0)
        self.assertEqual(bar.countdown_text, "LIVE 1:58")
        self.assertFalse(bar.has_css_class("countdown-warning"))
        self.assertTrue(bar.extend_button.get_sensitive())

        # Under 20s triggers crimson warning styling
        bar.update_countdown(15.0, 15.0)
        self.assertEqual(bar.countdown_text, "LIVE 0:15")
        self.assertTrue(bar.has_css_class("countdown-warning"))
        # At max cap, +2m extend button disables cleanly
        self.assertFalse(bar.extend_button.get_sensitive())

    def test_formatters(self) -> None:
        self.assertEqual(format_countdown(125.0), "2:05")
        self.assertEqual(format_countdown(0.0), "0:00")
        self.assertEqual(format_countdown(-4.0), "0:00")
        self.assertEqual(format_telemetry_badge(None), "Sleeping · Tap to view")
        telem = SessionTelemetry(battery_percent=94, solar_charging=True, captured_at=1700000000.0)
        badge = format_telemetry_badge(telem)
        self.assertIn("Battery 94%", badge)
        self.assertIn("Solar", badge)

    def test_cards_and_focus_view_widgets(self) -> None:
        self._require_display()
        c210_cfg = CameraConfig("c210", "Tapo C210", CameraKind.C210_WIRED, "192.168.1.10")
        c460_cfg = CameraConfig("c460", "Tapo C460", CameraKind.C460_BATTERY, "192.168.1.20")

        c210 = C210CameraCard(c210_cfg)
        c210.set_camera_state(CameraState.LIVE)
        self.assertEqual(c210.active_page_name, "live")
        c210.set_camera_state(CameraState.PRIVACY)
        self.assertEqual(c210.active_page_name, "privacy")
        self.assertEqual(c210.disable_privacy_button.get_label(), "Disable Privacy Mode")

        c460 = C460CameraCard(c460_cfg)
        self.assertEqual(c460.camera_state, CameraState.SLEEPING)
        self.assertEqual(c460.active_page_name, "sleeping")
        self.assertFalse(c460.safety_bar.get_visible())
        self.assertEqual(c460.wake_button.get_label(), "Wake Live View")

        # Waking state
        c460.apply_session_snapshot(
            SessionSnapshot(CameraState.WAKING, 120.0, 600.0, None)
        )
        self.assertEqual(c460.active_page_name, "waking")
        self.assertEqual(c460.cancel_button.get_label(), "Cancel")

        # Live state -> always-visible safety bar
        c460.apply_session_snapshot(
            SessionSnapshot(
                CameraState.LIVE,
                118.0,
                598.0,
                SessionTelemetry(battery_percent=94, solar_charging=True, captured_at=time.time()),
            )
        )
        self.assertEqual(c460.active_page_name, "live")
        self.assertTrue(c460.safety_bar.get_visible())

        # FocusView HUD auto-fade NEVER hides C460 safety bar
        fv = FocusView()
        fv.set_camera(c460_cfg, None, quality=StreamQuality.SUB)
        fv.apply_c460_snapshot(
            SessionSnapshot(CameraState.LIVE, 90.0, 500.0, None)
        )
        fv.hide_hud()
        self.assertFalse(fv.hud_visible)
        self.assertTrue(fv.safety_bar.get_visible())
        self.assertFalse(fv.safety_bar.has_css_class("hud-hidden"))
        fv.update_metrics(
            PlaybackMetrics(
                decoder_element="vah264dec",
                memory_caps="memory:DMABuf",
                codec="H.264",
                resolution="1920x1080",
                fps=15.0,
                time_to_first_frame_ms=42.0,
            ),
            "mock://tapo-c460/subtype1",
        )
        self.assertEqual(fv.diagnostics_values["decoder"], "vah264dec")
        self.assertEqual(fv.diagnostics_values["memory"], "memory:DMABuf")
        fv.stop_hud_timer()

    def test_window_mock_lifecycle_c460_privacy_and_shortcuts(self) -> None:
        self._require_display()
        cred_store = MemoryCredentialStore()
        win = TapoViewerWindow(
            config=AppConfig(),
            credential_store=cred_store,
            mock_mode=True,
            mock_wake_delay_s=0.05,
            persist_config=False,
        )
        try:
            # Wait for C210 mock stream & card UI to reach LIVE
            c210_live = _pump_glib(
                4.0,
                lambda: (
                    win.c210_player.state == CameraState.LIVE
                    and win.c210_card.camera_state == CameraState.LIVE
                ),
            )
            self.assertTrue(c210_live, "C210 should reach LIVE automatically in mock mode")
            self.assertEqual(win.c210_card.camera_state, CameraState.LIVE)
            self.assertTrue(win.c210_player.muted)
            self.assertTrue(win.c460_player.muted)

            # C460 MUST remain strictly SLEEPING on launch (wake_count == 0)
            self.assertIsInstance(win.c460_stream_adapter, MockC460StreamAdapter)
            mock_c460: MockC460StreamAdapter = win.c460_stream_adapter  # type: ignore[assignment]
            self.assertEqual(mock_c460.wake_count, 0)
            self.assertEqual(mock_c460.active_session_count, 0)
            self.assertEqual(win.c460_card.camera_state, CameraState.SLEEPING)

            # Pressing '2' while C460 is sleeping MUST NOT auto-wake C460
            win.handle_key_press(Gdk.KEY_2, Gdk.ModifierType.NO_MODIFIER_MASK)
            _pump_glib(0.1)
            self.assertEqual(mock_c460.wake_count, 0)
            self.assertEqual(win.active_view, "dashboard")

            # Explicitly wake C460 -> WAKING -> LIVE
            win.wake_c460()
            c460_live = _pump_glib(
                4.0,
                lambda: (
                    win.c460_card.camera_state == CameraState.LIVE
                    and win.c460_player.state == CameraState.LIVE
                ),
            )
            self.assertTrue(c460_live, "C460 should transition to LIVE after explicit wake")
            self.assertEqual(mock_c460.wake_count, 1)
            self.assertEqual(mock_c460.active_session_count, 1)
            self.assertTrue(win.c460_card.safety_bar.get_visible())
            self.assertIn("Battery 94%", win.c460_card.telemetry_text)

            # Extend +2m increases remaining seconds
            before_rem = win.c460_guard.get_snapshot().remaining_seconds
            win.extend_c460()
            _pump_glib(0.25)
            after_rem = win.c460_guard.get_snapshot().remaining_seconds
            self.assertGreater(after_rem, before_rem + 60.0)

            # End Live View -> returns to SLEEPING, active_session_count == 0, caches frame in memory
            win.end_c460_live_view()
            c460_ended = _pump_glib(
                2.0,
                lambda: (
                    win.c460_card.camera_state == CameraState.SLEEPING
                    and mock_c460.active_session_count == 0
                ),
            )
            self.assertTrue(c460_ended, "C460 should end live view cleanly")
            self.assertTrue(
                win.c460_card.has_cached_frame,
                "C460 should hold a memory-only last frame preview after ending live view",
            )
            self.assertTrue(win.c460_card.last_seen_text.startswith("Last seen "))

            # Activating privacy mode IMMEDIATELY clears C460 memory-only cached frame
            win.set_privacy_mode(True)
            priv_on = _pump_glib(1.0, lambda: win.privacy_enabled)
            self.assertTrue(priv_on)
            self.assertFalse(
                win.c460_card.has_cached_frame,
                "Privacy mode must clear C460 memory-only cached frame immediately",
            )
            self.assertEqual(win.c210_card.camera_state, CameraState.PRIVACY)

            # Disable privacy mode restores C210 LIVE
            win.set_privacy_mode(False)
            priv_off = _pump_glib(
                3.0,
                lambda: (not win.privacy_enabled and win.c210_player.state == CameraState.LIVE),
            )
            self.assertTrue(priv_off)

            # Keyboard shortcut '1' enters C210 Focus View & upgrades to MAIN (3MP HD)
            win.handle_key_press(Gdk.KEY_1, Gdk.ModifierType.NO_MODIFIER_MASK)
            _pump_glib(0.3)
            self.assertEqual(win.active_view, "focus")
            self.assertEqual(win.focused_camera_kind, CameraKind.C210_WIRED)
            self.assertEqual(win.c210_player.current_endpoint.quality, StreamQuality.MAIN)

            # Arrow keys drive PTZ in Focus View
            win.handle_key_press(Gdk.KEY_Right, Gdk.ModifierType.NO_MODIFIER_MASK)
            _pump_glib(0.15)
            self.assertGreater(len(win.c210_control_adapter.move_history), 0)

            # 'M' toggles mute
            self.assertTrue(win.c210_player.muted)
            win.handle_key_press(Gdk.KEY_m, Gdk.ModifierType.NO_MODIFIER_MASK)
            self.assertFalse(win.c210_player.muted)
            win.handle_key_press(Gdk.KEY_m, Gdk.ModifierType.NO_MODIFIER_MASK)
            self.assertTrue(win.c210_player.muted)

            # 'S' saves PNG snapshot outside Dropbox
            with tempfile.TemporaryDirectory(prefix="tapo_snap_test_") as tmp_dir:
                old_env = os.environ.get("TAPO_VIEWER_SNAPSHOTS_DIR")
                os.environ["TAPO_VIEWER_SNAPSHOTS_DIR"] = tmp_dir
                try:
                    snap_path = win.take_snapshot(CameraKind.C210_WIRED)
                    self.assertIsNotNone(snap_path)
                    assert snap_path is not None
                    self.assertTrue(snap_path.exists())
                    self.assertTrue(snap_path.read_bytes().startswith(b"\x89PNG"))
                finally:
                    if old_env is None:
                        os.environ.pop("TAPO_VIEWER_SNAPSHOTS_DIR", None)
                    else:
                        os.environ["TAPO_VIEWER_SNAPSHOTS_DIR"] = old_env

            # 'Esc' exits Focus View and drops C210 back to SUB (stream2)
            win.handle_key_press(Gdk.KEY_Escape, Gdk.ModifierType.NO_MODIFIER_MASK)
            _pump_glib(0.3)
            self.assertEqual(win.active_view, "dashboard")
            self.assertEqual(win.c210_player.current_endpoint.quality, StreamQuality.SUB)

            # 'Ctrl+G' toggles Compact Glance window
            self.assertFalse(win.compact_mode)
            win.handle_key_press(Gdk.KEY_g, Gdk.ModifierType.CONTROL_MASK)
            self.assertTrue(win.compact_mode)
            self.assertEqual(win.get_default_size(), (680, 420))
            win.handle_key_press(Gdk.KEY_g, Gdk.ModifierType.CONTROL_MASK)
            self.assertFalse(win.compact_mode)

            # PrepareForSleep(True) tears down active C460 live session cleanly
            win.wake_c460()
            self.assertTrue(
                _pump_glib(3.0, lambda: win.c460_card.camera_state == CameraState.LIVE)
            )
            win.suspend_monitor.simulate_prepare_for_sleep(True)
            self.assertTrue(
                _pump_glib(
                    2.0,
                    lambda: (
                        mock_c460.active_session_count == 0
                        and win.c460_card.camera_state == CameraState.SLEEPING
                    ),
                )
            )
            # Resume (PrepareForSleep(False)) NEVER auto-wakes C460
            wakes_before = mock_c460.wake_count
            win.suspend_monitor.simulate_prepare_for_sleep(False)
            _pump_glib(0.15)
            self.assertEqual(mock_c460.wake_count, wakes_before)
        finally:
            win.shutdown()

    def test_preferences_dialog_separates_keyring_credentials(self) -> None:
        self._require_display()
        cred_store = MemoryCredentialStore()
        saved_cfgs: list[AppConfig] = []
        dlg = TapoPreferencesDialog(
            AppConfig(),
            cred_store,
            on_save=saved_cfgs.append,
        )
        dlg._c210_host_row.set_text("192.168.1.40")
        dlg._c210_user_row.set_text("indoor_cam")
        dlg._c210_pass_row.set_text("SecretC210!#")
        dlg._c460_host_row.set_text("192.168.1.41")
        dlg._c460_user_row.set_text("cloud@example.com")
        dlg._c460_pass_row.set_text("SecretC460!@")

        updated = dlg.apply_changes(close_after=False)
        self.assertEqual(len(saved_cfgs), 1)
        self.assertEqual(
            cred_store.get_password("c210_indoor", account_type=ACCOUNT_C210_CAMERA),
            "SecretC210!#",
        )
        self.assertEqual(
            cred_store.get_password("c460_outdoor", account_type=ACCOUNT_C460_CLOUD),
            "SecretC460!@",
        )
        # Ensure passwords are NOT leaked into AppConfig
        self.assertNotIn("SecretC210!#", repr(updated))
        self.assertNotIn("SecretC460!@", repr(updated))

    def test_preferences_save_rebuilds_timeout_and_failed_teardown_toast(self) -> None:
        self._require_display()
        toasts: list[str] = []
        win = TapoViewerWindow(
            config=AppConfig(mock_mode=True, default_c460_seconds=120),
            credential_store=MemoryCredentialStore(),
            mock_mode=True,
            mock_scenario="failed_teardown",
            mock_wake_delay_s=0.05,
            persist_config=False,
        )
        orig_toast = win.show_toast
        win.show_toast = lambda msg, **kw: (toasts.append(msg), orig_toast(msg, **kw))  # type: ignore[method-assign]
        try:
            # 1. Changing default_c460_seconds without toggling mock_mode rebuilds C460SessionGuard
            updated_cfg = AppConfig(
                mock_mode=True,
                mock_scenario="failed_teardown",
                default_c460_seconds=180,
            )
            win._on_preferences_saved(updated_cfg)
            self.assertEqual(win.c460_guard.default_seconds, 180.0)

            # 2. Failed teardown must NOT emit the contradictory "Tapo C460 live view ended" success toast
            toasts.clear()
            win.wake_c460()
            self.assertTrue(
                _pump_glib(3.0, lambda: win.c460_card.camera_state == CameraState.LIVE)
            )
            win.end_c460_live_view()
            self.assertTrue(
                _pump_glib(2.0, lambda: win.c460_card.camera_state == CameraState.ERROR)
            )
            self.assertNotIn("Tapo C460 live view ended", toasts)
        finally:
            win.shutdown()

    def test_c210_dashboard_privacy_button_shortcut_and_auto_privacy_at_home(self) -> None:
        self._require_display()
        cfg = AppConfig(mock_mode=True, auto_privacy_c210_at_home=False)
        win = TapoViewerWindow(
            config=cfg,
            credential_store=MemoryCredentialStore(),
            mock_mode=True,
            mock_wake_delay_s=0.05,
            persist_config=False,
        )
        try:
            self.assertTrue(
                _pump_glib(3.0, lambda: win.c210_card.camera_state == CameraState.LIVE)
            )
            self.assertFalse(win.c210_card.privacy_button.get_active())

            # 1. Clicking 1-click Privacy toggle on the C210 dashboard card activates privacy
            win.c210_card.privacy_button.set_active(True)
            self.assertTrue(_pump_glib(1.5, lambda: win.privacy_enabled))
            self.assertEqual(win.c210_card.camera_state, CameraState.PRIVACY)
            self.assertTrue(win.c210_card.privacy_button.get_active())

            # 2. Pressing 'P' toggles privacy back OFF and restores LIVE video
            win.handle_key_press(Gdk.KEY_p, Gdk.ModifierType.NO_MODIFIER_MASK)
            self.assertTrue(
                _pump_glib(
                    3.0,
                    lambda: (not win.privacy_enabled and win.c210_player.state == CameraState.LIVE),
                )
            )
            self.assertFalse(win.c210_card.privacy_button.get_active())

            # 3. Preferences dialog exposes & collects auto_privacy_c210_at_home
            dlg = TapoPreferencesDialog(cfg, MemoryCredentialStore())
            self.assertFalse(dlg._c210_auto_privacy_row.get_active())
            dlg._c210_auto_privacy_row.set_active(True)
            collected = dlg.collect_config()
            self.assertTrue(collected.auto_privacy_c210_at_home)

            # 4. Auto-privacy at home: activates on 'lan', respects manual override on 'lan',
            #    re-arms on 'cloud', and activates again when returning to 'lan'
            win._config.auto_privacy_c210_at_home = True
            win._active_transport = "lan"
            win._privacy_manual_override_transport = None
            self.assertTrue(win._apply_auto_privacy_for_transport("lan"))
            self.assertTrue(_pump_glib(1.5, lambda: win.privacy_enabled))
            self.assertIn("Auto-privacy active (Home LAN)", win.c210_card.privacy_subtitle)

            # Manual override while still on Home LAN must not be fought by repeat probes
            win.set_privacy_mode(False, manual=True)
            self.assertTrue(
                _pump_glib(
                    3.0,
                    lambda: (not win.privacy_enabled and win.c210_player.state == CameraState.LIVE),
                )
            )
            self.assertFalse(win._apply_auto_privacy_for_transport("lan"))
            self.assertFalse(win.privacy_enabled)

            # Re-enable auto-privacy at home (simulating fresh home arrival), then leave to 'cloud'
            win._privacy_manual_override_transport = None
            self.assertTrue(win._apply_auto_privacy_for_transport("lan"))
            self.assertTrue(_pump_glib(1.5, lambda: win.privacy_enabled))

            win._active_transport = "cloud"
            win._privacy_manual_override_transport = None
            self.assertTrue(win._apply_auto_privacy_for_transport("cloud"))
            self.assertTrue(
                _pump_glib(
                    3.0,
                    lambda: (not win.privacy_enabled and win.c210_player.state == CameraState.LIVE),
                )
            )
        finally:
            win.shutdown()

    def test_cli_arg_parser_and_app_creation(self) -> None:
        parser = build_arg_parser()
        args = parser.parse_args(["--mock", "--compact", "--scenario", "zero_byte"])
        self.assertTrue(args.mock)
        self.assertTrue(args.compact)
        self.assertEqual(args.scenario, "zero_byte")

        app = TapoViewerApplication(mock_mode=True, non_unique=True)
        self.assertEqual(app.get_application_id(), "io.github.onertipaday.TapoViewer")


if __name__ == "__main__":
    unittest.main()

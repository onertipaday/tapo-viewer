"""Adw.PreferencesDialog for Tapo C210, Tapo C460 KIT, and General settings."""

from __future__ import annotations

import shutil
import socket
import threading
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk

from tapo_viewer.adapters.c210_rtsp import build_rtsp_uri
from tapo_viewer.adapters.c460_go2rtc import build_go2rtc_tapo_source
from tapo_viewer.adapters.discovery import discover_onvif_cameras
from tapo_viewer.adapters.tapo_cloud import TapoCloudClient, TapoCloudMfaRequiredError
from tapo_viewer.contracts import CameraConfig, CameraKind
from tapo_viewer.platform.config import AppConfig, default_cameras
from tapo_viewer.platform.network import get_current_wifi_ssid
from tapo_viewer.platform.keyring import (
    ACCOUNT_C210_CAMERA,
    ACCOUNT_C460_CLOUD,
    CredentialStoreBase,
    KeyringError,
    redact_secrets,
)

C460_TIMEOUT_CHOICES: list[tuple[int, str]] = [
    (60, "60 seconds (1 min)"),
    (120, "120 seconds (2 min · Recommended)"),
    (180, "180 seconds (3 min)"),
    (300, "300 seconds (5 min)"),
]

C460_ADAPTER_CHOICES: list[tuple[str, str]] = [
    ("go2rtc", "go2rtc (On-Demand Local RTSP)"),
    ("pytapo", "pytapo (Local Probe / Experimental)"),
    ("mock", "Mock Simulator"),
]

C460_SUBTYPE_CHOICES: list[tuple[int, str]] = [
    (1, "720p Sub-stream (subtype=1 · Recommended)"),
    (0, "4K Main stream (subtype=0)"),
]

CONNECTION_MODE_CHOICES: list[tuple[str, str]] = [
    ("auto", "Auto (Home LAN at home, Cloud Relay away)"),
    ("lan", "Home LAN Only (Direct RTSP + go2rtc)"),
    ("cloud", "Tapo Cloud Relay (Remote / Anywhere)"),
]

MOCK_SCENARIO_CHOICES: list[tuple[str, str]] = [
    ("normal", "Normal (Wake + Solar 94% Live)"),
    ("delayed_wake", "Delayed Wake (Slow Battery Wake)"),
    ("auth_failure", "Auth Failure (Invalid Credentials)"),
    ("zero_byte", "Zero-Byte Encrypted (X-If-Encrypt: 1)"),
    ("stall", "Mid-Stream Stall"),
    ("cancel_during_wake", "Cancel During Wake"),
    ("failed_teardown", "Failed Teardown"),
]


def _make_string_list(labels: list[str]) -> Gtk.StringList:
    model = Gtk.StringList()
    for label in labels:
        model.append(label)
    return model


class TapoPreferencesDialog(Adw.PreferencesDialog):
    """Settings & First-Run configuration dialog for Tapo Viewer."""

    def __init__(
        self,
        config: AppConfig,
        credential_store: CredentialStoreBase,
        *,
        on_save: Callable[[AppConfig], None] | None = None,
    ) -> None:
        super().__init__()
        self.set_title("Preferences")
        self.set_content_width(640)
        self.set_content_height(620)

        self._config = config
        self._cred_store = credential_store
        self._on_save = on_save

        defaults = default_cameras()
        self._c210 = config.get_by_kind(CameraKind.C210_WIRED) or defaults[0]
        self._c460 = config.get_by_kind(CameraKind.C460_BATTERY) or defaults[1]

        self._build_c210_page()
        self._build_c460_page()
        self._build_general_page()

        self.connect("closed", self._on_dialog_closed)

    # ------------------------------------------------------------------
    # Page 1: Tapo C210 (Indoor Wired)
    # ------------------------------------------------------------------

    def _build_c210_page(self) -> None:
        page = Adw.PreferencesPage(
            title="Tapo C210",
            icon_name="camera-web-symbolic",
        )

        conn_group = Adw.PreferencesGroup(
            title="Tapo C210 · Indoor Wired",
            description="Direct local RTSP (stream2 preview / stream1 3MP HD) with ONVIF/pytapo PTZ.",
        )

        self._c210_name_row = Adw.EntryRow(title="Display Name")
        self._c210_name_row.set_text(self._c210.name)
        conn_group.add(self._c210_name_row)

        self._c210_host_row = Adw.EntryRow(title="Camera IP / Hostname")
        self._c210_host_row.set_text(self._c210.host)
        conn_group.add(self._c210_host_row)

        # Optional LAN discovery action row
        discover_row = Adw.ActionRow(
            title="LAN Discovery (ONVIF)",
            subtitle="Optional 2-second UDP WS-Discovery scan for local Tapo cameras",
        )
        self._discover_btn = Gtk.Button(label="Discover C210 on LAN (ONVIF)")
        self._discover_btn.set_valign(Gtk.Align.CENTER)
        self._discover_btn.connect("clicked", self._on_discover_c210)
        discover_row.add_suffix(self._discover_btn)
        conn_group.add(discover_row)

        self._c210_rtsp_row = Adw.SpinRow.new_with_range(1, 65535, 1)
        self._c210_rtsp_row.set_title("RTSP Port")
        self._c210_rtsp_row.set_value(float(self._c210.rtsp_port))
        conn_group.add(self._c210_rtsp_row)

        self._c210_onvif_row = Adw.SpinRow.new_with_range(1, 65535, 1)
        self._c210_onvif_row.set_title("ONVIF Port")
        self._c210_onvif_row.set_value(float(self._c210.onvif_port))
        conn_group.add(self._c210_onvif_row)

        page.add(conn_group)

        cred_group = Adw.PreferencesGroup(
            title="Camera Account (GNOME Keyring)",
            description=(
                "Credentials are stored exclusively in GNOME Keyring under "
                "'c210_camera_account' and never written to TOML config."
            ),
        )

        self._c210_user_row = Adw.EntryRow(title="Camera Account Username")
        self._c210_user_row.set_text(self._c210.username)
        cred_group.add(self._c210_user_row)

        has_c210_pw = self._safe_has_password(self._c210.camera_id, ACCOUNT_C210_CAMERA)
        pw_title = (
            "Camera Account Password (saved in Keyring — leave blank to keep)"
            if has_c210_pw
            else "Camera Account Password"
        )
        self._c210_pass_row = Adw.PasswordEntryRow(title=pw_title)
        cred_group.add(self._c210_pass_row)

        page.add(cred_group)

        privacy_group = Adw.PreferencesGroup(
            title="Privacy Automation",
            description=(
                "Automatically rotate the Tapo C210 lens into its physical privacy shutter "
                "while your workstation is on Home LAN, and re-arm when away."
            ),
        )
        self._c210_auto_privacy_row = Adw.SwitchRow(
            title="Auto-Privacy at Home",
            subtitle="Close C210 physical lens shutter on Home LAN and re-open when away",
        )
        self._c210_auto_privacy_row.set_active(bool(self._config.auto_privacy_c210_at_home))
        privacy_group.add(self._c210_auto_privacy_row)
        page.add(privacy_group)

        diag_group = Adw.PreferencesGroup(title="Connection Diagnostics")
        test_row = Adw.ActionRow(
            title="Verify C210 Configuration",
            subtitle="Checks host reachability and RTSP endpoint (credentials always redacted)",
        )
        self._c210_test_btn = Gtk.Button(label="Test Connection")
        self._c210_test_btn.add_css_class("suggested-action")
        self._c210_test_btn.set_valign(Gtk.Align.CENTER)
        self._c210_test_btn.connect("clicked", self._on_test_c210)
        test_row.add_suffix(self._c210_test_btn)
        diag_group.add(test_row)

        self._c210_diag_label = Gtk.Label(
            label="Ready to test C210 LAN connectivity.",
            xalign=0.0,
        )
        self._c210_diag_label.add_css_class("diag-output")
        self._c210_diag_label.set_wrap(True)
        self._c210_diag_label.set_selectable(True)
        diag_group.add(self._c210_diag_label)
        page.add(diag_group)

        self.add(page)

    # ------------------------------------------------------------------
    # Page 2: Tapo C460 KIT (Outdoor Battery + Solar)
    # ------------------------------------------------------------------

    def _build_c460_page(self) -> None:
        page = Adw.PreferencesPage(
            title="Tapo C460 KIT",
            icon_name="weather-clear-symbolic",
        )

        conn_group = Adw.PreferencesGroup(
            title="Tapo C460 KIT · Outdoor Battery + Solar",
            description="Strict on-demand Click-to-Wake. Never polls or wakes automatically.",
        )

        self._c460_name_row = Adw.EntryRow(title="Display Name")
        self._c460_name_row.set_text(self._c460.name)
        conn_group.add(self._c460_name_row)

        self._c460_host_row = Adw.EntryRow(title="Camera IP / Hostname")
        self._c460_host_row.set_text(self._c460.host)
        conn_group.add(self._c460_host_row)

        self._c460_adapter_row = Adw.ComboRow(title="Stream Adapter")
        self._c460_adapter_row.set_model(
            _make_string_list([lbl for _, lbl in C460_ADAPTER_CHOICES])
        )
        adapter_idx = next(
            (i for i, (val, _) in enumerate(C460_ADAPTER_CHOICES) if val == self._c460.c460_adapter),
            0,
        )
        self._c460_adapter_row.set_selected(adapter_idx)
        conn_group.add(self._c460_adapter_row)

        self._c460_subtype_row = Adw.ComboRow(title="Default Stream Profile")
        self._c460_subtype_row.set_model(
            _make_string_list([lbl for _, lbl in C460_SUBTYPE_CHOICES])
        )
        sub_idx = next(
            (i for i, (val, _) in enumerate(C460_SUBTYPE_CHOICES) if val == self._c460.c460_subtype),
            0,
        )
        self._c460_subtype_row.set_selected(sub_idx)
        conn_group.add(self._c460_subtype_row)

        page.add(conn_group)

        cred_group = Adw.PreferencesGroup(
            title="Tapo Cloud / Device Account (GNOME Keyring)",
            description=(
                "Stored separately in GNOME Keyring under 'c460_tapo_cloud'. "
                "Never written to config files or passed on process argv."
            ),
        )

        self._c460_user_row = Adw.EntryRow(title="Tapo Account Email / Username")
        self._c460_user_row.set_text(self._c460.username)
        cred_group.add(self._c460_user_row)

        has_c460_pw = self._safe_has_password(self._c460.camera_id, ACCOUNT_C460_CLOUD)
        pw_title = (
            "Tapo Account Password (saved in Keyring — leave blank to keep)"
            if has_c460_pw
            else "Tapo Account Password"
        )
        self._c460_pass_row = Adw.PasswordEntryRow(title=pw_title)
        cred_group.add(self._c460_pass_row)

        page.add(cred_group)

        diag_group = Adw.PreferencesGroup(title="C460 Readiness Check")
        test_row = Adw.ActionRow(
            title="Test C460 Adapter Readiness",
            subtitle="Validates credentials, local adapter, and redacted source without auto-waking",
        )
        self._c460_test_btn = Gtk.Button(label="Test Connection")
        self._c460_test_btn.add_css_class("suggested-action")
        self._c460_test_btn.set_valign(Gtk.Align.CENTER)
        self._c460_test_btn.connect("clicked", self._on_test_c460)
        test_row.add_suffix(self._c460_test_btn)
        diag_group.add(test_row)

        self._c460_diag_label = Gtk.Label(
            label="Ready to validate C460 configuration.",
            xalign=0.0,
        )
        self._c460_diag_label.add_css_class("diag-output")
        self._c460_diag_label.set_wrap(True)
        self._c460_diag_label.set_selectable(True)
        diag_group.add(self._c460_diag_label)
        page.add(diag_group)

        self.add(page)

    # ------------------------------------------------------------------
    # Page 3: General & Mock Simulator
    # ------------------------------------------------------------------

    def _build_general_page(self) -> None:
        page = Adw.PreferencesPage(
            title="General",
            icon_name="preferences-system-symbolic",
        )

        ui_group = Adw.PreferencesGroup(title="Appearance &amp; Playback")

        self._dark_mode_row = Adw.SwitchRow(
            title="Dark Mode",
            subtitle="Use dark Libadwaita theme for high-contrast camera monitoring",
        )
        self._dark_mode_row.set_active(bool(self._config.dark_mode))
        ui_group.add(self._dark_mode_row)

        self._muted_row = Adw.SwitchRow(
            title="Mute Streams by Default",
            subtitle="Keep camera audio muted when opening live views",
        )
        self._muted_row.set_active(bool(self._config.muted_by_default))
        ui_group.add(self._muted_row)

        self._timeout_row = Adw.ComboRow(
            title="C460 Session Timeout",
            subtitle="Auto-ends outdoor live view to protect battery life",
        )
        self._timeout_row.set_model(
            _make_string_list([lbl for _, lbl in C460_TIMEOUT_CHOICES])
        )
        timeout_idx = next(
            (
                i
                for i, (secs, _) in enumerate(C460_TIMEOUT_CHOICES)
                if secs == int(self._config.default_c460_seconds)
            ),
            1,
        )
        self._timeout_row.set_selected(timeout_idx)
        ui_group.add(self._timeout_row)

        page.add(ui_group)

        remote_group = Adw.PreferencesGroup(
            title="Remote Access (Tapo Cloud Relay)",
            description=(
                "View and control both cameras from outside your home without a VPN or port "
                "forwarding. Session tokens are stored exclusively in GNOME Keyring."
            ),
        )

        self._conn_mode_row = Adw.ComboRow(
            title="Connection Mode",
            subtitle="Auto checks Home LAN first and falls back to Tapo Cloud Relay when away",
        )
        self._conn_mode_row.set_model(
            _make_string_list([lbl for _, lbl in CONNECTION_MODE_CHOICES])
        )
        conn_idx = next(
            (
                i
                for i, (val, _) in enumerate(CONNECTION_MODE_CHOICES)
                if val == (self._config.connection_mode or "auto")
            ),
            0,
        )
        self._conn_mode_row.set_selected(conn_idx)
        remote_group.add(self._conn_mode_row)

        default_email = self._config.cloud_email or (
            self._c460.username if "@" in self._c460.username else ""
        )
        self._cloud_email_row = Adw.EntryRow(title="Tapo Cloud Account Email")
        self._cloud_email_row.set_text(default_email)
        remote_group.add(self._cloud_email_row)

        self._home_wifi_row = Adw.EntryRow(title="Home Wi-Fi Name (Optional · Instant Auto-Detect)")
        self._home_wifi_row.set_text(self._config.home_wifi_ssid or "")
        use_wifi_btn = Gtk.Button(label="Use Current")
        use_wifi_btn.set_valign(Gtk.Align.CENTER)
        use_wifi_btn.connect("clicked", self._on_use_current_wifi)
        self._home_wifi_row.add_suffix(use_wifi_btn)
        remote_group.add(self._home_wifi_row)

        cloud_test_row = Adw.ActionRow(
            title="Tapo Cloud Session",
            subtitle="Uses your Tapo Cloud password already saved in GNOME Keyring",
        )
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_valign(Gtk.Align.CENTER)
        self._cloud_test_btn = Gtk.Button(label="Test Cloud Login")
        self._cloud_test_btn.add_css_class("suggested-action")
        self._cloud_test_btn.connect("clicked", self._on_test_cloud_login)
        btn_box.append(self._cloud_test_btn)

        self._cloud_clear_btn = Gtk.Button(label="Clear Session")
        self._cloud_clear_btn.connect("clicked", self._on_clear_cloud_session)
        btn_box.append(self._cloud_clear_btn)
        cloud_test_row.add_suffix(btn_box)
        remote_group.add(cloud_test_row)

        self._cloud_diag_label = Gtk.Label(
            label="Ready to verify Tapo Cloud Relay login.",
            xalign=0.0,
        )
        self._cloud_diag_label.add_css_class("diag-output")
        self._cloud_diag_label.set_wrap(True)
        self._cloud_diag_label.set_selectable(True)
        remote_group.add(self._cloud_diag_label)
        page.add(remote_group)

        sim_group = Adw.PreferencesGroup(
            title="Mock Simulator",
            description="Test both cameras and C460 battery/failure scenarios locally without hardware.",
        )

        self._mock_mode_row = Adw.SwitchRow(
            title="Enable Mock Mode",
            subtitle="Use local GStreamer synthetic streams and C460 sleep-state simulator",
        )
        self._mock_mode_row.set_active(bool(self._config.mock_mode))
        sim_group.add(self._mock_mode_row)

        self._mock_scenario_row = Adw.ComboRow(
            title="Mock C460 Scenario",
            subtitle="Inject specific C460 wake/stream edge cases in Mock Mode",
        )
        self._mock_scenario_row.set_model(
            _make_string_list([lbl for _, lbl in MOCK_SCENARIO_CHOICES])
        )
        scen_idx = next(
            (
                i
                for i, (val, _) in enumerate(MOCK_SCENARIO_CHOICES)
                if val == (self._config.mock_scenario or "normal")
            ),
            0,
        )
        self._mock_scenario_row.set_selected(scen_idx)
        sim_group.add(self._mock_scenario_row)

        page.add(sim_group)

        actions_group = Adw.PreferencesGroup()
        save_row = Adw.ActionRow(
            title="Apply Changes",
            subtitle="Save settings to XDG config and credentials to GNOME Keyring",
        )
        self._save_btn = Gtk.Button(label="Save & Apply")
        self._save_btn.add_css_class("suggested-action")
        self._save_btn.add_css_class("pill")
        self._save_btn.set_valign(Gtk.Align.CENTER)
        self._save_btn.connect("clicked", lambda _b: self.apply_changes(close_after=True))
        save_row.add_suffix(self._save_btn)
        actions_group.add(save_row)
        page.add(actions_group)

        self.add(page)

    # ------------------------------------------------------------------
    # Persistence & Credentials
    # ------------------------------------------------------------------

    def _safe_has_password(self, camera_id: str, account_type: str) -> bool:
        try:
            return self._cred_store.has_password(camera_id, account_type=account_type)
        except Exception:
            return False

    def collect_config(self) -> AppConfig:
        """Assemble an updated non-secret AppConfig from current widget values."""
        timeout_idx = int(self._timeout_row.get_selected())
        timeout_secs = C460_TIMEOUT_CHOICES[
            min(timeout_idx, len(C460_TIMEOUT_CHOICES) - 1)
        ][0]

        adapter_idx = int(self._c460_adapter_row.get_selected())
        c460_adapter = C460_ADAPTER_CHOICES[
            min(adapter_idx, len(C460_ADAPTER_CHOICES) - 1)
        ][0]

        sub_idx = int(self._c460_subtype_row.get_selected())
        c460_subtype = C460_SUBTYPE_CHOICES[
            min(sub_idx, len(C460_SUBTYPE_CHOICES) - 1)
        ][0]

        scen_idx = int(self._mock_scenario_row.get_selected())
        mock_scenario = MOCK_SCENARIO_CHOICES[
            min(scen_idx, len(MOCK_SCENARIO_CHOICES) - 1)
        ][0]

        conn_idx = int(self._conn_mode_row.get_selected())
        connection_mode = CONNECTION_MODE_CHOICES[
            min(conn_idx, len(CONNECTION_MODE_CHOICES) - 1)
        ][0]
        cloud_email = self._cloud_email_row.get_text().strip()

        updated_c210 = CameraConfig(
            camera_id=self._c210.camera_id,
            name=self._c210_name_row.get_text().strip() or "Tapo C210 · Indoor",
            kind=CameraKind.C210_WIRED,
            host=self._c210_host_row.get_text().strip(),
            rtsp_port=int(self._c210_rtsp_row.get_value()),
            onvif_port=int(self._c210_onvif_row.get_value()),
            c460_adapter="none",
            c460_subtype=1,
            c460_session_seconds=timeout_secs,
            c460_max_session_seconds=max(timeout_secs, 600),
            username=self._c210_user_row.get_text().strip(),
        )
        updated_c460 = CameraConfig(
            camera_id=self._c460.camera_id,
            name=self._c460_name_row.get_text().strip() or "Tapo C460 KIT · Outdoor",
            kind=CameraKind.C460_BATTERY,
            host=self._c460_host_row.get_text().strip(),
            rtsp_port=554,
            onvif_port=2020,
            c460_adapter=c460_adapter,
            c460_subtype=c460_subtype,
            c460_session_seconds=timeout_secs,
            c460_max_session_seconds=max(timeout_secs, 600),
            username=self._c460_user_row.get_text().strip(),
        )

        return AppConfig(
            cameras=[updated_c210, updated_c460],
            dark_mode=bool(self._dark_mode_row.get_active()),
            muted_by_default=bool(self._muted_row.get_active()),
            compact_mode=bool(self._config.compact_mode),
            default_c460_seconds=timeout_secs,
            mock_mode=bool(self._mock_mode_row.get_active()),
            mock_scenario=mock_scenario,
            connection_mode=connection_mode,
            cloud_email=cloud_email,
            home_wifi_ssid=self._home_wifi_row.get_text().strip(),
            auto_privacy_c210_at_home=bool(self._c210_auto_privacy_row.get_active()),
        )

    def apply_changes(self, *, close_after: bool = False) -> AppConfig:
        """Persist passwords exclusively to Keyring and invoke `on_save`."""
        c210_pw = self._c210_pass_row.get_text()
        if c210_pw:
            try:
                self._cred_store.set_password(
                    self._c210.camera_id,
                    c210_pw,
                    account_type=ACCOUNT_C210_CAMERA,
                )
                self._c210_pass_row.set_text("")
            except KeyringError as exc:
                self._c210_diag_label.set_label(f"Keyring error: {exc}")

        c460_pw = self._c460_pass_row.get_text()
        if c460_pw:
            try:
                self._cred_store.set_password(
                    self._c460.camera_id,
                    c460_pw,
                    account_type=ACCOUNT_C460_CLOUD,
                )
                self._c460_pass_row.set_text("")
            except KeyringError as exc:
                self._c460_diag_label.set_label(f"Keyring error: {exc}")

        updated = self.collect_config()
        self._config = updated
        if self._on_save is not None:
            self._on_save(updated)
        if close_after:
            self.close()
        return updated

    def _on_dialog_closed(self, _dialog: Adw.PreferencesDialog) -> None:
        self.apply_changes(close_after=False)

    # ------------------------------------------------------------------
    # Discovery & Connection Tests (background threads, redacted output)
    # ------------------------------------------------------------------

    def _on_discover_c210(self, _btn: Gtk.Button) -> None:
        self._discover_btn.set_sensitive(False)
        self._c210_diag_label.set_label("1/1 Scanning LAN via ONVIF WS-Discovery (2s)…")

        def _worker() -> None:
            found = discover_onvif_cameras(timeout_s=2.0)

            def _finish() -> bool:
                self._discover_btn.set_sensitive(True)
                if not found:
                    self._c210_diag_label.set_label(
                        "No ONVIF cameras responded within 2s. Enter your C210 LAN IP manually."
                    )
                else:
                    first = found[0]
                    self._c210_host_row.set_text(first.host)
                    self._c210_onvif_row.set_value(float(first.onvif_port))
                    lines = [f"Discovered {len(found)} camera(s):"]
                    for cam in found:
                        tag = "Tapo" if cam.is_tapo else "ONVIF"
                        lines.append(f"  • [{tag}] {cam.name} — {cam.host}:{cam.onvif_port}")
                    self._c210_diag_label.set_label("\n".join(lines))
                return GLib.SOURCE_REMOVE

            GLib.idle_add(_finish)

        threading.Thread(target=_worker, daemon=True, name="onvif-discover").start()

    def _on_test_c210(self, _btn: Gtk.Button) -> None:
        host = self._c210_host_row.get_text().strip()
        rtsp_port = int(self._c210_rtsp_row.get_value())
        onvif_port = int(self._c210_onvif_row.get_value())
        username = self._c210_user_row.get_text().strip()
        typed_pw = self._c210_pass_row.get_text()

        if not host:
            self._c210_diag_label.set_label(
                "Step 1: Host IP is empty — enter your C210 LAN IP or enable Mock Mode."
            )
            return

        self._c210_test_btn.set_sensitive(False)
        self._c210_diag_label.set_label(f"Testing C210 at {host}…")

        def _worker() -> None:
            pw = typed_pw
            if not pw:
                try:
                    pw = (
                        self._cred_store.get_password(
                            self._c210.camera_id, account_type=ACCOUNT_C210_CAMERA
                        )
                        or ""
                    )
                except Exception:
                    pw = ""

            steps: list[str] = []
            try:
                _, redacted = build_rtsp_uri(host, rtsp_port, "stream2", username, pw)
                steps.append(f"1. Endpoint: {redacted}")
            except Exception as exc:
                steps.append(f"1. Endpoint error: {redact_secrets(str(exc), [pw])}")

            steps.append(
                f"2. Credentials: {'configured' if (username and pw) else 'missing username or password'}"
            )

            rtsp_ok = False
            try:
                with socket.create_connection((host, rtsp_port), timeout=2.0):
                    rtsp_ok = True
            except OSError as exc:
                steps.append(f"3. RTSP TCP {rtsp_port}: unreachable ({redact_secrets(str(exc), [pw])})")
            if rtsp_ok:
                steps.append(f"3. RTSP TCP {rtsp_port}: reachable ✓")

            try:
                with socket.create_connection((host, onvif_port), timeout=2.0):
                    steps.append(f"4. ONVIF TCP {onvif_port}: reachable ✓")
            except OSError:
                steps.append(f"4. ONVIF TCP {onvif_port}: not responding (PTZ may require LAN access)")

            report = redact_secrets("\n".join(steps), [pw])

            def _finish() -> bool:
                self._c210_test_btn.set_sensitive(True)
                self._c210_diag_label.set_label(report)
                return GLib.SOURCE_REMOVE

            GLib.idle_add(_finish)

        threading.Thread(target=_worker, daemon=True, name="test-c210").start()

    def _on_test_c460(self, _btn: Gtk.Button) -> None:
        host = self._c460_host_row.get_text().strip()
        username = self._c460_user_row.get_text().strip()
        typed_pw = self._c460_pass_row.get_text()
        adapter_idx = int(self._c460_adapter_row.get_selected())
        adapter_name = C460_ADAPTER_CHOICES[
            min(adapter_idx, len(C460_ADAPTER_CHOICES) - 1)
        ][0]
        sub_idx = int(self._c460_subtype_row.get_selected())
        subtype = C460_SUBTYPE_CHOICES[min(sub_idx, len(C460_SUBTYPE_CHOICES) - 1)][0]

        pw = typed_pw
        if not pw:
            try:
                pw = (
                    self._cred_store.get_password(
                        self._c460.camera_id, account_type=ACCOUNT_C460_CLOUD
                    )
                    or ""
                )
            except Exception:
                pw = ""

        steps: list[str] = [f"1. Adapter: {adapter_name} (subtype={subtype})"]
        if adapter_name == "mock":
            steps.append("2. Mock Simulator ready ✓ (battery-safe, zero network)")
        else:
            if not host:
                steps.append("2. Host IP: missing — enter your C460 LAN IP")
            else:
                steps.append(f"2. Host IP: {host}")

            if pw:
                try:
                    _, redacted = build_go2rtc_tapo_source(
                        host or "0.0.0.0",
                        password=pw,
                        username=username,
                        subtype=subtype,
                    )
                    steps.append(f"3. Tapo Source (redacted): {redacted}")
                except Exception as exc:
                    steps.append(f"3. Source error: {redact_secrets(str(exc), [pw])}")
            else:
                steps.append("3. Credentials: Tapo password not yet stored in GNOME Keyring")

            if adapter_name == "go2rtc":
                go2rtc_bin = shutil.which("go2rtc")
                if not go2rtc_bin:
                    local_bin = Path.home() / ".local" / "bin" / "go2rtc"
                    if local_bin.is_file():
                        go2rtc_bin = str(local_bin)
                steps.append(
                    f"4. go2rtc binary: {go2rtc_bin} ✓"
                    if go2rtc_bin
                    else "4. go2rtc binary: not found on PATH (install go2rtc for real C460 LAN streaming)"
                )
            elif adapter_name == "pytapo":
                try:
                    import pytapo  # type: ignore[import-not-found]  # noqa: F401

                    steps.append("4. pytapo package: installed ✓")
                except ImportError:
                    steps.append("4. pytapo package: not installed (optional)")

            steps.append("5. Battery safety: camera was NOT woken during this readiness check.")

        self._c460_diag_label.set_label(redact_secrets("\n".join(steps), [pw]))

    def _on_use_current_wifi(self, _btn: Gtk.Button) -> None:
        ssid = get_current_wifi_ssid()
        if ssid:
            self._home_wifi_row.set_text(ssid)
            self._cloud_diag_label.set_label(f"Home Wi-Fi set to: {ssid}")
        else:
            self._cloud_diag_label.set_label("No active Wi-Fi connection detected (Ethernet or offline).")

    def _on_clear_cloud_session(self, _btn: Gtk.Button) -> None:
        email = self._cloud_email_row.get_text().strip()
        client = TapoCloudClient(
            email=email,
            credential_store=self._cred_store,
            password_camera_id=self._c460.camera_id,
        )
        client.clear_session()
        self._cloud_diag_label.set_label("Cleared cached Tapo Cloud session token from GNOME Keyring.")

    def _on_test_cloud_login(self, _btn: Gtk.Button) -> None:
        email = self._cloud_email_row.get_text().strip() or self._c460_user_row.get_text().strip()
        typed_pw = self._c460_pass_row.get_text()
        if not email:
            self._cloud_diag_label.set_label("Enter your Tapo Cloud account email first.")
            return

        self._cloud_test_btn.set_sensitive(False)
        self._cloud_diag_label.set_label("Connecting to Tapo Cloud…")

        def _worker() -> None:
            client = TapoCloudClient(
                email=email,
                password=typed_pw if typed_pw else None,
                credential_store=self._cred_store,
                password_camera_id=self._c460.camera_id,
            )
            try:
                cams = client.list_cameras(force_refresh=True)
                summary = ", ".join(
                    f"{c.get('deviceModel', '?')} ({c.get('alias') or c.get('deviceName') or 'camera'})"
                    for c in cams
                )
                msg = (
                    f"Tapo Cloud OK ✓ — found {len(cams)} camera(s): {summary}"
                    if cams
                    else "Tapo Cloud login OK ✓ — no IP cameras found on this account."
                )
            except TapoCloudMfaRequiredError:
                msg = "Tapo Cloud requires MFA verification — switch to Cloud Relay in main window to complete MFA."
            except Exception as exc:
                msg = redact_secrets(f"Tapo Cloud login failed: {exc}", [typed_pw])

            def _done() -> bool:
                self._cloud_test_btn.set_sensitive(True)
                self._cloud_diag_label.set_label(msg)
                return GLib.SOURCE_REMOVE

            GLib.idle_add(_done)

        threading.Thread(target=_worker, daemon=True, name="test-tapo-cloud").start()

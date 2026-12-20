"""Unit & integration tests for Tapo Cloud Relay and Hybrid LAN/Cloud routing."""

from __future__ import annotations

import asyncio
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tapo_viewer.adapters.tapo_cloud import (
    TapoCloudClient,
    TapoCloudControlAdapter,
    TapoCloudError,
    TapoCloudStreamAdapter,
    _build_relay_control_frame,
    _extract_cloud_battery_telemetry,
    create_cloud_ssl_context,
)
from tapo_viewer.contracts import CameraConfig, CameraKind, CameraState, StreamEndpoint
from tapo_viewer.media.player import GstCameraPlayer
from tapo_viewer.platform.config import AppConfig, default_cameras, load_config, save_config
from tapo_viewer.platform.network import detect_transport
from tapo_viewer.platform.keyring import (
    ACCOUNT_C460_CLOUD,
    ACCOUNT_TAPO_CLOUD_SESSION,
    MemoryCredentialStore,
)
from tapo_viewer.ui.app import build_arg_parser


class TestTapoCloudUnit(unittest.TestCase):
    def test_root_ca_bundle_and_ssl_context_load(self) -> None:
        ctx = create_cloud_ssl_context()
        self.assertIsNotNone(ctx)

    def test_keyring_session_roundtrip_and_clear(self) -> None:
        store = MemoryCredentialStore()
        store.set_password("c460_outdoor", "MySecretCloudPw!", account_type=ACCOUNT_C460_CLOUD)
        store.set_password(
            "tapo_cloud_account",
            json.dumps(
                {
                    "token": "tok-abc-123",
                    "base_url": "https://eu-wap.tplinkcloud.com",
                    "terminal_uuid": "TERM123456",
                }
            ),
            account_type=ACCOUNT_TAPO_CLOUD_SESSION,
        )

        client = TapoCloudClient(email="user@example.com", credential_store=store)
        self.assertTrue(client.is_authenticated)

        client.clear_session()
        self.assertFalse(client.is_authenticated)
        self.assertIsNone(
            store.get_password("tapo_cloud_account", account_type=ACCOUNT_TAPO_CLOUD_SESSION)
        )
        # Main cloud password remains intact in keyring.
        self.assertTrue(store.has_password("c460_outdoor", account_type=ACCOUNT_C460_CLOUD))

    def test_find_camera_matches_c210_and_c460(self) -> None:
        client = TapoCloudClient(email="user@example.com")
        client._cached_cameras = [
            {"deviceModel": "C210", "alias": "Living Room", "deviceId": "DEV_C210"},
            {"deviceModel": "C460", "alias": "Garden Solar", "deviceId": "DEV_C460"},
        ]
        client._cameras_cached_at = 1e18

        defaults = default_cameras()
        c210 = client.find_camera(defaults[0])
        c460 = client.find_camera(defaults[1])
        self.assertEqual(c210["deviceId"], "DEV_C210")
        self.assertEqual(c460["deviceId"], "DEV_C460")

    def test_relay_control_frame_format(self) -> None:
        frame = _build_relay_control_frame(
            {"type": "notification", "params": {"event_type": "heartbeat"}},
            sequence=7,
            data_received="42",
            session_id="sess-9",
        )
        text = frame.decode("utf-8")
        self.assertTrue(text.startswith("----client-stream-boundary--\r\n"))
        self.assertIn("Content-Type: application/json\r\n", text)
        self.assertIn("X-Data-Sequence: 7\r\n", text)
        self.assertIn("X-Data-Received: 42\r\n", text)
        self.assertIn("X-Session-Id: sess-9\r\n", text)
        self.assertIn('"event_type":"heartbeat"', text)

    def test_battery_telemetry_extraction(self) -> None:
        tel = _extract_cloud_battery_telemetry(
            {"deviceModel": "C460", "battery_percentage": 87, "is_charging": True}
        )
        self.assertIsNotNone(tel)
        assert tel is not None
        self.assertEqual(tel.battery_percent, 87)
        self.assertIs(tel.solar_charging, True)
        self.assertIsNone(_extract_cloud_battery_telemetry({"deviceModel": "C210"}))

    def test_cloud_stream_adapter_never_wakes_on_init(self) -> None:
        store = MemoryCredentialStore()
        client = TapoCloudClient(email="user@example.com", credential_store=store)
        c460_cfg = default_cameras()[1]
        adapter = TapoCloudStreamAdapter(c460_cfg, client)
        self.assertEqual(adapter.get_state(), CameraState.SLEEPING)
        self.assertIsNone(adapter.get_last_telemetry())
        asyncio.run(adapter.close_stream())
        self.assertEqual(adapter.get_state(), CameraState.SLEEPING)

    def test_config_connection_mode_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tapo-cfg-cloud-") as td:
            path = Path(td) / "config.toml"
            cfg = AppConfig(
                connection_mode="cloud",
                cloud_email="owner@example.com",
                home_wifi_ssid="MyHomeWiFi",
            )
            save_config(cfg, path=path)
            loaded = load_config(path=path)
            self.assertEqual(loaded.connection_mode, "cloud")
            self.assertEqual(loaded.cloud_email, "owner@example.com")
            self.assertEqual(loaded.home_wifi_ssid, "MyHomeWiFi")

            # Invalid values sanitize cleanly back to 'auto'.
            raw = path.read_text(encoding="utf-8").replace('"cloud"', '"invalid_mode"')
            path.write_text(raw, encoding="utf-8")
            sanitized = load_config(path=path)
            self.assertEqual(sanitized.connection_mode, "auto")

    def test_cli_mode_flag_parsing(self) -> None:
        parser = build_arg_parser()
        args = parser.parse_args(["--mode", "cloud"])
        self.assertEqual(args.mode, "cloud")
        args_default = parser.parse_args([])
        self.assertIsNone(args_default.mode)

    def test_player_refuses_non_loopback_tcp_uri(self) -> None:
        errors: list[str] = []
        player = GstCameraPlayer(
            camera_kind=CameraKind.C210_WIRED,
            force_headless=True,
            dispatch_on_main_loop=False,
            on_error=errors.append,
        )
        try:
            ep = StreamEndpoint(
                uri="tcp://192.0.2.10:9999",
                is_gst_pipeline=False,
                redacted_uri="tcp://192.0.2.10:9999",
            )
            player.play(ep)
            self.assertTrue(any("non-loopback" in e.lower() for e in errors))
            self.assertEqual(player.state, CameraState.ERROR)
        finally:
            player.dispose()

    def test_window_hybrid_mode_switching_and_c460_stays_sleeping(self) -> None:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gdk

        if Gdk.Display.get_default() is None:
            self.skipTest("No GDK display available")

        from tapo_viewer.ui.window import TapoViewerWindow

        store = MemoryCredentialStore()
        store.set_password("c460_outdoor", "CloudPw123", account_type=ACCOUNT_C460_CLOUD)
        cams = default_cameras()
        cams[0].host = "127.0.0.1"
        cams[0].rtsp_port = 1  # Unreachable port for fast Auto -> Cloud test
        cams[1].host = "127.0.0.1"
        cams[1].username = "owner@example.com"

        cfg = AppConfig(
            cameras=cams,
            mock_mode=False,
            connection_mode="cloud",
            cloud_email="owner@example.com",
        )
        win = TapoViewerWindow(
            config=cfg,
            credential_store=store,
            force_headless=True,
            persist_config=False,
            auto_start_c210=False,
        )
        try:
            self.assertEqual(win.connection_mode, "cloud")
            self.assertEqual(win.active_transport, "cloud")
            self.assertIsInstance(win.c210_stream_adapter, TapoCloudStreamAdapter)
            self.assertIsInstance(win.c210_control_adapter, TapoCloudControlAdapter)
            self.assertIsInstance(win.c460_stream_adapter, TapoCloudStreamAdapter)
            # Battery safety invariant: C460 MUST stay SLEEPING in Cloud mode too!
            self.assertEqual(win.c460_guard.state, CameraState.SLEEPING)

            # Switch back to LAN mode cleanly
            win.set_connection_mode("lan")
            self.assertEqual(win.connection_mode, "lan")
            self.assertEqual(win.active_transport, "lan")
            self.assertEqual(win.c460_guard.state, CameraState.SLEEPING)
        finally:
            win.shutdown()

    def test_detect_transport_inside_and_outside_wifi(self) -> None:
        # 1. Away on a different Wi-Fi (no Ethernet) -> instant 'cloud' without TCP wait
        with mock.patch(
            "tapo_viewer.platform.network.get_active_network_connections",
            return_value=(["CoffeeShop-5G"], False),
        ):
            transport, reason = asyncio.run(
                detect_transport(
                    c210_host="127.0.0.1",
                    c210_port=1,
                    home_wifi_ssid="HomeWiFi",
                    timeout_s=0.2,
                )
            )
        self.assertEqual(transport, "cloud")
        self.assertEqual(reason, "wifi:CoffeeShop-5G")

        # 2. On Home Wi-Fi with reachable local TCP listener -> 'lan'
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            with mock.patch(
                "tapo_viewer.platform.network.get_active_network_connections",
                return_value=(["HomeWiFi"], False),
            ):
                transport, reason = asyncio.run(
                    detect_transport(
                        c210_host="127.0.0.1",
                        c210_port=port,
                        home_wifi_ssid="HomeWiFi",
                        timeout_s=0.5,
                    )
                )
            self.assertEqual(transport, "lan")
            self.assertEqual(reason, "lan_reachable")
        finally:
            srv.close()

        # 3. On Home Wi-Fi but LAN blocked (e.g. VPN without LAN discovery) -> 'cloud'
        with mock.patch(
            "tapo_viewer.platform.network.get_active_network_connections",
            return_value=(["HomeWiFi"], False),
        ):
            transport, reason = asyncio.run(
                detect_transport(
                    c210_host="127.0.0.1",
                    c210_port=port,  # closed above
                    home_wifi_ssid="HomeWiFi",
                    timeout_s=0.2,
                )
            )
        self.assertEqual(transport, "cloud")
        self.assertEqual(reason, "lan_unreachable")


if __name__ == "__main__":
    unittest.main()

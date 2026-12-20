"""Unit tests for Tapo Viewer core adapters, C460 session guard, and Phase 0 probe CLI.

Uses stdlib ``unittest.TestCase`` so tests run cleanly under both
``/usr/bin/python3 -m unittest`` and ``pytest``.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

from tapo_viewer.adapters.c210_rtsp import (
    C210ControlAdapter,
    C210RtspAdapter,
    ControlUnavailableError,
    build_rtsp_uri,
    parse_onvif_presets_xml,
)
from tapo_viewer.adapters.c460_go2rtc import (
    C460Go2RtcAdapter,
    build_go2rtc_tapo_source,
    render_go2rtc_config,
)
from tapo_viewer.adapters.c460_pytapo import (
    C460PyTapoAdapter,
    PyTapoUnavailableError,
    _extract_telemetry_from_info,
)
from tapo_viewer.adapters.c460_session import C460SessionGuard
from tapo_viewer.adapters.discovery import (
    build_ws_discovery_probe,
    parse_ws_discovery_response,
)
from tapo_viewer.contracts import (
    CameraConfig,
    CameraKind,
    CameraState,
    SessionSnapshot,
    SessionTelemetry,
    StreamAdapter,
    StreamEndpoint,
    StreamQuality,
)
from tapo_viewer.platform.keyring import (
    ACCOUNT_C210_CAMERA,
    ACCOUNT_C460_CLOUD,
    MemoryCredentialStore,
    redact_secrets,
)
from tools import tapo_probe


# ---------------------------------------------------------------------------
# Helpers & Fakes
# ---------------------------------------------------------------------------


class FakeClock:
    """Deterministic injectable monotonic clock for session guard tests."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


class FakeC460Adapter(StreamAdapter):
    """Deterministic fake StreamAdapter for C460SessionGuard unit tests."""

    def __init__(
        self,
        *,
        wake_delay: float = 0.0,
        fail_open_exc: Exception | None = None,
        fail_close_exc: Exception | None = None,
        telemetry: SessionTelemetry | None = None,
    ) -> None:
        self.wake_delay = wake_delay
        self.fail_open_exc = fail_open_exc
        self.fail_close_exc = fail_close_exc
        self.telemetry = telemetry or SessionTelemetry(
            battery_percent=91,
            solar_charging=True,
            captured_at=1700000000.0,
        )
        self.open_calls: list[StreamQuality] = []
        self.close_calls: int = 0
        self.telemetry_calls: int = 0
        self._state: CameraState = CameraState.SLEEPING
        self.open_started = asyncio.Event()

    async def open_stream(self, quality: StreamQuality) -> StreamEndpoint:
        self.open_calls.append(quality)
        self._state = CameraState.WAKING
        self.open_started.set()
        if self.wake_delay > 0:
            await asyncio.sleep(self.wake_delay)
        if self.fail_open_exc is not None:
            self._state = CameraState.ERROR
            raise self.fail_open_exc
        self._state = CameraState.LIVE
        return StreamEndpoint(
            uri=f"rtsp://127.0.0.1:18554/c460_{quality.value}",
            is_gst_pipeline=False,
            quality=quality,
            label=f"Fake C460 {quality.value}",
            redacted_uri=f"rtsp://127.0.0.1:18554/c460_{quality.value}",
        )

    async def close_stream(self) -> None:
        self.close_calls += 1
        if self.fail_close_exc is not None:
            self._state = CameraState.ERROR
            raise self.fail_close_exc
        self._state = CameraState.SLEEPING

    def get_state(self) -> CameraState:
        return self._state

    def get_last_telemetry(self) -> SessionTelemetry | None:
        self.telemetry_calls += 1
        return self.telemetry


# ---------------------------------------------------------------------------
# 1. C210 Direct RTSP & Control Adapter Tests
# ---------------------------------------------------------------------------


class TestC210Adapters(unittest.TestCase):
    def test_c210_rtsp_uri_encoding_and_redaction(self) -> None:
        secret_pw = "P@ss:w0rd/with#chars &%"
        raw, redacted = build_rtsp_uri(
            host="192.168.1.50",
            port=554,
            stream_path="stream2",
            username="cam@user",
            password=secret_pw,
        )
        self.assertTrue(raw.startswith("rtsp://cam%40user:"))
        self.assertIn(quote(secret_pw, safe=""), raw)
        self.assertTrue(raw.endswith("@192.168.1.50:554/stream2"))

        self.assertEqual(redacted, "rtsp://***:***@192.168.1.50:554/stream2")
        self.assertNotIn(secret_pw, redacted)
        self.assertNotIn(quote(secret_pw, safe=""), redacted)

    def test_c210_rtsp_adapter_sub_and_main_and_no_repr_leak(self) -> None:
        secret_pw = "Sup3r#Secret@C210!"
        store = MemoryCredentialStore()
        store.set_password("c210-living", secret_pw, account_type=ACCOUNT_C210_CAMERA)

        cfg = CameraConfig(
            camera_id="c210-living",
            name="Tapo C210",
            kind=CameraKind.C210_WIRED,
            host="192.168.1.210",
            rtsp_port=554,
            username="tapo_cam",
        )
        adapter = C210RtspAdapter(cfg, credential_store=store)

        async def _run() -> None:
            sub_ep = await adapter.open_stream(StreamQuality.SUB)
            self.assertFalse(sub_ep.is_gst_pipeline)
            self.assertEqual(sub_ep.quality, StreamQuality.SUB)
            self.assertTrue(sub_ep.uri.endswith("/stream2"))
            self.assertEqual(sub_ep.redacted_uri, "rtsp://***:***@192.168.1.210:554/stream2")
            self.assertNotIn(secret_pw, sub_ep.redacted_uri)
            self.assertNotIn(secret_pw, repr(sub_ep))
            self.assertNotIn(quote(secret_pw, safe=""), repr(sub_ep))
            self.assertEqual(adapter.get_state(), CameraState.LIVE)
            self.assertIsNone(adapter.get_last_telemetry())

            main_ep = await adapter.open_stream(StreamQuality.MAIN)
            self.assertEqual(main_ep.quality, StreamQuality.MAIN)
            self.assertTrue(main_ep.uri.endswith("/stream1"))
            self.assertEqual(main_ep.redacted_uri, "rtsp://***:***@192.168.1.210:554/stream1")

            await adapter.close_stream()
            self.assertEqual(adapter.get_state(), CameraState.SLEEPING)

        asyncio.run(_run())

    def test_c210_onvif_preset_xml_parser_and_privacy_fallback(self) -> None:
        sample_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
                    xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl"
                    xmlns:tt="http://www.onvif.org/ver10/schema">
          <s:Body>
            <tptz:GetPresetsResponse>
              <tptz:Preset token="1"><tt:Name>Living Room</tt:Name></tptz:Preset>
              <tptz:Preset token="2"><tt:Name>Front Door</tt:Name></tptz:Preset>
            </tptz:GetPresetsResponse>
          </s:Body>
        </s:Envelope>"""
        presets = parse_onvif_presets_xml(sample_xml)
        self.assertEqual(presets, [("1", "Living Room"), ("2", "Front Door")])

        cfg = CameraConfig(
            camera_id="c210-ctrl",
            name="Tapo C210",
            kind=CameraKind.C210_WIRED,
            host="127.0.0.1",
            username="admin",
        )
        ctrl = C210ControlAdapter(cfg, password="secret", prefer_pytapo=False)

        async def _run() -> None:
            self.assertIsNone(await ctrl.get_privacy_mode())
            with self.assertRaises(ControlUnavailableError):
                await ctrl.set_privacy_mode(True)

        try:
            asyncio.run(_run())
        finally:
            ctrl.shutdown()

    def test_c210_privacy_uses_cloud_fallback_when_pytapo_unavailable(self) -> None:
        cfg = CameraConfig(
            camera_id="c210-ctrl-fb",
            name="Tapo C210",
            kind=CameraKind.C210_WIRED,
            host="127.0.0.1",
            username="admin",
        )

        class _FakePrivacyFallback:
            def __init__(self) -> None:
                self.state = False
                self.calls: list[tuple[str, bool | None]] = []
                self.shutdown_called = False

            async def get_privacy_mode(self) -> bool | None:
                self.calls.append(("get", None))
                return self.state

            async def set_privacy_mode(self, enabled: bool) -> bool:
                self.calls.append(("set", enabled))
                self.state = bool(enabled)
                return self.state

            def shutdown(self) -> None:
                self.shutdown_called = True

        fallback = _FakePrivacyFallback()
        ctrl = C210ControlAdapter(
            cfg,
            password="secret",
            prefer_pytapo=False,
            privacy_fallback=fallback,  # type: ignore[arg-type]
        )

        async def _run() -> None:
            self.assertFalse(await ctrl.get_privacy_mode())
            self.assertTrue(await ctrl.set_privacy_mode(True))
            self.assertTrue(await ctrl.get_privacy_mode())
            self.assertFalse(await ctrl.set_privacy_mode(False))

        try:
            asyncio.run(_run())
        finally:
            ctrl.shutdown()

        self.assertTrue(fallback.shutdown_called)
        self.assertEqual(
            fallback.calls,
            [("get", None), ("set", True), ("get", None), ("set", False)],
        )


# ---------------------------------------------------------------------------
# 2. C460SessionGuard Tests (Injectable Fake Clock)
# ---------------------------------------------------------------------------


class TestC460SessionGuard(unittest.TestCase):
    def test_wake_countdown_extend_cap_and_timeout(self) -> None:
        clock = FakeClock(start=500.0)
        adapter = FakeC460Adapter()
        snapshots: list[SessionSnapshot] = []
        guard = C460SessionGuard(
            adapter,
            default_seconds=120.0,
            max_session_seconds=300.0,
            clock=clock,
            on_state_change=snapshots.append,
            auto_tick=False,
        )

        # Starts sleeping with ZERO wake calls and ZERO background telemetry polling.
        init_snap = guard.get_snapshot()
        self.assertEqual(init_snap.state, CameraState.SLEEPING)
        self.assertEqual(init_snap.remaining_seconds, 0.0)
        self.assertEqual(adapter.open_calls, [])
        self.assertEqual(adapter.telemetry_calls, 0)

        async def _run() -> None:
            live = await guard.wake_live_view(StreamQuality.SUB)
            self.assertEqual(live.state, CameraState.LIVE)
            self.assertAlmostEqual(live.remaining_seconds, 120.0)
            self.assertAlmostEqual(live.max_remaining_seconds, 300.0)
            self.assertIsNotNone(live.telemetry)
            assert live.telemetry is not None
            self.assertEqual(live.telemetry.battery_percent, 91)
            self.assertEqual(len(adapter.open_calls), 1)

            # Single-session invariant: repeated wake with same quality reuses active session.
            again = await guard.wake_live_view(StreamQuality.SUB)
            self.assertEqual(again.state, CameraState.LIVE)
            self.assertEqual(len(adapter.open_calls), 1)

            # Advance 50s -> remaining 70s, max_remaining 250s.
            clock.advance(50.0)
            mid = await guard.tick()
            self.assertEqual(mid.state, CameraState.LIVE)
            self.assertAlmostEqual(mid.remaining_seconds, 70.0)
            self.assertAlmostEqual(mid.max_remaining_seconds, 250.0)
            self.assertTrue(guard.can_extend)

            # Extend +120s -> remaining 190s (still under 250s cap).
            ext1 = guard.extend(120.0)
            self.assertAlmostEqual(ext1.remaining_seconds, 190.0)
            self.assertTrue(guard.can_extend)

            # Extend +120s again -> strictly capped at hard max (250s remaining from now).
            ext2 = guard.extend(120.0)
            self.assertAlmostEqual(ext2.remaining_seconds, 250.0)
            self.assertAlmostEqual(ext2.max_remaining_seconds, 250.0)
            self.assertFalse(guard.can_extend)

            # Advance past hard cap -> tick() triggers automatic teardown.
            clock.advance(250.0)
            self.assertTrue(guard.is_expired())
            ended = await guard.tick()
            self.assertEqual(ended.state, CameraState.SLEEPING)
            self.assertEqual(ended.remaining_seconds, 0.0)
            self.assertIsNone(ended.active_endpoint)
            self.assertIsNotNone(ended.telemetry)
            assert ended.telemetry is not None
            self.assertEqual(ended.telemetry.battery_percent, 91)
            self.assertEqual(adapter.close_calls, 1)
            self.assertEqual(guard.last_end_reason, "timeout")

        asyncio.run(_run())
        states = [s.state for s in snapshots]
        self.assertIn(CameraState.WAKING, states)
        self.assertIn(CameraState.LIVE, states)
        self.assertIn(CameraState.STOPPING, states)
        self.assertEqual(states[-1], CameraState.SLEEPING)

    def test_cancel_during_wake(self) -> None:
        clock = FakeClock()
        adapter = FakeC460Adapter(wake_delay=5.0)
        guard = C460SessionGuard(
            adapter,
            default_seconds=120.0,
            max_session_seconds=600.0,
            clock=clock,
            auto_tick=False,
        )

        async def _run() -> None:
            wake_task = asyncio.create_task(guard.wake_live_view(StreamQuality.SUB))
            await asyncio.wait_for(adapter.open_started.wait(), timeout=2.0)
            self.assertEqual(guard.state, CameraState.WAKING)

            snap = await guard.cancel_wake()
            self.assertEqual(snap.state, CameraState.SLEEPING)
            self.assertIsNone(snap.active_endpoint)
            self.assertGreaterEqual(adapter.close_calls, 1)

            await wake_task
            self.assertEqual(guard.state, CameraState.SLEEPING)

        asyncio.run(_run())

    def test_suspend_teardown_and_never_wakes_on_resume(self) -> None:
        clock = FakeClock()
        adapter = FakeC460Adapter()
        guard = C460SessionGuard(
            adapter,
            default_seconds=120.0,
            max_session_seconds=600.0,
            clock=clock,
            auto_tick=False,
        )

        async def _run() -> None:
            await guard.wake_live_view(StreamQuality.SUB)
            self.assertEqual(guard.state, CameraState.LIVE)

            # Simulate org.freedesktop.login1 PrepareForSleep(True).
            guard.on_prepare_for_sleep(True)
            await asyncio.sleep(0.05)

            self.assertEqual(guard.state, CameraState.SLEEPING)
            self.assertEqual(adapter.close_calls, 1)
            self.assertEqual(guard.last_end_reason, "system_suspend")

            # Simulate resume PrepareForSleep(False): MUST NEVER auto-wake.
            guard.on_prepare_for_sleep(False)
            await asyncio.sleep(0.05)
            self.assertEqual(guard.state, CameraState.SLEEPING)
            self.assertEqual(len(adapter.open_calls), 1)

        asyncio.run(_run())

    def test_failed_wake_and_failed_teardown(self) -> None:
        clock = FakeClock()

        # Auth failure should not retry infinitely (stops after 1 attempt on auth error).
        auth_adapter = FakeC460Adapter(fail_open_exc=RuntimeError("401 Unauthorized auth error"))
        auth_guard = C460SessionGuard(
            auth_adapter,
            max_wake_attempts=3,
            clock=clock,
            auto_tick=False,
        )

        async def _run_auth() -> None:
            snap = await auth_guard.wake_live_view()
            self.assertEqual(snap.state, CameraState.ERROR)
            self.assertIsNotNone(snap.last_error)
            self.assertIn("auth", (snap.last_error or "").lower())
            self.assertEqual(len(auth_adapter.open_calls), 1)

        asyncio.run(_run_auth())

        # Failed teardown should clear active session & report ERROR cleanly (never wedge).
        teardown_adapter = FakeC460Adapter(fail_close_exc=RuntimeError("sidecar socket hung"))
        teardown_guard = C460SessionGuard(
            teardown_adapter,
            clock=clock,
            auto_tick=False,
        )

        async def _run_teardown() -> None:
            live = await teardown_guard.wake_live_view()
            self.assertEqual(live.state, CameraState.LIVE)
            ended = await teardown_guard.end_live_view(reason="user_requested")
            self.assertEqual(ended.state, CameraState.ERROR)
            self.assertIsNone(ended.active_endpoint)
            self.assertEqual(ended.remaining_seconds, 0.0)
            self.assertIn("sidecar socket hung", ended.last_error or "")

        asyncio.run(_run_teardown())


# ---------------------------------------------------------------------------
# 3. C460Go2RtcAdapter Hardened Config, 0600 Runtime File & Process Cleanup
# ---------------------------------------------------------------------------


class TestC460Go2RtcAdapter(unittest.TestCase):
    def test_hardened_config_disables_unused_endpoints_and_supports_subtypes(self) -> None:
        raw_sub, redacted_sub = build_go2rtc_tapo_source(
            "192.168.1.160",
            password="Cloud@Pass#2026",
            username="user@example.com",
            subtype=1,
        )
        # go2rtc only auto-hashes cloud password when username is omitted!
        self.assertEqual(
            raw_sub,
            "tapo://Cloud%40Pass%232026@192.168.1.160?subtype=1",
        )
        self.assertNotIn("user%40example.com", raw_sub)
        self.assertNotIn("Cloud@Pass#2026", redacted_sub)
        self.assertEqual(redacted_sub, "tapo://***:***@192.168.1.160?subtype=1")

        # Pre-hashed admin:<MD5/SHA256> is preserved explicitly.
        md5_hex = "a" * 32
        raw_hashed, _ = build_go2rtc_tapo_source(
            "192.168.1.160",
            password=md5_hex,
            username="admin",
            subtype=1,
        )
        self.assertEqual(
            raw_hashed,
            f"tapo://admin:{md5_hex.upper()}@192.168.1.160?subtype=1",
        )

        raw_main, _ = build_go2rtc_tapo_source(
            "192.168.1.160",
            password="Cloud@Pass#2026",
            subtype=0,
        )
        self.assertIn("subtype=0", raw_main)

        yaml_text = render_go2rtc_config(
            rtsp_port=18554,
            stream_name="c460",
            tapo_source_uri=raw_sub,
        )
        self.assertIn('api:\n  listen: ""', yaml_text)
        self.assertIn('rtmp:\n  listen: ""', yaml_text)
        self.assertIn('webrtc:\n  listen: ""', yaml_text)
        self.assertIn('rtsp:\n  listen: "127.0.0.1:18554"', yaml_text)
        self.assertIn(raw_sub, yaml_text)

    def test_spawns_on_demand_no_argv_secrets_0600_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tapo-go2rtc-test-") as td:
            tmp_path = Path(td)
            fake_bin = tmp_path / "fake_go2rtc.py"
            fake_bin.write_text(
                "#!/usr/bin/env python3\n"
                "import re, signal, socket, sys\n"
                "cfg_path = sys.argv[sys.argv.index('-config') + 1]\n"
                "txt = open(cfg_path, encoding='utf-8').read()\n"
                "m = re.search(r'127\\.0\\.0\\.1:(\\d+)', txt)\n"
                "port = int(m.group(1))\n"
                "srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
                "srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
                "srv.bind(('127.0.0.1', port))\n"
                "srv.listen(5)\n"
                "running = True\n"
                "def _stop(*_a):\n"
                "    global running\n"
                "    running = False\n"
                "signal.signal(signal.SIGTERM, _stop)\n"
                "srv.settimeout(0.1)\n"
                "while running:\n"
                "    try:\n"
                "        conn, _ = srv.accept()\n"
                "        conn.close()\n"
                "    except socket.timeout:\n"
                "        pass\n"
                "srv.close()\n",
                encoding="utf-8",
            )
            os.chmod(fake_bin, 0o700)

            runtime_dir_test = tmp_path / "run"
            secret_pw = "Ultra$ecretC460Pass!"
            store = MemoryCredentialStore()
            store.set_password("c460-yard", secret_pw, account_type=ACCOUNT_C460_CLOUD)

            cfg = CameraConfig(
                camera_id="c460-yard",
                name="Tapo C460 KIT",
                kind=CameraKind.C460_BATTERY,
                host="192.168.1.160",
                c460_adapter="go2rtc",
                c460_subtype=1,
                username="owner@example.com",
            )
            adapter = C460Go2RtcAdapter(
                cfg,
                credential_store=store,
                go2rtc_binary=str(fake_bin),
                startup_timeout_s=5.0,
                runtime_base_dir=runtime_dir_test,
            )
            # Never spawns on init.
            self.assertEqual(adapter.get_state(), CameraState.SLEEPING)
            self.assertIsNone(adapter.active_config_path)

            async def _run() -> None:
                # SUB -> subtype=1 default.
                ep = await adapter.open_stream(StreamQuality.SUB)
                self.assertEqual(adapter.get_state(), CameraState.LIVE)
                self.assertTrue(ep.uri.startswith("rtsp://127.0.0.1:"))
                self.assertTrue(ep.uri.endswith("/c460"))
                self.assertIn("subtype=1", ep.label)

                # Verify ZERO secrets on argv.
                joined_argv = " ".join(adapter.last_argv)
                self.assertNotIn(secret_pw, joined_argv)
                self.assertNotIn(quote(secret_pw, safe=""), joined_argv)
                self.assertNotIn("tapo://", joined_argv)

                # Verify 0600 permissions on runtime config file.
                cfg_path = adapter.active_config_path
                self.assertIsNotNone(cfg_path)
                assert cfg_path is not None
                self.assertTrue(cfg_path.exists())
                mode = stat.S_IMODE(os.lstat(cfg_path).st_mode)
                self.assertEqual(mode, 0o600)
                cfg_text = cfg_path.read_text(encoding="utf-8")
                self.assertIn('api:\n  listen: ""', cfg_text)
                self.assertIn("subtype=1", cfg_text)

                # MAIN -> subtype=0 option (replaces prior process & cleans old config).
                main_ep = await adapter.open_stream(StreamQuality.MAIN)
                self.assertIn("subtype=0", main_ep.label)
                self.assertFalse(cfg_path.exists())
                main_cfg_path = adapter.active_config_path
                self.assertIsNotNone(main_cfg_path)
                assert main_cfg_path is not None
                self.assertIn("subtype=0", main_cfg_path.read_text(encoding="utf-8"))

                # Close terminates process group AND unlinks 0600 runtime config.
                await adapter.close_stream()
                self.assertEqual(adapter.get_state(), CameraState.SLEEPING)
                self.assertFalse(main_cfg_path.exists())

            asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. C460PyTapoAdapter & Telemetry Extraction
# ---------------------------------------------------------------------------


class TestC460PyTapoAdapter(unittest.TestCase):
    def test_telemetry_extraction_and_graceful_missing_dep(self) -> None:
        tel = _extract_telemetry_from_info(
            {"basic_info": {"battery_percentage": "88", "is_charging": True}},
            captured_at=1234.5,
        )
        self.assertEqual(tel.battery_percent, 88)
        self.assertIs(tel.solar_charging, True)
        self.assertEqual(tel.captured_at, 1234.5)

        cfg = CameraConfig(
            camera_id="c460-py",
            name="Tapo C460",
            kind=CameraKind.C460_BATTERY,
            host="192.168.1.160",
        )
        adapter = C460PyTapoAdapter(cfg, password="secret")
        self.assertEqual(adapter.get_state(), CameraState.SLEEPING)

        with patch.dict(sys.modules, {"pytapo": None}):
            with self.assertRaises(PyTapoUnavailableError):
                asyncio.run(adapter.open_stream(StreamQuality.SUB))
        self.assertEqual(adapter.get_state(), CameraState.ERROR)


# ---------------------------------------------------------------------------
# 5. ONVIF WS-Discovery XML Tests
# ---------------------------------------------------------------------------


class TestDiscovery(unittest.TestCase):
    def test_ws_discovery_probe_and_response_parser(self) -> None:
        probe = build_ws_discovery_probe(message_id="test-1234")
        self.assertIn(b"NetworkVideoTransmitter", probe)
        self.assertIn(b"uuid:test-1234", probe)

        response = b"""<?xml version="1.0" encoding="UTF-8"?>
        <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
                    xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery">
          <s:Body>
            <d:ProbeMatches>
              <d:ProbeMatch>
                <d:Scopes>onvif://www.onvif.org/name/Tapo_C210 onvif://www.onvif.org/hardware/C210</d:Scopes>
                <d:XAddrs>http://192.168.1.77:2020/onvif/device_service</d:XAddrs>
              </d:ProbeMatch>
            </d:ProbeMatches>
          </s:Body>
        </s:Envelope>"""
        cams = parse_ws_discovery_response(response, "192.168.1.77")
        self.assertEqual(len(cams), 1)
        self.assertEqual(cams[0].host, "192.168.1.77")
        self.assertEqual(cams[0].onvif_port, 2020)
        self.assertTrue(cams[0].is_tapo)
        self.assertEqual(cams[0].hardware, "C210")
        self.assertIn("Tapo C210", cams[0].name)


# ---------------------------------------------------------------------------
# 6. Phase 0 Probe CLI (--help, --dry-run, SIGKILL check, Dropbox guard)
# ---------------------------------------------------------------------------


class TestTapoProbeCLI(unittest.TestCase):
    def test_probe_cli_help_and_dry_run_with_sigkill_recovery(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        probe_script = repo_root / "tools" / "tapo_probe.py"

        help_proc = subprocess.run(
            [sys.executable, str(probe_script), "--help"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("Phase 0", help_proc.stdout)
        self.assertIn("--wan-blocked", help_proc.stdout)
        self.assertIn("--dry-run", help_proc.stdout)
        # Must NEVER expose a --password CLI flag.
        self.assertNotIn("--password ", help_proc.stdout)

        with tempfile.TemporaryDirectory(prefix="tapo-probe-test-") as td:
            md_out = Path(td) / "probe-report.md"
            json_out = Path(td) / "probe-report.json"
            rc = tapo_probe.main(
                [
                    "--dry-run",
                    "--wan-blocked",
                    "--test-sigkill-recovery",
                    "--report-md",
                    str(md_out),
                    "--report-json",
                    str(json_out),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(md_out.exists())
            self.assertTrue(json_out.exists())

            md_text = md_out.read_text(encoding="utf-8")
            self.assertIn("Phase 0 Home-LAN Hardware Probe Report", md_text)
            self.assertIn("WAN-Blocked LAN-Only Test:** `YES`", md_text)
            self.assertIn("WAN-Blocked LAN-Only Verification Checklist", md_text)

            parsed: dict[str, Any] = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertTrue(parsed["dry_run"])
            self.assertTrue(parsed["wan_blocked_mode"])
            self.assertIn("gstreamer_available", parsed["environment"])
            sigkill = parsed["c460"]["capability_4_clean_release_and_recovery"]["sigkill_recovery"]
            self.assertEqual(sigkill["status"], "pass")
            self.assertTrue(sigkill["orphan_reaped_on_sigkill"])

    def test_probe_refuses_dropbox_report_path(self) -> None:
        dropbox_target = Path("/home/user/Dropbox/tapo-probe-report.md")
        with self.assertRaisesRegex(ValueError, "Dropbox"):
            tapo_probe.main(["--dry-run", "--report-md", str(dropbox_target)])

    def test_probe_report_secret_redaction(self) -> None:
        secret = "MyHomeLan#Secret99"
        report = tapo_probe.ProbeReport(
            generated_at_utc="2026-12-15T00:00:00Z",
            hostname="fedora-test",
            python_version="3.15.2",
            dry_run=False,
            wan_blocked_mode=False,
            notes=[f"Error talking to rtsp://admin:{secret}@192.168.1.50:554/stream1"],
        )
        rendered = redact_secrets(tapo_probe.render_markdown_report(report), [secret])
        self.assertNotIn(secret, rendered)
        self.assertIn("rtsp://***:***@192.168.1.50:554/stream1", rendered)

    def test_probe_keyring_camera_ids_match_platform_config(self) -> None:
        self.assertEqual(tapo_probe.DEFAULT_C210_CAMERA_ID, "c210_indoor")
        self.assertEqual(tapo_probe.DEFAULT_C460_CAMERA_ID, "c460_outdoor")

        store = MemoryCredentialStore()
        store.set_password("c210_indoor", "c210-pw", account_type=ACCOUNT_C210_CAMERA)
        store.set_password("c460_outdoor", "c460-pw", account_type=ACCOUNT_C460_CLOUD)

        self.assertEqual(
            tapo_probe._resolve_password(
                camera_id=tapo_probe.DEFAULT_C210_CAMERA_ID,
                account_type=ACCOUNT_C210_CAMERA,
                label="C210",
                use_keyring=True,
                prompt_passwords=False,
                fallback_ids=("tapo-c210",),
                credential_store=store,
            ),
            "c210-pw",
        )
        self.assertEqual(
            tapo_probe._resolve_password(
                camera_id=tapo_probe.DEFAULT_C460_CAMERA_ID,
                account_type=ACCOUNT_C460_CLOUD,
                label="C460",
                use_keyring=True,
                prompt_passwords=False,
                fallback_ids=("tapo-c460",),
                credential_store=store,
            ),
            "c460-pw",
        )

        # Legacy ID fallback still works if only old key exists.
        legacy_store = MemoryCredentialStore()
        legacy_store.set_password("tapo-c460", "legacy-pw", account_type=ACCOUNT_C460_CLOUD)
        self.assertEqual(
            tapo_probe._resolve_password(
                camera_id=tapo_probe.DEFAULT_C460_CAMERA_ID,
                account_type=ACCOUNT_C460_CLOUD,
                label="C460",
                use_keyring=True,
                prompt_passwords=False,
                fallback_ids=("tapo-c460",),
                credential_store=legacy_store,
            ),
            "legacy-pw",
        )


if __name__ == "__main__":
    unittest.main()

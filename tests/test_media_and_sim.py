"""Tests for GstCameraPlayer and deterministic Tapo C210/C460 mock sources."""

from __future__ import annotations

import asyncio
import threading
import time
import unittest

import gi

gi.require_version("GLib", "2.0")
gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

from tapo_viewer.contracts import (  # noqa: E402
    CameraKind,
    CameraState,
    PlaybackMetrics,
    StreamEndpoint,
    StreamQuality,
)
from tapo_viewer.media import (  # noqa: E402
    GstCameraPlayer,
    LocalMockRtspServer,
    MockAuthError,
    MockC210ControlAdapter,
    MockC210StreamAdapter,
    MockC460Scenario,
    MockC460StreamAdapter,
    MockCameraError,
    MockEncryptedStreamError,
    MockTeardownError,
    has_rtsp_server_support,
    redact_uri,
    validate_mock_pipeline,
)


def _wait_for(predicate, timeout_s: float = 5.0, pump_glib: bool = False) -> bool:
    deadline = time.monotonic() + timeout_s
    ctx = GLib.MainContext.default() if pump_glib else None
    while time.monotonic() < deadline:
        if ctx is not None:
            while ctx.pending():
                ctx.iteration(False)
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


class TestPipelineValidationAndSecurity(unittest.TestCase):
    def test_validate_mock_pipeline_accepts_safe_pipeline(self) -> None:
        desc = (
            "videotestsrc is-live=true pattern=ball ! "
            "video/x-raw,format=I420,width=640,height=360,framerate=15/1 ! "
            'clockoverlay ! textoverlay text="SAFE HUD"'
        )
        validate_mock_pipeline(desc)

    def test_validate_mock_pipeline_rejects_unsafe_elements(self) -> None:
        unsafe_cases = [
            "",
            "filesrc location=/etc/passwd ! fakesink",
            "videotestsrc ! filesink location=/tmp/out.raw",
            "rtspsrc location=rtsp://127.0.0.1/stream1 ! fakesink",
            "souphttpsrc location=http://example.com ! fakesink",
            "videotestsrc ; rm -rf /",
            "videotestsrc `whoami`",
        ]
        for bad in unsafe_cases:
            with self.assertRaises(ValueError, msg=f"Should reject: {bad!r}"):
                validate_mock_pipeline(bad)

    def test_redact_uri_masks_credentials(self) -> None:
        raw = "rtsp://admin:SuperSecret!99@192.168.1.50:554/stream1"
        redacted = redact_uri(raw)
        self.assertNotIn("SuperSecret!99", redacted)
        self.assertEqual(redacted, "rtsp://admin:***@192.168.1.50:554/stream1")

    def test_c460_never_allows_auto_reconnect(self) -> None:
        player = GstCameraPlayer(
            camera_kind=CameraKind.C460_BATTERY,
            auto_reconnect=True,
            force_headless=True,
            dispatch_on_main_loop=False,
        )
        try:
            self.assertFalse(player.auto_reconnect)
        finally:
            player.dispose()

    def test_importing_media_does_not_initialize_gtk(self) -> None:
        import os
        import subprocess
        import sys

        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(
            p for p in [os.path.join(os.path.dirname(__file__), "..", "src"), env.get("PYTHONPATH", "")] if p
        )
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, tapo_viewer.media; "
                "assert 'gi.repository.Gtk' not in sys.modules, 'Gtk imported prematurely'",
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)


class TestGstCameraPlayerSynthetic(unittest.TestCase):
    def test_play_metrics_memory_capture_switch_and_clean_stop(self) -> None:
        states: list[CameraState] = []
        first_frames: list[PlaybackMetrics] = []
        metrics_updates: list[PlaybackMetrics] = []
        errors: list[str] = []

        player = GstCameraPlayer(
            camera_kind=CameraKind.C210_WIRED,
            force_headless=True,
            dispatch_on_main_loop=False,
            on_state_change=states.append,
            on_first_frame=first_frames.append,
            on_metrics_update=metrics_updates.append,
            on_error=errors.append,
        )
        adapter = MockC210StreamAdapter(fps=15)

        try:
            self.assertTrue(player.muted)
            self.assertTrue(player.is_headless)
            self.assertIsNone(player.paintable)
            self.assertEqual(player.get_gst_state(), Gst.State.NULL)

            sub_ep = asyncio.run(adapter.open_stream(StreamQuality.SUB))
            player.play(sub_ep)

            self.assertTrue(
                _wait_for(lambda: len(first_frames) >= 1, timeout_s=5.0),
                "Timed out waiting for first frame on SUB stream",
            )
            self.assertEqual(errors, [])
            self.assertEqual(player.state, CameraState.LIVE)
            self.assertIn(CameraState.CONNECTING, states)
            self.assertIn(CameraState.LIVE, states)
            self.assertEqual(player.get_gst_state(Gst.SECOND), Gst.State.PLAYING)

            metrics = player.get_metrics()
            self.assertEqual(metrics.decoder_element, "videotestsrc")
            self.assertEqual(metrics.memory_caps, "memory:SystemMemory")
            self.assertEqual(metrics.resolution, "640x360")
            self.assertAlmostEqual(metrics.fps, 15.0, places=1)
            self.assertIsNotNone(metrics.time_to_first_frame_ms)
            self.assertGreater(metrics.time_to_first_frame_ms or 0.0, 0.0)
            self.assertGreaterEqual(len(metrics_updates), 1)

            # In-memory PNG & Gdk.Texture capture (no files written to disk)
            png_bytes = player.capture_frame_png_bytes()
            self.assertIsNotNone(png_bytes)
            assert png_bytes is not None
            self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertGreater(len(png_bytes), 200)

            texture = player.capture_paintable_texture()
            self.assertIsNotNone(texture)
            assert texture is not None
            self.assertEqual(texture.get_width(), 640)
            self.assertEqual(texture.get_height(), 360)

            # Mute defaults to True and toggles cleanly
            self.assertTrue(player.muted)
            self.assertFalse(player.toggle_mute())
            self.assertFalse(player.muted)
            player.set_muted(True)
            self.assertTrue(player.muted)

            # Smooth switch from SUB (640x360) -> MAIN (1920x1080)
            first_frames.clear()
            main_ep = asyncio.run(adapter.open_stream(StreamQuality.MAIN))
            player.switch_endpoint(main_ep)
            self.assertTrue(
                _wait_for(lambda: len(first_frames) >= 1, timeout_s=5.0),
                "Timed out waiting for first frame after switch to MAIN",
            )
            self.assertEqual(errors, [])
            main_metrics = player.get_metrics()
            self.assertEqual(main_metrics.resolution, "1920x1080")
            self.assertEqual(main_metrics.decoder_element, "videotestsrc")
            self.assertTrue(player.muted)

            # Clean stop -> Gst.State.NULL and no cached sample retained
            player.stop()
            self.assertEqual(player.get_gst_state(), Gst.State.NULL)
            self.assertEqual(player.state, CameraState.SLEEPING)
            self.assertIsNone(player.capture_frame_png_bytes())
        finally:
            player.dispose()

    def test_glib_main_loop_dispatch(self) -> None:
        first_frame_event = threading.Event()
        player = GstCameraPlayer(
            camera_kind=CameraKind.C210_WIRED,
            force_headless=True,
            dispatch_on_main_loop=True,
            on_first_frame=lambda _m: first_frame_event.set(),
        )
        adapter = MockC210StreamAdapter(fps=15)
        try:
            ep = asyncio.run(adapter.open_stream(StreamQuality.SUB))
            player.play(ep)
            self.assertTrue(
                _wait_for(first_frame_event.is_set, timeout_s=5.0, pump_glib=True),
                "Expected GLib.idle_add callback for on_first_frame",
            )
        finally:
            player.dispose()

    def test_wired_reconnect_on_eos_vs_c460_no_reconnect(self) -> None:
        # Short synthetic stream (5 buffers -> EOS quickly)
        short_ep = StreamEndpoint(
            uri=(
                "videotestsrc is-live=true num-buffers=5 pattern=ball ! "
                "video/x-raw,format=I420,width=320,height=180,framerate=30/1"
            ),
            is_gst_pipeline=True,
            quality=StreamQuality.SUB,
            label="short-eos-test",
            redacted_uri="mock://short-eos",
        )

        # 1) C460 battery camera must NEVER reconnect on EOS
        c460_states: list[CameraState] = []
        c460_errors: list[str] = []
        c460_player = GstCameraPlayer(
            camera_kind=CameraKind.C460_BATTERY,
            auto_reconnect=True,  # must be overridden to False
            force_headless=True,
            dispatch_on_main_loop=False,
            on_state_change=c460_states.append,
            on_error=c460_errors.append,
        )
        try:
            c460_player.play(short_ep)
            self.assertTrue(
                _wait_for(lambda: CameraState.LIVE in c460_states, timeout_s=5.0),
                f"Expected C460 LIVE before EOS, got {c460_states}",
            )
            self.assertTrue(
                _wait_for(lambda: c460_player.state == CameraState.ERROR, timeout_s=5.0),
                f"Expected C460 ERROR after EOS, got {c460_states}",
            )
            self.assertNotIn(CameraState.RECONNECTING, c460_states)
            self.assertGreaterEqual(len(c460_errors), 1)
        finally:
            c460_player.dispose()

        # 2) C210 wired camera enters RECONNECTING with bounded backoff and recovers
        c210_states: list[CameraState] = []
        c210_player = GstCameraPlayer(
            camera_kind=CameraKind.C210_WIRED,
            auto_reconnect=True,
            max_reconnect_attempts=2,
            backoff_base_s=0.1,
            backoff_max_s=0.2,
            force_headless=True,
            dispatch_on_main_loop=False,
            on_state_change=c210_states.append,
        )
        try:
            c210_player.play(short_ep)
            self.assertTrue(
                _wait_for(lambda: CameraState.LIVE in c210_states, timeout_s=5.0),
                f"Expected C210 LIVE before EOS, got {c210_states}",
            )
            self.assertTrue(
                _wait_for(
                    lambda: CameraState.RECONNECTING in c210_states, timeout_s=5.0
                ),
                f"Expected C210 RECONNECTING state, got {c210_states}",
            )
        finally:
            c210_player.dispose()

    def test_rapid_switch_and_stop_no_deadlock_stress(self) -> None:
        """Regression test for AB-BA deadlock between set_state(NULL) and pad probes."""
        adapter = MockC210StreamAdapter(fps=60)
        sub_ep = asyncio.run(adapter.open_stream(StreamQuality.SUB))
        main_ep = asyncio.run(adapter.open_stream(StreamQuality.MAIN))

        player = GstCameraPlayer(
            camera_kind=CameraKind.C210_WIRED,
            force_headless=True,
            dispatch_on_main_loop=False,
        )
        try:
            for i in range(15):
                ep = sub_ep if i % 2 == 0 else main_ep
                player.switch_endpoint(ep)
                _wait_for(lambda: player.state == CameraState.LIVE, timeout_s=2.0)
                _ = player.get_metrics()
                if i % 3 == 0:
                    player.stop()
                    self.assertEqual(player.get_gst_state(), Gst.State.NULL)
            player.stop()
            self.assertEqual(player.get_gst_state(), Gst.State.NULL)
        finally:
            player.dispose()


class TestMockC210ControlAndPtz(unittest.TestCase):
    def test_presets_ptz_live_crop_and_privacy_mode(self) -> None:
        stream = MockC210StreamAdapter(fps=15)
        player = GstCameraPlayer(
            camera_kind=CameraKind.C210_WIRED,
            force_headless=True,
            dispatch_on_main_loop=False,
        )
        ptz_events: list[tuple[float, float, str | None]] = []
        privacy_events: list[bool] = []

        def on_ptz(pan: float, tilt: float, label: str | None) -> None:
            ptz_events.append((pan, tilt, label))
            player.update_mock_ptz(pan, tilt, label=label)

        ctrl = MockC210ControlAdapter(
            stream_adapter=stream,
            on_ptz_change=on_ptz,
            on_privacy_change=privacy_events.append,
        )

        try:
            presets = asyncio.run(ctrl.list_presets())
            self.assertEqual(len(presets), 3)
            self.assertEqual(presets[0], ("1", "Living Room"))

            ep = asyncio.run(stream.open_stream(StreamQuality.SUB))
            player.play(ep)
            self.assertTrue(
                _wait_for(lambda: player.state == CameraState.LIVE, timeout_s=5.0)
            )

            # Pan/tilt moves update coordinates and live videocrop
            asyncio.run(ctrl.move_ptz(1.0, 0.5, duration_s=0.5))
            self.assertGreater(ctrl.pan, 0.0)
            self.assertGreater(ctrl.tilt, 0.0)
            self.assertEqual(stream.pan, ctrl.pan)
            self.assertEqual(stream.tilt, ctrl.tilt)
            self.assertGreaterEqual(len(ptz_events), 1)
            self.assertTrue(player.update_mock_ptz(ctrl.pan, ctrl.tilt))

            # Goto preset updates coordinates & active preset
            asyncio.run(ctrl.goto_preset("2"))
            self.assertEqual(ctrl.active_preset, "2")
            self.assertAlmostEqual(ctrl.pan, -0.75)
            self.assertAlmostEqual(ctrl.tilt, 0.25)

            with self.assertRaises(KeyError):
                asyncio.run(ctrl.goto_preset("999"))

            # Privacy mode blocks streaming & PTZ and updates adapter state
            self.assertFalse(asyncio.run(ctrl.get_privacy_mode()))
            self.assertTrue(asyncio.run(ctrl.set_privacy_mode(True)))
            self.assertEqual(stream.get_state(), CameraState.PRIVACY)
            self.assertEqual(privacy_events, [True])

            with self.assertRaises(MockCameraError):
                asyncio.run(stream.open_stream(StreamQuality.SUB))
            with self.assertRaises(MockCameraError):
                asyncio.run(ctrl.move_ptz(0.5, 0.0))

            # Disable privacy mode restores normal operation
            self.assertFalse(asyncio.run(ctrl.set_privacy_mode(False)))
            self.assertEqual(stream.get_state(), CameraState.SLEEPING)
            ep2 = asyncio.run(stream.open_stream(StreamQuality.SUB))
            self.assertTrue(ep2.is_gst_pipeline)
        finally:
            player.dispose()


class TestMockC460SimulatorScenarios(unittest.TestCase):
    def test_scenario_cli_aliases(self) -> None:
        self.assertEqual(MockC460Scenario.from_cli("normal"), MockC460Scenario.NORMAL)
        self.assertEqual(
            MockC460Scenario.from_cli("zero_byte"), MockC460Scenario.ZERO_BYTE_ENCRYPTED
        )
        self.assertEqual(
            MockC460Scenario.from_cli("stall"), MockC460Scenario.MID_STREAM_STALL
        )
        self.assertEqual(
            MockC460Scenario.from_cli("delayed_wake"), MockC460Scenario.DELAYED_WAKE
        )
        self.assertEqual(
            MockC460Scenario.from_cli("auth_failure"), MockC460Scenario.AUTH_FAILURE
        )
        with self.assertRaises(ValueError):
            MockC460Scenario.from_cli("nonexistent_mode")

    def test_normal_wake_session_telemetry_and_clean_teardown(self) -> None:
        fake_now = 1700000123.0
        sim = MockC460StreamAdapter(
            scenario=MockC460Scenario.NORMAL,
            wake_delay_s=0.05,
            battery_percent=94,
            solar_charging=True,
            clock=lambda: fake_now,
        )
        # Before wake: sleeping, zero wakes, zero telemetry
        self.assertEqual(sim.get_state(), CameraState.SLEEPING)
        self.assertEqual(sim.wake_count, 0)
        self.assertEqual(sim.active_session_count, 0)
        self.assertEqual(sim.clean_teardown_count, 0)
        self.assertIsNone(sim.get_last_telemetry())

        ep = asyncio.run(sim.open_stream(StreamQuality.SUB))
        self.assertTrue(ep.is_gst_pipeline)
        self.assertEqual(sim.get_state(), CameraState.LIVE)
        self.assertEqual(sim.wake_count, 1)
        self.assertEqual(sim.active_session_count, 1)

        tel = sim.get_last_telemetry()
        self.assertIsNotNone(tel)
        assert tel is not None
        self.assertEqual(tel.battery_percent, 94)
        self.assertTrue(tel.solar_charging)
        self.assertEqual(tel.captured_at, fake_now)

        # Play the 720p outdoor stream through GstCameraPlayer
        player = GstCameraPlayer(
            camera_kind=CameraKind.C460_BATTERY,
            force_headless=True,
            dispatch_on_main_loop=False,
        )
        try:
            player.play(ep)
            self.assertTrue(
                _wait_for(lambda: player.state == CameraState.LIVE, timeout_s=5.0)
            )
            self.assertEqual(player.get_metrics().resolution, "1280x720")
            player.stop()
        finally:
            player.dispose()

        asyncio.run(sim.close_stream())
        self.assertEqual(sim.get_state(), CameraState.SLEEPING)
        self.assertEqual(sim.active_session_count, 0)
        self.assertEqual(sim.clean_teardown_count, 1)

    def test_delayed_wake_scenario(self) -> None:
        sim = MockC460StreamAdapter(
            scenario=MockC460Scenario.DELAYED_WAKE,
            wake_delay_s=0.02,
            delayed_wake_s=0.18,
        )
        t0 = time.monotonic()
        ep = asyncio.run(sim.open_stream(StreamQuality.MAIN))
        elapsed = time.monotonic() - t0
        self.assertGreaterEqual(elapsed, 0.15)
        self.assertEqual(ep.quality, StreamQuality.MAIN)
        self.assertEqual(sim.wake_count, 1)
        self.assertEqual(sim.active_session_count, 1)
        asyncio.run(sim.close_stream())
        self.assertEqual(sim.clean_teardown_count, 1)

    def test_auth_failure_scenario(self) -> None:
        sim = MockC460StreamAdapter(
            scenario=MockC460Scenario.AUTH_FAILURE,
            wake_delay_s=0.02,
        )
        with self.assertRaises(MockAuthError):
            asyncio.run(sim.open_stream(StreamQuality.SUB))
        self.assertEqual(sim.get_state(), CameraState.ERROR)
        self.assertEqual(sim.wake_count, 1)
        self.assertEqual(sim.active_session_count, 0)
        self.assertIsNone(sim.get_last_telemetry())

    def test_zero_byte_encrypted_scenario(self) -> None:
        sim = MockC460StreamAdapter(
            scenario=MockC460Scenario.ZERO_BYTE_ENCRYPTED,
            wake_delay_s=0.02,
        )
        with self.assertRaises(MockEncryptedStreamError) as ctx:
            asyncio.run(sim.open_stream(StreamQuality.MAIN))
        self.assertTrue(ctx.exception.x_if_encrypt)
        self.assertIn("X-If-Encrypt: 1", str(ctx.exception))
        self.assertEqual(sim.get_state(), CameraState.ERROR)
        self.assertEqual(sim.active_session_count, 0)
        self.assertIsNone(sim.get_last_telemetry())

    def test_mid_stream_stall_scenario(self) -> None:
        sim = MockC460StreamAdapter(
            scenario=MockC460Scenario.MID_STREAM_STALL,
            wake_delay_s=0.02,
            stall_after_s=0.25,
            fps=20,
        )
        ep = asyncio.run(sim.open_stream(StreamQuality.SUB))
        states: list[CameraState] = []
        errors: list[str] = []
        player = GstCameraPlayer(
            camera_kind=CameraKind.C460_BATTERY,
            force_headless=True,
            dispatch_on_main_loop=False,
            on_state_change=states.append,
            on_error=errors.append,
        )
        try:
            player.play(ep)
            self.assertTrue(
                _wait_for(lambda: CameraState.LIVE in states, timeout_s=5.0),
                "Expected MID_STREAM_STALL to render initial frames first",
            )
            self.assertTrue(
                _wait_for(lambda: player.state == CameraState.ERROR, timeout_s=5.0),
                f"Expected stall/EOS -> ERROR without reconnect, got {states}",
            )
            self.assertNotIn(CameraState.RECONNECTING, states)
            self.assertGreaterEqual(len(errors), 1)
        finally:
            player.dispose()
            asyncio.run(sim.close_stream())
            self.assertEqual(sim.active_session_count, 0)

    def test_cancel_during_wake_scenario(self) -> None:
        async def _run() -> None:
            sim = MockC460StreamAdapter(
                scenario=MockC460Scenario.CANCEL_DURING_WAKE,
                wake_delay_s=0.05,
                delayed_wake_s=10.0,
            )
            task = asyncio.create_task(sim.open_stream(StreamQuality.SUB))
            await asyncio.sleep(0.05)
            self.assertEqual(sim.get_state(), CameraState.WAKING)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(sim.get_state(), CameraState.SLEEPING)
            self.assertEqual(sim.wake_count, 1)
            self.assertEqual(sim.active_session_count, 0)
            self.assertEqual(sim.clean_teardown_count, 1)
            self.assertIsNone(sim.get_last_telemetry())

        asyncio.run(_run())

    def test_failed_teardown_scenario(self) -> None:
        sim = MockC460StreamAdapter(
            scenario=MockC460Scenario.FAILED_TEARDOWN,
            wake_delay_s=0.02,
        )
        asyncio.run(sim.open_stream(StreamQuality.SUB))
        self.assertEqual(sim.active_session_count, 1)
        with self.assertRaises(MockTeardownError):
            asyncio.run(sim.close_stream())
        self.assertEqual(sim.get_state(), CameraState.ERROR)
        self.assertEqual(sim.active_session_count, 0)
        self.assertEqual(sim.clean_teardown_count, 0)
        self.assertEqual(sim.failed_teardown_count, 1)

    def test_rtsp_server_helper_graceful_fallback(self) -> None:
        supported = has_rtsp_server_support()
        self.assertIsInstance(supported, bool)
        if not supported:
            with self.assertRaises(RuntimeError):
                LocalMockRtspServer()


if __name__ == "__main__":
    unittest.main()

"""Independent End-to-End Verification Suite for Fedora 45 Tapo Viewer.

Validates full cross-layer integration across:
- tapo_viewer.platform (paths, config, keyring, suspend, process)
- tapo_viewer.adapters (C210 direct RTSP, C460 session guard, go2rtc hardening)
- tapo_viewer.media (GstCameraPlayer, deterministic C210/C460 mock simulator)
- tapo_viewer.ui (TapoViewerWindow, C210/C460 cards, FocusView, Preferences)
- tools.tapo_probe (Phase 0 hardware probe CLI & secret redaction)
"""

from __future__ import annotations

import asyncio
import atexit
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def _has_usable_display() -> bool:
    if os.environ.get("GDK_BACKEND") == "broadway" and os.environ.get("BROADWAY_DISPLAY"):
        return True
    if os.environ.get("DISPLAY"):
        return True
    wl = os.environ.get("WAYLAND_DISPLAY", "")
    rt = os.environ.get("XDG_RUNTIME_DIR", "")
    if wl and rt and Path(rt, wl).exists():
        return True
    return False


_E2E_BROADWAY_PROC: subprocess.Popen[bytes] | None = None
_E2E_BROADWAY_TMP: tempfile.TemporaryDirectory[str] | None = None


def _bootstrap_display_if_needed() -> None:
    """Start an ephemeral gtk4-broadwayd when headless so GTK4 E2E tests always run."""
    global _E2E_BROADWAY_PROC, _E2E_BROADWAY_TMP
    if _has_usable_display():
        return
    import shutil

    if not shutil.which("gtk4-broadwayd"):
        return
    tmp = tempfile.TemporaryDirectory(prefix="tapo_e2e_broadway_")
    os.chmod(tmp.name, 0o700)
    display_num = f":{(os.getpid() % 35) + 50}"
    os.environ["XDG_RUNTIME_DIR"] = tmp.name
    os.environ["GDK_BACKEND"] = "broadway"
    os.environ["BROADWAY_DISPLAY"] = display_num
    proc = subprocess.Popen(
        ["gtk4-broadwayd", display_num],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=os.environ.copy(),
    )
    _E2E_BROADWAY_PROC = proc
    _E2E_BROADWAY_TMP = tmp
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


_bootstrap_display_if_needed()

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gst", "1.0")

from gi.repository import Adw, Gdk, GLib, Gst, Gtk  # noqa: E402

from tapo_viewer.adapters.c210_rtsp import C210RtspAdapter  # noqa: E402
from tapo_viewer.adapters.c460_go2rtc import (  # noqa: E402
    C460Go2RtcAdapter,
    build_go2rtc_tapo_source,
    render_go2rtc_config,
)
from tapo_viewer.adapters.c460_session import C460SessionGuard  # noqa: E402
from tapo_viewer.contracts import (  # noqa: E402
    CameraConfig,
    CameraKind,
    CameraState,
    StreamQuality,
)
from tapo_viewer.media.mock_sources import (  # noqa: E402
    MockC460Scenario,
    MockC460StreamAdapter,
)
from tapo_viewer.media.player import GstCameraPlayer  # noqa: E402
from tapo_viewer.platform.config import AppConfig, load_config, save_config  # noqa: E402
from tapo_viewer.platform.keyring import (  # noqa: E402
    ACCOUNT_C210_CAMERA,
    ACCOUNT_C460_CLOUD,
    MemoryCredentialStore,
    redact_secrets,
)
from tapo_viewer.platform.paths import assert_not_in_dropbox  # noqa: E402
from tapo_viewer.platform.process import (  # noqa: E402
    ManagedSubprocess,
    write_private_runtime_file,
)
from tapo_viewer.ui.window import TapoViewerWindow  # noqa: E402
from tools import tapo_probe  # noqa: E402


def _pump_glib(timeout_s: float = 0.5, condition=None) -> bool:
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


def _is_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat_file = Path(f"/proc/{pid}/stat")
    if stat_file.exists():
        try:
            text = stat_file.read_text(encoding="utf-8", errors="ignore")
            rparen = text.rfind(")")
            if rparen != -1 and text[rparen + 2 : rparen + 3] == "Z":
                return False
        except OSError:
            return False
    return True


def _ensure_gtk_ready() -> bool:
    if not Gtk.is_initialized():
        if not Gtk.init_check():
            return False
    if Gdk.Display.get_default() is None:
        return False
    Adw.init()
    return True


class TestE2EStaticHygieneAndContracts(unittest.TestCase):
    """Verify repository Dropbox hygiene, architecture contracts, and secret redaction."""

    def test_dropbox_repo_has_zero_forbidden_artifacts(self) -> None:
        forbidden_dirs = {".venv", "venv", "env"}
        forbidden_suffixes = {".log", ".png", ".jpg", ".jpeg", ".secret", ".env"}
        forbidden_names = {"config.toml", "tapo-probe-report.md", "tapo-probe-report.json"}

        allowed_doc_screenshots_dir = (_REPO_ROOT / "docs" / "screenshots").resolve()

        for root, dirs, files in os.walk(_REPO_ROOT):
            # Ignore git metadata & Python bytecode dirs
            dirs[:] = [d for d in dirs if d not in {".git", "__pycache__", ".pytest_cache"}]
            for d in dirs:
                self.assertNotIn(
                    d,
                    forbidden_dirs,
                    f"Forbidden virtualenv directory found inside Dropbox repo: {Path(root) / d}",
                )
            for fname in files:
                fpath = Path(root) / fname
                self.assertNotIn(
                    fname,
                    forbidden_names,
                    f"Forbidden runtime/report file found inside Dropbox repo: {fpath}",
                )
                # Explicit allowlist: synthetic *-mock.png README screenshots only
                if (
                    fpath.parent.resolve() == allowed_doc_screenshots_dir
                    and fname.endswith("-mock.png")
                ):
                    continue
                self.assertNotIn(
                    fpath.suffix.lower(),
                    forbidden_suffixes,
                    f"Forbidden runtime/snapshot/log file found inside Dropbox repo: {fpath}",
                )
                if fname.startswith("go2rtc") and fpath.suffix.lower() in {".yaml", ".yml"}:
                    self.fail(f"Forbidden ephemeral go2rtc config found inside Dropbox: {fpath}")

    def test_no_sleep_now_label_anywhere_in_source(self) -> None:
        for py_file in (_SRC_DIR).rglob("*.py"):
            content = py_file.read_text(encoding="utf-8")
            self.assertNotIn(
                '"Sleep Now"',
                content,
                f"Honest UX violation: found 'Sleep Now' label in {py_file}",
            )

    def test_c210_uses_direct_rtsp_without_go2rtc(self) -> None:
        cfg = CameraConfig(
            camera_id="c210_indoor",
            name="Tapo C210",
            kind=CameraKind.C210_WIRED,
            host="192.168.1.50",
            rtsp_port=554,
            username="camuser",
        )
        store = MemoryCredentialStore({("c210_indoor", ACCOUNT_C210_CAMERA): "C210!Pass#99"})
        adapter = C210RtspAdapter(cfg, credential_store=store)
        sub = asyncio.run(adapter.open_stream(StreamQuality.SUB))
        main = asyncio.run(adapter.open_stream(StreamQuality.MAIN))

        self.assertFalse(sub.is_gst_pipeline)
        self.assertTrue(sub.uri.startswith("rtsp://"))
        self.assertTrue(sub.uri.endswith("/stream2"))
        self.assertTrue(main.uri.endswith("/stream1"))
        self.assertNotIn("127.0.0.1", sub.uri)
        self.assertNotIn("C210!Pass#99", sub.redacted_uri)
        self.assertNotIn("C210%21Pass%2399", sub.redacted_uri)
        self.assertNotIn("C210!Pass#99", repr(sub))

    def test_go2rtc_hardened_config_and_zero_argv_secrets(self) -> None:
        raw_pw = "Cloud@Pass#2026!"
        raw_uri, redacted_uri = build_go2rtc_tapo_source(
            "192.168.1.60",
            password=raw_pw,
            username="paolo@example.com",
            subtype=1,
        )
        self.assertNotIn(raw_pw, redacted_uri)
        self.assertIn("subtype=1", raw_uri)

        yaml_cfg = render_go2rtc_config(
            rtsp_port=18554,
            stream_name="c460",
            tapo_source_uri=raw_uri,
        )
        # Unused endpoints must be explicitly disabled and RTSP bound strictly to loopback
        self.assertIn('api:\n  listen: ""', yaml_cfg)
        self.assertIn('rtmp:\n  listen: ""', yaml_cfg)
        self.assertIn('webrtc:\n  listen: ""', yaml_cfg)
        self.assertIn('listen: "127.0.0.1:18554"', yaml_cfg)

        # Verify 0600 runtime file creation outside Dropbox
        with tempfile.TemporaryDirectory(prefix="tapo_e2e_rt_") as rt_dir:
            cfg_path = write_private_runtime_file("go2rtc-e2e.yaml", yaml_cfg, base_dir=Path(rt_dir))
            mode = stat.S_IMODE(os.stat(cfg_path).st_mode)
            self.assertEqual(mode, 0o600)
            cfg_path.unlink()

        # Verify Dropbox path guard rejects repo path
        with self.assertRaises(ValueError):
            assert_not_in_dropbox(_REPO_ROOT / "config.toml")

    def test_secret_redaction_across_toml_logs_and_probe(self) -> None:
        c210_pw = "Indoor#Secret/99!"
        c460_pw = "Cloud@Secret&77?"

        with tempfile.TemporaryDirectory(prefix="tapo_e2e_cfg_") as tmp_dir:
            cfg_path = Path(tmp_dir) / "config.toml"
            cfg = AppConfig()
            cfg.cameras[0].host = "192.168.1.10"
            cfg.cameras[0].username = "c210_user"
            cfg.cameras[1].host = "192.168.1.20"
            cfg.cameras[1].username = "paolo@example.com"
            saved = save_config(cfg, path=cfg_path)
            raw_toml = saved.read_text(encoding="utf-8")
            self.assertEqual(stat.S_IMODE(os.stat(saved).st_mode), 0o600)
            non_comment_lines = "\n".join(
                line for line in raw_toml.splitlines() if not line.lstrip().startswith("#")
            )
            self.assertNotIn("password", non_comment_lines.lower())
            self.assertNotIn("secret", non_comment_lines.lower())
            self.assertNotIn(c210_pw, raw_toml)
            self.assertNotIn(c460_pw, raw_toml)

            reloaded = load_config(path=cfg_path)
            self.assertEqual(reloaded.cameras[0].host, "192.168.1.10")
            self.assertEqual(reloaded.cameras[1].host, "192.168.1.20")

            # Reject embedded credentials in host
            bad_cfg = AppConfig()
            bad_cfg.cameras[0].host = f"rtsp://user:{c210_pw}@192.168.1.10:554/stream1"
            with self.assertRaises(ValueError):
                save_config(bad_cfg, path=cfg_path)

        # Redact raw, URL-encoded, and URI credentials
        leaky_log = (
            f"RTSP error rtsp://cam:{c210_pw}@192.168.1.10:554/stream1 "
            f"and tapo://paolo@example.com:{c460_pw}@192.168.1.20?subtype=1 "
            f"encoded=Indoor%23Secret%2F99%21"
        )
        scrubbed = redact_secrets(leaky_log, [c210_pw, c460_pw])
        self.assertNotIn(c210_pw, scrubbed)
        self.assertNotIn(c460_pw, scrubbed)
        self.assertNotIn("Indoor%23Secret%2F99%21", scrubbed)

        # Verify tapo_probe dry-run report covers all 4 capabilities + WAN-blocked + rejects Dropbox
        with self.assertRaises(ValueError):
            tapo_probe.main(["--dry-run", "--report-md", str(_REPO_ROOT / "bad-report.md")])

        with tempfile.TemporaryDirectory(prefix="tapo_e2e_probe_") as tmp_dir:
            md_path = Path(tmp_dir) / "probe.md"
            json_path = Path(tmp_dir) / "probe.json"
            rc = tapo_probe.main(
                [
                    "--dry-run",
                    "--wan-blocked",
                    "--report-md",
                    str(md_path),
                    "--report-json",
                    str(json_path),
                ]
            )
            self.assertEqual(rc, 0)
            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("WAN-Blocked LAN-Only Verification Checklist", md_text)
            self.assertIn("Tapo C460 KIT (4-Capability Battery Matrix)", md_text)
            self.assertTrue(json_path.exists())


class TestE2EOrphanProcessContainment(unittest.TestCase):
    """Verify real Linux PR_SET_PDEATHSIG and PGID cleanup on ManagedSubprocess."""

    def test_sigkill_parent_reaps_managed_child_and_terminate_kills_group(self) -> None:
        # 1. Parent SIGKILL -> child dies via PR_SET_PDEATHSIG(SIGKILL)
        with tempfile.TemporaryDirectory(prefix="tapo_e2e_orphan_") as tmp_dir:
            pid_file = Path(tmp_dir) / "child.pid"
            helper = (
                "import pathlib, sys, time\n"
                "from tapo_viewer.platform.process import ManagedSubprocess\n"
                "proc = ManagedSubprocess([sys.executable, '-c', 'import time; time.sleep(60)'], "
                "max_lifetime_seconds=60)\n"
                "proc.start()\n"
                f"pathlib.Path({str(pid_file)!r}).write_text(str(proc.pid), encoding='utf-8')\n"
                "time.sleep(60)\n"
            )
            env = os.environ.copy()
            env["PYTHONPATH"] = str(_SRC_DIR)
            parent = subprocess.Popen(
                [sys.executable, "-c", helper],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            child_pid: int | None = None
            try:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not pid_file.exists():
                    time.sleep(0.05)
                self.assertTrue(pid_file.exists(), "Helper failed to start managed child")
                child_pid = int(pid_file.read_text(encoding="utf-8").strip())
                self.assertTrue(_is_pid_alive(child_pid))

                # Hard crash parent with SIGKILL
                os.kill(parent.pid, signal.SIGKILL)
                parent.wait(timeout=3.0)

                kill_deadline = time.monotonic() + 3.0
                while time.monotonic() < kill_deadline and _is_pid_alive(child_pid):
                    time.sleep(0.05)
                self.assertFalse(
                    _is_pid_alive(child_pid),
                    f"Orphan child pid={child_pid} survived parent SIGKILL!",
                )
            finally:
                if parent.poll() is None:
                    parent.kill()
                    parent.wait(timeout=2.0)
                if child_pid is not None and _is_pid_alive(child_pid):
                    try:
                        os.kill(child_pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass

        # 2. Stubborn SIGTERM-ignoring child + grandchild killed cleanly via PGID + runtime file unlinked
        with tempfile.TemporaryDirectory(prefix="tapo_e2e_pgid_") as tmp_dir:
            gc_pid_file = Path(tmp_dir) / "grandchild.pid"
            rt_cfg = write_private_runtime_file("ephemeral-go2rtc.yaml", "rtsp: {}\n", base_dir=Path(tmp_dir))
            stubborn_script = (
                "import pathlib, signal, subprocess, sys, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "gc = subprocess.Popen([sys.executable, '-c', "
                "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'])\n"
                f"pathlib.Path({str(gc_pid_file)!r}).write_text(str(gc.pid), encoding='utf-8')\n"
                "time.sleep(60)\n"
            )
            managed = ManagedSubprocess(
                [sys.executable, "-c", stubborn_script],
                max_lifetime_seconds=30.0,
                grace_seconds=0.15,
                cleanup_files=(rt_cfg,),
            )
            managed.start()
            gc_pid: int | None = None
            try:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not gc_pid_file.exists():
                    time.sleep(0.05)
                self.assertTrue(gc_pid_file.exists())
                gc_pid = int(gc_pid_file.read_text(encoding="utf-8").strip())
                self.assertTrue(_is_pid_alive(gc_pid))
                self.assertTrue(rt_cfg.exists())

                managed.terminate(grace_seconds=0.15)
                self.assertFalse(managed.is_running)
                self.assertFalse(rt_cfg.exists(), "Private runtime config file was not deleted on terminate")

                wait_dl = time.monotonic() + 2.0
                while time.monotonic() < wait_dl and _is_pid_alive(gc_pid):
                    time.sleep(0.05)
                self.assertFalse(_is_pid_alive(gc_pid), "Stubborn grandchild survived PGID kill")
            finally:
                managed.terminate(grace_seconds=0.1)
                if gc_pid is not None and _is_pid_alive(gc_pid):
                    try:
                        os.kill(gc_pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass


class TestE2EFullAppIntegration(unittest.TestCase):
    """End-to-end integration tests across platform + adapters + media + GTK4/Adw UI."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.has_display = _ensure_gtk_ready()

    def _require_display(self) -> None:
        self.assertTrue(
            self.has_display,
            "GTK4 display (Wayland/X11/Broadway) must be available for E2E verification",
        )

    def _make_window(
        self,
        *,
        scenario: str = "normal",
        c460_seconds: int = 120,
        c460_max_seconds: int = 300,
    ) -> TapoViewerWindow:
        cfg = AppConfig(default_c460_seconds=c460_seconds, mock_mode=True, mock_scenario=scenario)
        cfg.cameras[1].c460_session_seconds = c460_seconds
        cfg.cameras[1].c460_max_session_seconds = c460_max_seconds
        return TapoViewerWindow(
            config=cfg,
            credential_store=MemoryCredentialStore(),
            mock_mode=True,
            mock_scenario=scenario,
            mock_wake_delay_s=0.05,
            persist_config=False,
        )

    def test_e2e_mock_startup_c460_wake_extend_cap_end_cache_privacy(self) -> None:
        self._require_display()
        win = self._make_window(scenario="normal", c460_seconds=120, c460_max_seconds=300)
        try:
            # 1. Startup: C210 goes LIVE while C460 stays strictly SLEEPING (wake_count == 0)
            self.assertTrue(
                _pump_glib(
                    5.0,
                    lambda: (
                        win.c210_player.state == CameraState.LIVE
                        and win.c210_card.camera_state == CameraState.LIVE
                    ),
                ),
                "C210 did not reach LIVE on mock startup",
            )
            mock_c460 = win.c460_stream_adapter
            self.assertIsInstance(mock_c460, MockC460StreamAdapter)
            assert isinstance(mock_c460, MockC460StreamAdapter)
            self.assertEqual(mock_c460.wake_count, 0)
            self.assertEqual(mock_c460.active_session_count, 0)
            self.assertIsNone(mock_c460.get_last_telemetry())
            self.assertEqual(win.c460_card.camera_state, CameraState.SLEEPING)
            self.assertFalse(win.c460_card.safety_bar.get_visible())
            self.assertEqual(win.c460_card.safety_bar.end_button_label, "End Live View")

            # Verify real GStreamer PlaybackMetrics populated for C210
            c210_metrics = win.c210_player.get_metrics()
            self.assertTrue(c210_metrics.decoder_element)
            self.assertTrue(c210_metrics.memory_caps.startswith("memory:"))
            self.assertEqual(c210_metrics.resolution, "640x360")
            self.assertIsNotNone(c210_metrics.time_to_first_frame_ms)

            # 2. Trigger C460 wake -> LIVE + always-visible safety bar + session telemetry
            win.wake_c460()
            self.assertTrue(
                _pump_glib(
                    5.0,
                    lambda: (
                        win.c460_card.camera_state == CameraState.LIVE
                        and win.c460_player.state == CameraState.LIVE
                    ),
                ),
                "C460 did not transition to LIVE after wake",
            )
            self.assertEqual(mock_c460.wake_count, 1)
            self.assertEqual(mock_c460.active_session_count, 1)
            self.assertTrue(win.c460_card.safety_bar.get_visible())
            telem = mock_c460.get_last_telemetry()
            self.assertIsNotNone(telem)
            assert telem is not None
            self.assertEqual(telem.battery_percent, 94)
            self.assertTrue(telem.solar_charging)

            # 3. Extend (+2m) repeatedly and verify hard cap enforcement at 300s
            before = win.c460_guard.get_snapshot().remaining_seconds
            win.extend_c460()
            _pump_glib(0.25)
            after_1 = win.c460_guard.get_snapshot().remaining_seconds
            self.assertGreater(after_1, before + 90.0)

            # Second extend hits hard cap (300s) and never exceeds max_remaining_seconds
            win.extend_c460()
            win.extend_c460()
            _pump_glib(0.3)
            capped_snap = win.c460_guard.get_snapshot()
            self.assertLessEqual(capped_snap.remaining_seconds, capped_snap.max_remaining_seconds + 0.01)
            self.assertLessEqual(capped_snap.remaining_seconds, 300.0)
            self.assertFalse(win.c460_guard.can_extend)

            # 4. End Live View -> active_session_count == 0 -> cached frame timestamped (RAM only)
            win.end_c460_live_view()
            self.assertTrue(
                _pump_glib(
                    3.0,
                    lambda: (
                        win.c460_card.camera_state == CameraState.SLEEPING
                        and mock_c460.active_session_count == 0
                    ),
                ),
                "C460 did not end live view cleanly",
            )
            self.assertEqual(mock_c460.clean_teardown_count, 1)
            self.assertFalse(win.c460_card.safety_bar.get_visible())
            self.assertTrue(win.c460_card.has_cached_frame)
            self.assertTrue(win.c460_card.last_seen_text.startswith("Last seen "))

            # 5. Privacy toggle clears C460 memory-only cached frame immediately
            win.set_privacy_mode(True)
            self.assertTrue(_pump_glib(1.5, lambda: win.privacy_enabled))
            self.assertFalse(win.c460_card.has_cached_frame)
            self.assertEqual(win.c460_card.last_seen_text, "")
            self.assertEqual(win.c210_card.camera_state, CameraState.PRIVACY)
        finally:
            win.shutdown()

    def test_e2e_c460_failure_scenarios(self) -> None:
        self._require_display()

        # (a) AUTH_FAILURE
        win_auth = self._make_window(scenario="auth_failure")
        try:
            mock_c460 = win_auth.c460_stream_adapter
            assert isinstance(mock_c460, MockC460StreamAdapter)
            win_auth.wake_c460()
            self.assertTrue(
                _pump_glib(3.0, lambda: win_auth.c460_card.camera_state == CameraState.ERROR),
                "AUTH_FAILURE should move C460 card to ERROR",
            )
            self.assertEqual(mock_c460.active_session_count, 0)
            self.assertEqual(mock_c460.wake_count, 1, "Auth failure must not retry blindly")
        finally:
            win_auth.shutdown()

        # (b) ZERO_BYTE_ENCRYPTED (X-If-Encrypt: 1)
        win_enc = self._make_window(scenario="zero_byte")
        try:
            mock_c460 = win_enc.c460_stream_adapter
            assert isinstance(mock_c460, MockC460StreamAdapter)
            win_enc.wake_c460()
            self.assertTrue(
                _pump_glib(3.0, lambda: win_enc.c460_card.camera_state == CameraState.ERROR),
                "ZERO_BYTE_ENCRYPTED should move C460 card to ERROR",
            )
            snap = win_enc.c460_guard.get_snapshot()
            self.assertIsNotNone(snap.last_error)
            self.assertIn("X-If-Encrypt", snap.last_error or "")
            self.assertEqual(mock_c460.active_session_count, 0)
        finally:
            win_enc.shutdown()

        # (c) CANCEL_DURING_WAKE
        win_cancel = self._make_window(scenario="cancel_during_wake")
        try:
            mock_c460 = win_cancel.c460_stream_adapter
            assert isinstance(mock_c460, MockC460StreamAdapter)
            win_cancel.wake_c460()
            self.assertTrue(
                _pump_glib(2.0, lambda: win_cancel.c460_card.camera_state == CameraState.WAKING),
                "CANCEL_DURING_WAKE should enter WAKING state",
            )
            win_cancel.cancel_c460_wake()
            self.assertTrue(
                _pump_glib(
                    3.0,
                    lambda: (
                        win_cancel.c460_card.camera_state == CameraState.SLEEPING
                        and mock_c460.active_session_count == 0
                    ),
                ),
                "Cancelling wake should return cleanly to SLEEPING",
            )
        finally:
            win_cancel.shutdown()

        # (d) MID_STREAM_STALL -> never auto-wakes, ends live view cleanly
        win_stall = self._make_window(scenario="stall")
        try:
            mock_c460 = win_stall.c460_stream_adapter
            assert isinstance(mock_c460, MockC460StreamAdapter)
            mock_c460._stall_after_s = 0.4
            win_stall.wake_c460()
            self.assertTrue(
                _pump_glib(4.0, lambda: win_stall.c460_player.state == CameraState.LIVE),
                "MID_STREAM_STALL should initially go LIVE",
            )
            self.assertTrue(
                _pump_glib(
                    5.0,
                    lambda: (
                        win_stall.c460_guard.state == CameraState.SLEEPING
                        and mock_c460.active_session_count == 0
                    ),
                ),
                "MID_STREAM_STALL must cleanly end live view without auto-reconnecting",
            )
            self.assertEqual(mock_c460.wake_count, 1, "C460 must NEVER auto-wake after stall")
        finally:
            win_stall.shutdown()

        # (e) FAILED_TEARDOWN
        win_td = self._make_window(scenario="failed_teardown")
        try:
            mock_c460 = win_td.c460_stream_adapter
            assert isinstance(mock_c460, MockC460StreamAdapter)
            win_td.wake_c460()
            self.assertTrue(
                _pump_glib(4.0, lambda: win_td.c460_card.camera_state == CameraState.LIVE),
                "FAILED_TEARDOWN should initially go LIVE",
            )
            win_td.end_c460_live_view()
            self.assertTrue(
                _pump_glib(3.0, lambda: win_td.c460_card.camera_state == CameraState.ERROR),
                "FAILED_TEARDOWN should surface ERROR state",
            )
            self.assertEqual(mock_c460.active_session_count, 0)
            self.assertEqual(mock_c460.failed_teardown_count, 1)
        finally:
            win_td.shutdown()

    def test_e2e_prepare_for_sleep_kills_active_c460_session_and_resume_stays_sleeping(self) -> None:
        self._require_display()
        win = self._make_window(scenario="normal")
        try:
            mock_c460 = win.c460_stream_adapter
            assert isinstance(mock_c460, MockC460StreamAdapter)
            win.wake_c460()
            self.assertTrue(
                _pump_glib(
                    4.0,
                    lambda: (
                        win.c460_card.camera_state == CameraState.LIVE
                        and mock_c460.active_session_count == 1
                    ),
                )
            )

            # Simulate systemd-logind PrepareForSleep(True)
            win.suspend_monitor.simulate_prepare_for_sleep(True)
            self.assertTrue(
                _pump_glib(
                    3.0,
                    lambda: (
                        mock_c460.active_session_count == 0
                        and win.c460_card.camera_state == CameraState.SLEEPING
                        and win.c460_player.get_gst_state() == Gst.State.NULL
                    ),
                ),
                "PrepareForSleep(True) must kill active C460 session and stop pipeline",
            )

            # Resume PrepareForSleep(False) MUST NEVER auto-wake C460
            wakes_before = mock_c460.wake_count
            win.suspend_monitor.simulate_prepare_for_sleep(False)
            _pump_glib(0.2)
            self.assertEqual(mock_c460.wake_count, wakes_before)
            self.assertEqual(win.c460_card.camera_state, CameraState.SLEEPING)
        finally:
            win.shutdown()


if __name__ == "__main__":
    unittest.main()

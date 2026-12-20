"""Unit tests for tapo_viewer.platform (paths, config, keyring, suspend, process)."""

from __future__ import annotations

import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote, quote_plus

from tapo_viewer.contracts import CameraConfig, CameraKind
from tapo_viewer.platform.config import AppConfig, load_config, save_config
from tapo_viewer.platform.keyring import (
    ACCOUNT_C210_CAMERA,
    ACCOUNT_C460_CLOUD,
    CredentialStore,
    MemoryCredentialStore,
    default_account_type,
    redact_secrets,
)
from tapo_viewer.platform.paths import (
    assert_not_in_dropbox,
    config_dir,
    runtime_dir,
    snapshots_dir,
)
from tapo_viewer.platform.process import ManagedSubprocess, write_private_runtime_file
from tapo_viewer.platform.suspend import SuspendMonitor


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # Check for zombie on Linux
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.exists():
        try:
            content = stat_path.read_text(encoding="utf-8", errors="ignore")
            rparen = content.rfind(")")
            if rparen != -1 and content[rparen + 2 : rparen + 3] == "Z":
                return False
        except OSError:
            return False
    return True


def _wait_pid_dead(pid: int, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _pid_alive(pid)


class TestPaths(unittest.TestCase):
    def test_assert_not_in_dropbox_blocks_direct_and_case_variants(self) -> None:
        for bad in (
            Path.home() / "Dropbox" / "secret.toml",
            Path("/tmp/Dropbox/runtime"),
            Path("/var/tmp/DROPBOX/cache/file"),
        ):
            with self.assertRaises(ValueError):
                assert_not_in_dropbox(bad)

    def test_assert_not_in_dropbox_blocks_symlink_into_dropbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "sneaky_link"
            link.symlink_to(Path.home() / "Dropbox" / "somewhere")
            with self.assertRaises(ValueError):
                assert_not_in_dropbox(link / "config.toml")

    def test_assert_not_in_dropbox_allows_safe_paths(self) -> None:
        assert_not_in_dropbox(Path("/tmp/tapo-viewer-safe/config.toml"))

    def test_config_dir_respects_xdg_and_blocks_dropbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}, clear=False):
                cfg_d = config_dir(create=True)
                self.assertEqual(cfg_d, Path(tmp) / "tapo-viewer")
                self.assertTrue(cfg_d.is_dir())
                self.assertEqual(stat.S_IMODE(cfg_d.stat().st_mode), 0o700)

        with mock.patch.dict(
            os.environ, {"XDG_CONFIG_HOME": str(Path.home() / "Dropbox" / "cfg")}, clear=False
        ):
            with self.assertRaises(ValueError):
                config_dir(create=False)

    def test_runtime_dir_enforces_0700_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_umask = os.umask(0o000)
            try:
                with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp}, clear=False):
                    rdir = runtime_dir(create=True)
                    self.assertEqual(rdir, Path(tmp) / "tapo-viewer")
                    self.assertEqual(stat.S_IMODE(rdir.stat().st_mode), 0o700)
            finally:
                os.umask(old_umask)

        # Fallback to /tmp/tapo-viewer-<uid> when XDG_RUNTIME_DIR is unset
        env_no_xdg = dict(os.environ)
        env_no_xdg.pop("XDG_RUNTIME_DIR", None)
        with mock.patch.dict(os.environ, env_no_xdg, clear=True):
            rdir = runtime_dir(create=True)
            self.assertEqual(rdir, Path(f"/tmp/tapo-viewer-{os.getuid()}"))
            self.assertEqual(stat.S_IMODE(rdir.stat().st_mode), 0o700)

    def test_snapshots_dir_default_and_override(self) -> None:
        env = dict(os.environ)
        env.pop("TAPO_VIEWER_SNAPSHOTS_DIR", None)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(snapshots_dir(create=False), Path.home() / "Pictures" / "Tapo")

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "Snapshots"
            with mock.patch.dict(
                os.environ, {"TAPO_VIEWER_SNAPSHOTS_DIR": str(target)}, clear=False
            ):
                resolved = snapshots_dir(create=True)
                self.assertEqual(resolved, target)
                self.assertTrue(resolved.is_dir())


class TestConfig(unittest.TestCase):
    def test_first_run_defaults_two_cameras(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config(Path(tmp) / "missing.toml")
            self.assertTrue(cfg.dark_mode)
            self.assertTrue(cfg.muted_by_default)
            self.assertFalse(cfg.compact_mode)
            self.assertEqual(cfg.default_c460_seconds, 120)
            self.assertFalse(cfg.auto_privacy_c210_at_home)
            self.assertEqual(len(cfg.cameras), 2)
            kinds = {c.kind for c in cfg.cameras}
            self.assertEqual(kinds, {CameraKind.C210_WIRED, CameraKind.C460_BATTERY})

    def test_toml_roundtrip_without_secrets_and_0600_perms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            cfg = AppConfig(
                cameras=[
                    CameraConfig(
                        camera_id="c210_indoor",
                        name='Living "Room" C210',
                        kind=CameraKind.C210_WIRED,
                        host="192.168.1.42",
                        rtsp_port=554,
                        onvif_port=2020,
                        c460_adapter="none",
                        username="cam_user",
                    ),
                    CameraConfig(
                        camera_id="c460_outdoor",
                        name="Garden C460 KIT",
                        kind=CameraKind.C460_BATTERY,
                        host="192.168.1.43",
                        c460_adapter="go2rtc",
                        c460_subtype=1,
                        c460_session_seconds=180,
                        c460_max_session_seconds=600,
                        username="user@example.com",
                    ),
                ],
                dark_mode=False,
                muted_by_default=True,
                compact_mode=True,
                default_c460_seconds=180,
                mock_mode=True,
                mock_scenario="delayed_wake",
                auto_privacy_c210_at_home=True,
            )
            saved = save_config(cfg, path)
            self.assertEqual(saved, path)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

            raw_text = path.read_text(encoding="utf-8")
            # Ensure no password/secret/token keys were written
            for line in raw_text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or stripped.startswith("["):
                    continue
                key = stripped.split("=", 1)[0].strip().lower()
                self.assertNotIn("password", key)
                self.assertNotIn("secret", key)
                self.assertNotIn("token", key)

            loaded = load_config(path)
            self.assertEqual(loaded.dark_mode, False)
            self.assertEqual(loaded.muted_by_default, True)
            self.assertEqual(loaded.compact_mode, True)
            self.assertEqual(loaded.default_c460_seconds, 180)
            self.assertEqual(loaded.mock_mode, True)
            self.assertEqual(loaded.mock_scenario, "delayed_wake")
            self.assertTrue(loaded.auto_privacy_c210_at_home)
            self.assertEqual(len(loaded.cameras), 2)
            self.assertEqual(loaded.cameras[0].name, 'Living "Room" C210')
            self.assertEqual(loaded.cameras[0].host, "192.168.1.42")
            self.assertEqual(loaded.cameras[1].c460_adapter, "go2rtc")
            self.assertEqual(loaded.cameras[1].c460_session_seconds, 180)

    def test_save_config_rejects_dropbox_and_embedded_uri_credentials(self) -> None:
        cfg = AppConfig()
        with self.assertRaises(ValueError):
            save_config(cfg, Path.home() / "Dropbox" / "config.toml")

        for bad_host in (
            "rtsp://admin:hunter2@192.168.1.10:554/stream1",
            "rtsp://user:Indoor#Secret/99!@192.168.1.10:554/stream1",
            "user:pass@192.168.1.10",
            "tapo://secret/slash@192.168.1.20",
            "rtsp://192.168.1.10:554/stream1",
        ):
            bad_cfg = AppConfig(
                cameras=[
                    CameraConfig(
                        camera_id="c210_indoor",
                        name="Bad",
                        kind=CameraKind.C210_WIRED,
                        host=bad_host,
                    )
                ]
            )
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ValueError, msg=f"Failed to reject host={bad_host!r}"):
                    save_config(bad_cfg, Path(tmp) / "config.toml")

    def test_load_config_strips_uri_or_cred_host_with_slash_in_password(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                '[app]\ndark_mode = true\n\n[[cameras]]\ncamera_id = "c210_indoor"\n'
                'name = "Indoor"\nkind = "c210_wired"\n'
                'host = "rtsp://user:Indoor#Secret/99!@192.168.1.10:554/stream1"\n',
                encoding="utf-8",
            )
            loaded = load_config(path)
            self.assertEqual(loaded.cameras[0].host, "")

    def test_load_config_ignores_hand_edited_password_field(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                '[app]\ndark_mode = true\n\n[[cameras]]\ncamera_id = "c210_indoor"\n'
                'name = "Indoor"\nkind = "c210_wired"\nhost = "192.168.1.10"\n'
                'password = "should-be-ignored"\n',
                encoding="utf-8",
            )
            loaded = load_config(path)
            self.assertEqual(loaded.cameras[0].host, "192.168.1.10")
            self.assertFalse(hasattr(loaded.cameras[0], "password"))


class TestKeyringAndRedaction(unittest.TestCase):
    def test_memory_credential_store_separates_c210_and_c460_accounts(self) -> None:
        store = MemoryCredentialStore()
        store.set_password("c210_indoor", "cam-local-pw", account_type=ACCOUNT_C210_CAMERA)
        store.set_password("c460_outdoor", "tapo-cloud-pw", account_type=ACCOUNT_C460_CLOUD)
        # Same camera_id with distinct account_type stays isolated too
        store.set_password("c210_indoor", "different-cloud-pw", account_type=ACCOUNT_C460_CLOUD)

        self.assertEqual(
            store.get_password("c210_indoor", account_type=ACCOUNT_C210_CAMERA),
            "cam-local-pw",
        )
        self.assertEqual(
            store.get_password("c210_indoor", account_type=ACCOUNT_C460_CLOUD),
            "different-cloud-pw",
        )
        self.assertEqual(
            store.get_password("c460_outdoor", account_type=ACCOUNT_C460_CLOUD),
            "tapo-cloud-pw",
        )
        self.assertTrue(store.has_password("c460_outdoor", account_type=ACCOUNT_C460_CLOUD))
        self.assertTrue(store.delete_password("c460_outdoor", account_type=ACCOUNT_C460_CLOUD))
        self.assertFalse(store.delete_password("c460_outdoor", account_type=ACCOUNT_C460_CLOUD))
        self.assertIsNone(store.get_password("c460_outdoor", account_type=ACCOUNT_C460_CLOUD))
        self.assertEqual(default_account_type("c210_indoor"), ACCOUNT_C210_CAMERA)
        self.assertEqual(default_account_type("c460_battery"), ACCOUNT_C460_CLOUD)

    def test_libsecret_credential_store_schema_and_mocked_ops(self) -> None:
        store = CredentialStore()
        self.assertTrue(store.available, "gi.repository.Secret 1 should be available on Fedora 45")

        fake_secret = mock.MagicMock()
        fake_secret.password_store_sync.return_value = True
        fake_secret.password_lookup_sync.return_value = "my-secret"
        fake_secret.password_clear_sync.return_value = True
        store._secret = fake_secret

        store.set_password("c210_indoor", "my-secret", account_type=ACCOUNT_C210_CAMERA)
        args = fake_secret.password_store_sync.call_args.args
        self.assertEqual(
            args[1], {"camera_id": "c210_indoor", "account_type": ACCOUNT_C210_CAMERA}
        )
        self.assertEqual(args[4], "my-secret")

        self.assertEqual(
            store.get_password("c210_indoor", account_type=ACCOUNT_C210_CAMERA),
            "my-secret",
        )
        self.assertTrue(store.delete_password("c210_indoor", account_type=ACCOUNT_C210_CAMERA))

    def test_redact_secrets_scrubs_raw_urlencoded_and_uri_creds(self) -> None:
        pw1 = "P@ss/w:rd#1! &+"
        pw2 = "CloudSecret99!"
        raw_log = (
            f"Connecting rtsp://camadmin:{quote(pw1, safe='')}@192.168.1.10:554/stream2 "
            f"and tapo://alice@example.com:{pw2}@192.168.1.20 "
            f"plus raw={pw1} encoded_plus={quote_plus(pw1)} encoded={quote(pw1)} "
            f"and plain rtsp://user:inlinepass@10.0.0.5/stream1 "
            f"and passonly tapo://onlypass99@192.168.1.21?subtype=1"
        )
        redacted = redact_secrets(raw_log, [pw1, pw2, "P@ss"])

        for forbidden in (
            pw1,
            pw2,
            quote(pw1, safe=""),
            quote_plus(pw1),
            quote(pw1),
            "inlinepass",
            "onlypass99",
            "camadmin",
            "alice@example.com",
        ):
            self.assertNotIn(forbidden, redacted, f"Leaked {forbidden!r} in {redacted!r}")

        self.assertIn("rtsp://***:***@192.168.1.10:554/stream2", redacted)
        self.assertIn("tapo://***:***@192.168.1.20", redacted)
        self.assertIn("rtsp://***:***@10.0.0.5/stream1", redacted)
        self.assertIn("tapo://***@192.168.1.21?subtype=1", redacted)

        # Unencoded slash inside URI password must also be scrubbed even with empty secrets=()
        slash_uri = "error opening rtsp://user:Indoor#Secret/99!@192.168.1.10:554/stream1"
        redacted_slash = redact_secrets(slash_uri)
        self.assertNotIn("Indoor#Secret/99!", redacted_slash)
        self.assertIn("rtsp://***:***@192.168.1.10:554/stream1", redacted_slash)


class TestSuspendMonitor(unittest.TestCase):
    def test_suspend_monitor_safe_when_bus_unavailable_and_simulates(self) -> None:
        events: list[bool] = []
        with mock.patch("gi.repository.Gio.bus_get_sync", side_effect=RuntimeError("no dbus")):
            monitor = SuspendMonitor(events.append)
            self.assertFalse(monitor.active)
            monitor.simulate_prepare_for_sleep(True)
            monitor.simulate_prepare_for_sleep(False)
            monitor.stop()
            monitor.stop()  # idempotent
        self.assertEqual(events, [True, False])

    def test_suspend_monitor_real_init_does_not_crash(self) -> None:
        events: list[bool] = []
        with SuspendMonitor(events.append) as monitor:
            monitor.simulate_prepare_for_sleep(True)
        self.assertEqual(events, [True])


class TestProcessSupervision(unittest.TestCase):
    def test_write_private_runtime_file_0600_atomic_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "rt"
            old_umask = os.umask(0o000)
            try:
                p = write_private_runtime_file("go2rtc.yaml", "streams: {}\n", base_dir=base)
                self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(base.stat().st_mode), 0o700)
                self.assertEqual(p.read_text(encoding="utf-8"), "streams: {}\n")

                # Atomic overwrite preserves 0600 and leaves no temp files
                p2 = write_private_runtime_file("go2rtc.yaml", "updated: true\n", base_dir=base)
                self.assertEqual(p2, p)
                self.assertEqual(stat.S_IMODE(p2.stat().st_mode), 0o600)
                self.assertEqual(p2.read_text(encoding="utf-8"), "updated: true\n")
                self.assertEqual(list(base.iterdir()), [p])
            finally:
                os.umask(old_umask)

            for bad_name in ("", "../escape", "sub/file", "..", "a\x00b"):
                with self.assertRaises(ValueError):
                    write_private_runtime_file(bad_name, "x", base_dir=base)

            with self.assertRaises(ValueError):
                write_private_runtime_file(
                    "secret.yaml", "x", base_dir=Path.home() / "Dropbox" / "bad"
                )

    def test_managed_subprocess_kills_stubborn_process_group_and_cleans_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "rt"
            secret_file = write_private_runtime_file("ephemeral.yaml", "secret", base_dir=base)
            gc_pid_file = Path(tmp) / "grandchild.pid"

            # Child ignores SIGTERM and spawns a grandchild that also ignores SIGTERM.
            child_code = (
                "import os, signal, subprocess, sys, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "gc = subprocess.Popen([sys.executable, '-c', "
                "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'])\n"
                f"open({str(gc_pid_file)!r}, 'w').write(str(gc.pid))\n"
                "time.sleep(60)\n"
            )
            managed = ManagedSubprocess(
                [sys.executable, "-c", child_code],
                max_lifetime_seconds=30.0,
                grace_seconds=0.2,
                cleanup_files=[secret_file],
            )
            managed.start()
            self.assertIsNotNone(managed.pid)
            self.assertEqual(os.getpgid(managed.pid), managed.pid)

            # Wait for grandchild PID to be recorded
            deadline = time.monotonic() + 3.0
            while not gc_pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(gc_pid_file.exists(), "Grandchild PID file was not written")
            gc_pid = int(gc_pid_file.read_text(encoding="utf-8").strip())
            self.assertTrue(_pid_alive(gc_pid))

            managed.terminate(grace_seconds=0.2)
            self.assertFalse(managed.is_running)
            self.assertTrue(_wait_pid_dead(managed.pid), "Child process survived terminate()")
            self.assertTrue(_wait_pid_dead(gc_pid), "Grandchild process survived PGID SIGKILL")
            self.assertFalse(secret_file.exists(), "Private runtime file was not cleaned up")

    def test_managed_subprocess_watchdog_enforces_max_lifetime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "rt"
            secret_file = write_private_runtime_file("watchdog.yaml", "secret", base_dir=base)
            fired = False

            def _on_kill() -> None:
                nonlocal fired
                fired = True

            managed = ManagedSubprocess(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                max_lifetime_seconds=0.25,
                grace_seconds=0.1,
                cleanup_files=[secret_file],
                on_watchdog_kill=_on_kill,
            )
            managed.start()
            child_pid = managed.pid
            self.assertIsNotNone(child_pid)
            self.assertTrue(_wait_pid_dead(child_pid, timeout=3.0))
            # Give watchdog callback a brief moment to complete
            deadline = time.monotonic() + 1.0
            while not fired and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(managed.watchdog_fired)
            self.assertTrue(fired)
            self.assertFalse(secret_file.exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "PR_SET_PDEATHSIG is Linux-only")
    def test_pr_set_pdeathsig_kills_child_when_parent_sigkilled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            child_pid_file = Path(tmp) / "child.pid"
            repo_src = str(Path(__file__).resolve().parents[1] / "src")
            helper_code = (
                "import sys, time\n"
                f"sys.path.insert(0, {repo_src!r})\n"
                "from tapo_viewer.platform.process import ManagedSubprocess\n"
                "m = ManagedSubprocess([sys.executable, '-c', 'import time; time.sleep(60)'], "
                "max_lifetime_seconds=60.0)\n"
                "m.start()\n"
                f"open({str(child_pid_file)!r}, 'w').write(str(m.pid))\n"
                "time.sleep(60)\n"
            )
            helper = subprocess.Popen([sys.executable, "-c", helper_code])
            try:
                deadline = time.monotonic() + 3.0
                while not child_pid_file.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(child_pid_file.exists(), "Helper did not spawn ManagedSubprocess")
                child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
                self.assertTrue(_pid_alive(child_pid))

                # Abruptly SIGKILL the helper parent (simulating crash / OOM)
                os.kill(helper.pid, signal.SIGKILL)
                helper.wait(timeout=3.0)

                # Kernel PR_SET_PDEATHSIG(SIGKILL) must immediately kill the child
                self.assertTrue(
                    _wait_pid_dead(child_pid, timeout=3.0),
                    f"Orphan child pid={child_pid} survived parent SIGKILL!",
                )
            finally:
                if helper.poll() is None:
                    helper.kill()
                    helper.wait(timeout=2.0)


if __name__ == "__main__":
    unittest.main()

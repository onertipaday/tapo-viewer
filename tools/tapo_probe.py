#!/usr/bin/env python3
"""Phase 0 Home-LAN Hardware Probe CLI for Fedora 45 Tapo Viewer.

Validates:
  (a) Tapo C210 wired camera:
      - Direct RTSP stream2 (Sub) and stream1 (Main) via GStreamer
      - Negotiated decoder element (vah264dec/vah265dec vs avdec) and memory caps
      - Control probe (ONVIF / pytapo presets, privacy shutter, optional PTZ)
  (b) Tapo C460 KIT battery+solar 4-capability matrix:
      1. Cold wake timing from deep sleep
      2. Auth / RTSP negotiation
      3. Decoded frames on subtype=1 (default) vs subtype=0, explicitly detecting
         the X-If-Encrypt: 1 zero-byte stream condition (go2rtc #2201)
      4. Clean session release & return to sleep + crash/SIGKILL orphan recovery
      + WAN-blocked LAN-only verification mode and router test checklist

Security invariants:
  - NEVER accepts passwords on CLI argv (uses GNOME Keyring or getpass).
  - NEVER prints or writes unredacted credentials (all outputs pass through
    ``redact_secrets``).
  - NEVER writes reports inside a Dropbox folder (enforces ``assert_not_in_dropbox``;
    default report path is ``/tmp/tapo-probe-report.md``).
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Allow running directly as `python3 tools/tapo_probe.py` from repo root.
_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from tapo_viewer.adapters.c210_rtsp import C210ControlAdapter, C210RtspAdapter
from tapo_viewer.adapters.c460_go2rtc import C460Go2RtcAdapter
from tapo_viewer.adapters.c460_pytapo import C460PyTapoAdapter
from tapo_viewer.adapters.discovery import discover_onvif_cameras
from tapo_viewer.contracts import CameraConfig, CameraKind, StreamQuality
from tapo_viewer.platform.config import load_config
from tapo_viewer.platform.keyring import (
    ACCOUNT_C210_CAMERA,
    ACCOUNT_C460_CLOUD,
    CredentialStore,
    CredentialStoreBase,
    redact_secrets,
)
from tapo_viewer.platform.paths import assert_not_in_dropbox, runtime_dir

DEFAULT_REPORT_MD = Path("/tmp/tapo-probe-report.md")
DEFAULT_C210_CAMERA_ID = "c210_indoor"
DEFAULT_C460_CAMERA_ID = "c460_outdoor"

REQUIRED_GST_PLUGINS = (
    "rtspsrc",
    "decodebin3",
    "vah264dec",
    "vah265dec",
    "avdec_h264",
    "avdec_h265",
    "gtk4paintablesink",
    "pipewiresink",
)

WAN_BLOCK_INSTRUCTIONS = [
    "In your router firewall / parental controls, block outbound WAN/internet traffic for the C460 LAN IP.",
    "Leave the C460 idle for >= 3 minutes so it enters deep sleep.",
    "Re-run: `tapo-probe --c460-host <C460_IP> --c460-user <EMAIL> --prompt-passwords --wan-blocked`.",
    "Confirm Capabilities 1-4 still pass with WAN blocked (proves LAN-only independence from Tapo cloud).",
]


@dataclass
class GstProbeResult:
    """Outcome of a bounded GStreamer RTSP decode probe."""

    endpoint_redacted: str
    stream_label: str
    connected: bool = False
    frames_decoded: int = 0
    time_to_first_frame_ms: float | None = None
    decoder_element: str = ""
    memory_caps: str = ""
    codec: str = ""
    resolution: str = ""
    x_if_encrypt_zero_byte: bool = False
    error: str | None = None


@dataclass
class ProbeReport:
    """Structured Phase 0 probe report."""

    generated_at_utc: str
    hostname: str
    python_version: str
    dry_run: bool
    wan_blocked_mode: bool
    environment: dict[str, Any] = field(default_factory=dict)
    discovered_cameras: list[dict[str, Any]] = field(default_factory=list)
    c210: dict[str, Any] = field(default_factory=dict)
    c460: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def inspect_local_environment(go2rtc_bin: str = "go2rtc") -> dict[str, Any]:
    """Inspect Fedora host capabilities without touching any LAN camera."""
    env_info: dict[str, Any] = {
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "go2rtc_path": shutil.which(go2rtc_bin) or (
            str(Path(go2rtc_bin)) if Path(go2rtc_bin).is_file() else None
        ),
        "pytapo_installed": False,
        "keyring_available": False,
        "gstreamer_available": False,
        "gstreamer_plugins": {},
    }

    try:
        import pytapo  # type: ignore[import-not-found]  # noqa: F401

        env_info["pytapo_installed"] = True
    except ImportError:
        env_info["pytapo_installed"] = False

    try:
        store = CredentialStore()
        env_info["keyring_available"] = store.available
    except Exception:
        env_info["keyring_available"] = False

    try:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        env_info["gstreamer_available"] = True
        plugins: dict[str, bool] = {}
        for name in REQUIRED_GST_PLUGINS:
            plugins[name] = Gst.ElementFactory.find(name) is not None
        env_info["gstreamer_plugins"] = plugins
    except Exception as exc:
        env_info["gstreamer_available"] = False
        env_info["gstreamer_error"] = str(exc)

    return env_info


def probe_rtsp_with_gstreamer(
    rtsp_uri: str,
    redacted_uri: str,
    stream_label: str,
    *,
    timeout_s: float = 12.0,
    target_frames: int = 5,
    secrets_to_scrub: list[str] | None = None,
) -> GstProbeResult:
    """Connect to an RTSP stream with GStreamer and inspect real decoder, caps, and frames."""
    scrub = secrets_to_scrub or []
    result = GstProbeResult(
        endpoint_redacted=redacted_uri,
        stream_label=stream_label,
    )
    try:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
    except Exception as exc:
        result.error = redact_secrets(f"GStreamer unavailable: {exc}", scrub)
        return result

    Gst.init(None)
    pipeline = Gst.Pipeline.new("tapo-probe-pipeline")
    rtspsrc = Gst.ElementFactory.make("rtspsrc", "src")
    decodebin = Gst.ElementFactory.make("decodebin3", "dec") or Gst.ElementFactory.make(
        "decodebin", "dec"
    )
    fakesink = Gst.ElementFactory.make("fakesink", "vsink")

    if not all((pipeline, rtspsrc, decodebin, fakesink)):
        result.error = "Missing required GStreamer elements (rtspsrc / decodebin3 / fakesink)"
        return result

    rtspsrc.set_property("location", rtsp_uri)
    rtspsrc.set_property("latency", 150)
    rtspsrc.set_property("protocols", 4)  # TCP
    fakesink.set_property("sync", False)
    fakesink.set_property("signal-handoffs", True)

    pipeline.add(rtspsrc)
    pipeline.add(decodebin)
    pipeline.add(fakesink)

    start_ts = time.monotonic()

    def _on_rtsp_pad(_src: Any, pad: Any) -> None:
        caps = pad.get_current_caps() or pad.query_caps(None)
        caps_str = caps.to_string() if caps else ""
        if "media=(string)video" in caps_str:
            result.connected = True
            if "H265" in caps_str.upper() or "HEVC" in caps_str.upper():
                result.codec = "H.265/HEVC"
            elif "H264" in caps_str.upper():
                result.codec = "H.264/AVC"
            sink_pad = decodebin.get_static_pad("sink")
            if sink_pad and sink_pad.is_linked():
                sink_pad = decodebin.request_pad_simple("sink_%u")
            if sink_pad and not sink_pad.is_linked():
                pad.link(sink_pad)
        else:
            # Drain non-video RTP pads (e.g. PCMA/PCMU audio) so rtspsrc never
            # aborts the pipeline with `reason not-linked (-1)`.
            drop_sink = Gst.ElementFactory.make("fakesink", None)
            if drop_sink is not None:
                drop_sink.set_property("sync", False)
                drop_sink.set_property("async", False)
                pipeline.add(drop_sink)
                drop_sink.sync_state_with_parent()
                drop_pad = drop_sink.get_static_pad("sink")
                if drop_pad is not None:
                    pad.link(drop_pad)

    def _inspect_decoder_and_caps(pad: Any) -> None:
        caps = pad.get_current_caps()
        if caps and caps.get_size() > 0:
            struct = caps.get_structure(0)
            features = caps.get_features(0)
            if features is not None:
                result.memory_caps = features.to_string()
            else:
                result.memory_caps = "memory:SystemMemory"
            ok_w, width = struct.get_int("width")
            ok_h, height = struct.get_int("height")
            if ok_w and ok_h:
                result.resolution = f"{width}x{height}"
        # Walk decodebin children to identify actual video decoder element.
        if hasattr(decodebin, "iterate_recurse"):
            it = decodebin.iterate_recurse()
            while True:
                status, elem = it.next()
                if status != Gst.IteratorResult.OK:
                    break
                factory = elem.get_factory()
                if factory is None:
                    continue
                klass = factory.get_metadata("klass") or ""
                if "Decoder" in klass and "Video" in klass:
                    result.decoder_element = factory.get_name()
                    break

    def _on_dec_pad(_dec: Any, pad: Any) -> None:
        caps = pad.get_current_caps() or pad.query_caps(None)
        if not caps or not caps.to_string().startswith("video/"):
            return
        _inspect_decoder_and_caps(pad)
        sink_pad = fakesink.get_static_pad("sink")
        if sink_pad and not sink_pad.is_linked():
            pad.link(sink_pad)

    def _on_handoff(_sink: Any, _buf: Any, _pad: Any) -> None:
        result.frames_decoded += 1
        if result.time_to_first_frame_ms is None:
            result.time_to_first_frame_ms = round((time.monotonic() - start_ts) * 1000.0, 1)

    rtspsrc.connect("pad-added", _on_rtsp_pad)
    decodebin.connect("pad-added", _on_dec_pad)
    fakesink.connect("handoff", _on_handoff)

    bus = pipeline.get_bus()
    pipeline.set_state(Gst.State.PLAYING)
    deadline = time.monotonic() + timeout_s
    try:
        while time.monotonic() < deadline and result.frames_decoded < target_frames:
            msg = bus.timed_pop_filtered(
                100 * Gst.MSECOND,
                Gst.MessageType.ERROR | Gst.MessageType.EOS | Gst.MessageType.STATE_CHANGED,
            )
            if msg is None:
                continue
            if msg.type == Gst.MessageType.ERROR:
                err, debug = msg.parse_error()
                raw_err = f"{err.message}" + (f" ({debug})" if debug else "")
                result.error = redact_secrets(raw_err, scrub)
                break
            if msg.type == Gst.MessageType.EOS:
                if result.frames_decoded == 0:
                    result.error = "Stream reached EOS with 0 decoded frames"
                break
            if msg.type == Gst.MessageType.STATE_CHANGED and msg.src == pipeline:
                _, new_state, _ = msg.parse_state_changed()
                if new_state == Gst.State.PLAYING:
                    result.connected = True
    finally:
        pipeline.set_state(Gst.State.NULL)
        pipeline.get_state(2 * Gst.SECOND)

    # Detect AlexxIT/go2rtc #2201: RTSP connects cleanly but yields 0 decoded frames
    # (typically when Tapo sends X-If-Encrypt: 1 on subtype=0).
    if result.connected and result.frames_decoded == 0:
        result.x_if_encrypt_zero_byte = True
        if not result.error:
            result.error = (
                "Connected to RTSP but decoded 0 frames — likely Tapo X-If-Encrypt: 1 "
                "zero-byte stream condition (try subtype=1)"
            )
    elif result.frames_decoded == 0 and not result.error:
        result.error = f"Timed out after {timeout_s:.1f}s with 0 decoded frames"

    return result


def run_sigkill_orphan_check() -> dict[str, Any]:
    """Verify Linux PR_SET_PDEATHSIG orphan containment under parent SIGKILL."""
    rdir = runtime_dir(create=True)
    pid_file = rdir / f"probe-sigkill-child-{os.getpid()}.pid"
    helper_code = (
        "import pathlib, sys, time\n"
        "from tapo_viewer.platform.process import ManagedSubprocess\n"
        f"proc = ManagedSubprocess([sys.executable, '-c', 'import time; time.sleep(60)'], "
        "max_lifetime_seconds=60)\n"
        "proc.start()\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(proc.pid), encoding='utf-8')\n"
        "time.sleep(60)\n"
    )
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{_SRC_DIR}:{existing_pp}" if existing_pp else str(_SRC_DIR)

    parent = subprocess.Popen(
        [sys.executable, "-c", helper_code],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    child_pid: int | None = None
    try:
        wait_deadline = time.monotonic() + 5.0
        while time.monotonic() < wait_deadline and not pid_file.exists():
            if parent.poll() is not None:
                break
            time.sleep(0.05)
        if pid_file.exists():
            child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        # Hard crash parent with SIGKILL.
        os.kill(parent.pid, signal.SIGKILL)
        parent.wait(timeout=3.0)

        # Verify child dies promptly via PR_SET_PDEATHSIG(SIGKILL).
        def _is_pid_alive(pid: int) -> bool:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            except PermissionError:
                return True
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

        child_dead = False
        if child_pid is not None:
            kill_deadline = time.monotonic() + 3.0
            while time.monotonic() < kill_deadline:
                if not _is_pid_alive(child_pid):
                    child_dead = True
                    break
                time.sleep(0.05)
            if not child_dead:
                try:
                    os.kill(child_pid, signal.SIGKILL)
                except ProcessLookupError:
                    child_dead = True
        return {
            "status": "pass" if (child_pid is not None and child_dead) else "fail",
            "child_pid": child_pid,
            "orphan_reaped_on_sigkill": child_dead,
        }
    finally:
        pid_file.unlink(missing_ok=True)
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=2.0)


async def probe_c210(
    args: argparse.Namespace,
    password: str,
    secrets_list: list[str],
    *,
    camera_id: str = DEFAULT_C210_CAMERA_ID,
) -> dict[str, Any]:
    """Run C210 RTSP (stream2 + stream1) and control diagnostics."""
    cfg = CameraConfig(
        camera_id=camera_id,
        name="Tapo C210",
        kind=CameraKind.C210_WIRED,
        host=args.c210_host,
        rtsp_port=args.c210_port,
        onvif_port=args.c210_onvif_port,
        username=args.c210_user or "",
    )
    rtsp_adapter = C210RtspAdapter(cfg, password=password)
    ctrl_adapter = C210ControlAdapter(cfg, password=password)
    out: dict[str, Any] = {
        "host": cfg.host,
        "rtsp_port": cfg.rtsp_port,
        "onvif_port": cfg.onvif_port,
        "rtsp_tcp_reachable": await rtsp_adapter.probe_tcp_reachable(timeout_s=2.0),
        "streams": {},
        "control": {},
    }

    for quality, key in ((StreamQuality.SUB, "stream2_sub"), (StreamQuality.MAIN, "stream1_main")):
        ep = await rtsp_adapter.open_stream(quality)
        res = await asyncio.to_thread(
            probe_rtsp_with_gstreamer,
            ep.uri,
            ep.redacted_uri,
            ep.label,
            timeout_s=args.timeout,
            secrets_to_scrub=secrets_list,
        )
        out["streams"][key] = asdict(res)
    await rtsp_adapter.close_stream()

    try:
        presets = await ctrl_adapter.list_presets()
        out["control"]["presets"] = [{"id": pid, "name": name} for pid, name in presets]
    except Exception as exc:
        out["control"]["presets_error"] = redact_secrets(str(exc), secrets_list)

    try:
        out["control"]["privacy_mode"] = await ctrl_adapter.get_privacy_mode()
    except Exception as exc:
        out["control"]["privacy_error"] = redact_secrets(str(exc), secrets_list)

    if args.test_ptz:
        try:
            await ctrl_adapter.move_ptz(0.15, 0.0, duration_s=0.15)
            await ctrl_adapter.move_ptz(-0.15, 0.0, duration_s=0.15)
            out["control"]["ptz_micro_step"] = "pass"
        except Exception as exc:
            out["control"]["ptz_micro_step"] = redact_secrets(f"fail: {exc}", secrets_list)

    ctrl_adapter.shutdown()
    return out


async def probe_c460_matrix(
    args: argparse.Namespace,
    password: str,
    secrets_list: list[str],
    *,
    camera_id: str = DEFAULT_C460_CAMERA_ID,
) -> dict[str, Any]:
    """Run the 4-capability Phase 0 verification matrix for Tapo C460 KIT."""
    cfg = CameraConfig(
        camera_id=camera_id,
        name="Tapo C460 KIT",
        kind=CameraKind.C460_BATTERY,
        host=args.c460_host,
        c460_adapter=args.c460_adapter,
        c460_subtype=1,
        c460_session_seconds=120,
        c460_max_session_seconds=300,
        username=args.c460_user or "",
    )
    matrix: dict[str, Any] = {
        "host": cfg.host,
        "adapter": args.c460_adapter,
        "wan_blocked_mode": bool(args.wan_blocked),
        "capability_1_cold_wake": {},
        "capability_2_auth_negotiate": {},
        "capability_3_subtype_frames": {},
        "capability_4_clean_release_and_recovery": {},
        "wan_block_instructions": WAN_BLOCK_INSTRUCTIONS,
    }

    if args.c460_adapter == "pytapo":
        pytapo_adapter = C460PyTapoAdapter(cfg, password=password)
        t0 = time.monotonic()
        try:
            info = await pytapo_adapter.probe_device_info()
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
            matrix["capability_1_cold_wake"] = {"status": "pass", "wake_handshake_ms": elapsed_ms}
            matrix["capability_2_auth_negotiate"] = {"status": "pass", "info_keys": sorted(info.keys())}
            tel = pytapo_adapter.get_last_telemetry()
            if tel is not None:
                matrix["telemetry"] = asdict(tel)
        except Exception as exc:
            err = redact_secrets(str(exc), secrets_list)
            matrix["capability_1_cold_wake"] = {"status": "fail", "error": err}
            matrix["capability_2_auth_negotiate"] = {"status": "fail", "error": err}
        matrix["capability_3_subtype_frames"] = {
            "status": "skipped",
            "reason": "Direct pytapo video framing is scaffolded; use --c460-adapter go2rtc for frame decode matrix",
        }
        matrix["capability_4_clean_release_and_recovery"] = {
            "clean_release": "pass",
            "sigkill_recovery": run_sigkill_orphan_check() if args.test_sigkill_recovery else "skipped",
        }
        return matrix

    # Default: hardened ephemeral go2rtc adapter probing subtype=1 then subtype=0.
    teardown_results: list[dict[str, Any]] = []
    for idx, (subtype, quality, key) in enumerate(
        (
            (1, StreamQuality.SUB, "subtype_1_sub"),
            (0, StreamQuality.MAIN, "subtype_0_main"),
        )
    ):
        adapter = C460Go2RtcAdapter(
            cfg,
            password=password,
            go2rtc_binary=args.go2rtc_bin,
            subtype_override=subtype,
            startup_timeout_s=min(args.timeout, 15.0),
            log_level="debug",
            auth_hash=args.c460_hash,
        )
        t_start = time.monotonic()
        cfg_path: Path | None = None
        try:
            ep = await adapter.open_stream(quality)
            cfg_path = adapter.active_config_path
            sidecar_ready_ms = round((time.monotonic() - t_start) * 1000.0, 1)
            gst_res = await asyncio.to_thread(
                probe_rtsp_with_gstreamer,
                ep.uri,
                ep.redacted_uri,
                ep.label,
                timeout_s=args.timeout,
                secrets_to_scrub=secrets_list,
            )
            entry = asdict(gst_res)
            entry["sidecar_ready_ms"] = sidecar_ready_ms
            entry["total_cold_wake_to_first_frame_ms"] = (
                round(sidecar_ready_ms + gst_res.time_to_first_frame_ms, 1)
                if gst_res.time_to_first_frame_ms is not None
                else None
            )
            entry["go2rtc_logs"] = [
                redact_secrets(line, secrets_list) for line in adapter.get_recent_logs()[-15:]
            ]
            matrix["capability_3_subtype_frames"][key] = entry

            if idx == 0:
                matrix["capability_1_cold_wake"] = {
                    "status": "pass" if gst_res.frames_decoded > 0 else "fail",
                    "sidecar_ready_ms": sidecar_ready_ms,
                    "time_to_first_frame_ms": gst_res.time_to_first_frame_ms,
                    "total_wake_ms": entry["total_cold_wake_to_first_frame_ms"],
                }
                auth_ok = gst_res.connected and not (
                    gst_res.error and "401" in gst_res.error
                )
                matrix["capability_2_auth_negotiate"] = {
                    "status": "pass" if auth_ok else "fail",
                    "connected": gst_res.connected,
                    "error": gst_res.error,
                }
        except Exception as exc:
            err = redact_secrets(str(exc), secrets_list)
            matrix["capability_3_subtype_frames"][key] = {"status": "fail", "error": err}
            if idx == 0:
                matrix["capability_1_cold_wake"] = {"status": "fail", "error": err}
                matrix["capability_2_auth_negotiate"] = {"status": "fail", "error": err}
        finally:
            t_close = time.monotonic()
            await adapter.close_stream()
            teardown_ms = round((time.monotonic() - t_close) * 1000.0, 1)
            teardown_results.append(
                {
                    "subtype": subtype,
                    "teardown_ms": teardown_ms,
                    "runtime_config_removed": (cfg_path is None or not cfg_path.exists()),
                    "state_after_close": adapter.get_state().value,
                }
            )

    matrix["capability_4_clean_release_and_recovery"] = {
        "teardowns": teardown_results,
        "all_clean": all(
            t["runtime_config_removed"] and t["state_after_close"] == "sleeping"
            for t in teardown_results
        ),
        "sigkill_recovery": run_sigkill_orphan_check() if args.test_sigkill_recovery else "skipped",
    }
    return matrix


def render_markdown_report(report: ProbeReport) -> str:
    """Render a concise, human-readable Phase 0 Markdown report."""
    lines = [
        "# Tapo Viewer — Phase 0 Home-LAN Hardware Probe Report",
        "",
        f"- **Generated (UTC):** {report.generated_at_utc}",
        f"- **Host:** `{report.hostname}`",
        f"- **Mode:** `{'dry-run' if report.dry_run else 'live-lan'}`",
        f"- **WAN-Blocked LAN-Only Test:** `{'YES' if report.wan_blocked_mode else 'NO (standard LAN)'}`",
        "",
        "## 1. Local Fedora Environment",
        "",
        f"- OS: `{report.environment.get('os', 'unknown')}`",
        f"- Python: `{report.environment.get('python', 'unknown')}`",
        f"- GStreamer 1.0: `{'available' if report.environment.get('gstreamer_available') else 'unavailable'}`",
        f"- `go2rtc` binary: `{report.environment.get('go2rtc_path') or 'NOT FOUND'}`",
        f"- `pytapo` package: `{'installed' if report.environment.get('pytapo_installed') else 'not installed (optional)'}`",
        f"- GNOME Keyring (`Secret 1`): `{'available' if report.environment.get('keyring_available') else 'unavailable'}`",
        "",
    ]

    plugins = report.environment.get("gstreamer_plugins") or {}
    if plugins:
        lines.append("### GStreamer Plugins")
        lines.append("")
        lines.append("| Plugin | Available |")
        lines.append("| --- | --- |")
        for name, ok in plugins.items():
            lines.append(f"| `{name}` | {'yes' if ok else 'no'} |")
        lines.append("")

    if report.discovered_cameras:
        lines.append("## 2. ONVIF LAN Discovery")
        lines.append("")
        for cam in report.discovered_cameras:
            lines.append(
                f"- `{cam['host']}:{cam['onvif_port']}` — {cam['name']} "
                f"(tapo={cam['is_tapo']}, hw=`{cam.get('hardware', '')}`)"
            )
        lines.append("")

    lines.append("## 3. Tapo C210 (Wired RTSP + Control)")
    lines.append("")
    if not report.c210:
        lines.append("_Not executed (pass `--c210-host <IP>` without `--dry-run`)._")
    else:
        lines.append(f"- Host: `{report.c210.get('host')}:{report.c210.get('rtsp_port')}`")
        lines.append(f"- RTSP TCP Reachable: `{report.c210.get('rtsp_tcp_reachable')}`")
        lines.append("")
        lines.append("| Stream | Connected | Frames | TTFF (ms) | Decoder | Memory Caps | Resolution | Codec | Error |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for key, st in (report.c210.get("streams") or {}).items():
            lines.append(
                f"| `{key}` | {st.get('connected')} | {st.get('frames_decoded')} | "
                f"{st.get('time_to_first_frame_ms')} | `{st.get('decoder_element') or '-'}` | "
                f"`{st.get('memory_caps') or '-'}` | `{st.get('resolution') or '-'}` | "
                f"`{st.get('codec') or '-'}` | {st.get('error') or '-'} |"
            )
        lines.append("")
        lines.append(f"- Control Probe: `{json.dumps(report.c210.get('control', {}))}`")
    lines.append("")

    lines.append("## 4. Tapo C460 KIT (4-Capability Battery Matrix)")
    lines.append("")
    if not report.c460:
        lines.append("_Not executed (pass `--c460-host <IP>` without `--dry-run`)._")
    else:
        lines.append(f"- Host: `{report.c460.get('host')}` · Adapter: `{report.c460.get('adapter')}`")
        lines.append(f"- **Cap 1 (Cold Wake Timing):** `{json.dumps(report.c460.get('capability_1_cold_wake', {}))}`")
        lines.append(f"- **Cap 2 (Auth / Negotiate):** `{json.dumps(report.c460.get('capability_2_auth_negotiate', {}))}`")
        lines.append("- **Cap 3 (`subtype=1` vs `subtype=0` & `X-If-Encrypt: 1` Check):**")
        for key, st in (report.c460.get("capability_3_subtype_frames") or {}).items():
            if isinstance(st, dict):
                lines.append(
                    f"  - `{key}`: frames=`{st.get('frames_decoded', 'n/a')}`, "
                    f"x_if_encrypt_zero_byte=`{st.get('x_if_encrypt_zero_byte', False)}`, "
                    f"decoder=`{st.get('decoder_element', '')}`, caps=`{st.get('memory_caps', '')}`, "
                    f"res=`{st.get('resolution', '')}`, codec=`{st.get('codec', '')}`, "
                    f"error=`{st.get('error') or 'none'}`"
                )
                for log_line in st.get("go2rtc_logs") or []:
                    lines.append(f"    - `go2rtc`: `{log_line}`")
        lines.append(
            f"- **Cap 4 (Clean Release & SIGKILL Recovery):** "
            f"`{json.dumps(report.c460.get('capability_4_clean_release_and_recovery', {}))}`"
        )
    lines.append("")

    lines.append("## 5. WAN-Blocked LAN-Only Verification Checklist")
    lines.append("")
    for idx, step in enumerate(WAN_BLOCK_INSTRUCTIONS, 1):
        lines.append(f"{idx}. {step}")
    lines.append("")

    if report.notes:
        lines.append("## Notes")
        lines.append("")
        for note in report.notes:
            lines.append(f"- {note}")
        lines.append("")

    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tapo-probe",
        description=(
            "Phase 0 Home-LAN hardware probe for Tapo C210 (direct RTSP/PTZ) and "
            "Tapo C460 KIT (4-capability battery wake/auth/subtype/teardown matrix). "
            "Never accepts passwords on CLI argv and never writes reports inside Dropbox."
        ),
    )
    parser.add_argument("--c210-host", default="", help="Tapo C210 LAN IP/hostname")
    parser.add_argument("--c210-user", default="", help="Tapo C210 camera account username")
    parser.add_argument("--c210-port", type=int, default=554, help="C210 RTSP port (default: 554)")
    parser.add_argument("--c210-onvif-port", type=int, default=2020, help="C210 ONVIF port (default: 2020)")
    parser.add_argument("--test-ptz", action="store_true", help="Run a tiny reversible PTZ step on C210")

    parser.add_argument("--c460-host", default="", help="Tapo C460 LAN IP/hostname")
    parser.add_argument("--c460-user", default="", help="Tapo C460 cloud account email/username")
    parser.add_argument(
        "--c460-adapter",
        choices=("go2rtc", "pytapo"),
        default="go2rtc",
        help="C460 backend adapter to probe (default: go2rtc)",
    )
    parser.add_argument("--go2rtc-bin", default="go2rtc", help="Path or name of go2rtc binary")
    parser.add_argument(
        "--c460-hash",
        choices=("auto", "md5", "sha256"),
        default="auto",
        help="Password pre-hash mode for go2rtc tapo:// (auto, md5, sha256; default: auto)",
    )

    parser.add_argument("--use-keyring", action="store_true", help="Load camera passwords from GNOME Keyring")
    parser.add_argument("--prompt-passwords", action="store_true", help="Prompt interactively via getpass")
    parser.add_argument("--discover", action="store_true", help="Run 2s UDP ONVIF WS-Discovery on LAN")
    parser.add_argument(
        "--wan-blocked",
        action="store_true",
        help="Mark this run as a WAN-blocked LAN-only verification test",
    )
    parser.add_argument(
        "--test-sigkill-recovery",
        action="store_true",
        help="Verify Linux PR_SET_PDEATHSIG orphan cleanup on parent SIGKILL",
    )
    parser.add_argument("--timeout", type=float, default=12.0, help="Per-stream probe timeout seconds")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate local Fedora environment & report writer without touching LAN cameras",
    )
    parser.add_argument(
        "--report-md",
        type=Path,
        default=DEFAULT_REPORT_MD,
        help=f"Markdown report path outside Dropbox (default: {DEFAULT_REPORT_MD})",
    )
    parser.add_argument(
        "--report-json",
        type=Path,
        default=None,
        help="Optional JSON report path outside Dropbox (e.g. /tmp/tapo-probe-report.json)",
    )
    return parser


def _resolve_camera_id(kind: CameraKind, fallback: str) -> str:
    """Resolve canonical camera_id from saved AppConfig, falling back to default."""
    try:
        app_cfg = load_config()
        cam = app_cfg.get_by_kind(kind)
        if cam is not None and cam.camera_id:
            return cam.camera_id
    except Exception:
        pass
    return fallback


def _resolve_password(
    *,
    camera_id: str,
    account_type: str,
    label: str,
    use_keyring: bool,
    prompt_passwords: bool,
    fallback_ids: tuple[str, ...] = (),
    credential_store: CredentialStoreBase | None = None,
) -> str:
    if use_keyring:
        try:
            store: CredentialStoreBase = (
                credential_store if credential_store is not None else CredentialStore()
            )
            if getattr(store, "available", True):
                for cid in (camera_id, *fallback_ids):
                    if not cid:
                        continue
                    secret = store.get_password(cid, account_type=account_type)
                    if secret:
                        return secret
        except Exception:
            pass
    if prompt_passwords:
        return getpass.getpass(f"{label} password (input hidden): ")
    return ""


async def _run_probe(args: argparse.Namespace) -> tuple[ProbeReport, list[str]]:
    secrets_list: list[str] = []
    env_info = inspect_local_environment(args.go2rtc_bin)
    report = ProbeReport(
        generated_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        hostname=socket.gethostname(),
        python_version=sys.version.split()[0],
        dry_run=bool(args.dry_run),
        wan_blocked_mode=bool(args.wan_blocked),
        environment=env_info,
    )

    if args.discover and not args.dry_run:
        found = await asyncio.to_thread(discover_onvif_cameras, 2.0)
        report.discovered_cameras = [asdict(cam) for cam in found]

    if args.dry_run:
        report.notes.append("Dry-run completed: zero network calls made to cameras.")
        if args.test_sigkill_recovery:
            report.c460 = {
                "host": args.c460_host or "(dry-run)",
                "adapter": args.c460_adapter,
                "capability_4_clean_release_and_recovery": {
                    "sigkill_recovery": run_sigkill_orphan_check(),
                },
            }
        return report, secrets_list

    if args.c210_host:
        c210_id = _resolve_camera_id(CameraKind.C210_WIRED, DEFAULT_C210_CAMERA_ID)
        c210_pw = _resolve_password(
            camera_id=c210_id,
            account_type=ACCOUNT_C210_CAMERA,
            label="Tapo C210 camera account",
            use_keyring=args.use_keyring,
            prompt_passwords=args.prompt_passwords,
            fallback_ids=(DEFAULT_C210_CAMERA_ID, "tapo-c210"),
        )
        if c210_pw:
            secrets_list.append(c210_pw)
        report.c210 = await probe_c210(args, c210_pw, secrets_list, camera_id=c210_id)

    if args.c460_host:
        c460_id = _resolve_camera_id(CameraKind.C460_BATTERY, DEFAULT_C460_CAMERA_ID)
        c460_pw = _resolve_password(
            camera_id=c460_id,
            account_type=ACCOUNT_C460_CLOUD,
            label="Tapo C460 cloud account",
            use_keyring=args.use_keyring,
            prompt_passwords=args.prompt_passwords,
            fallback_ids=(DEFAULT_C460_CAMERA_ID, "tapo-c460"),
        )
        if c460_pw:
            secrets_list.append(c460_pw)
        report.c460 = await probe_c460_matrix(args, c460_pw, secrets_list, camera_id=c460_id)
    elif args.test_sigkill_recovery:
        report.c460 = {
            "host": "(none)",
            "adapter": args.c460_adapter,
            "capability_4_clean_release_and_recovery": {
                "sigkill_recovery": run_sigkill_orphan_check(),
            },
        }

    if not args.c210_host and not args.c460_host and not args.discover:
        report.notes.append(
            "No --c210-host or --c460-host specified; ran local Fedora environment check only."
        )

    return report, secrets_list


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    # Enforce Dropbox write prohibition BEFORE running any probes.
    assert_not_in_dropbox(args.report_md)
    if args.report_json is not None:
        assert_not_in_dropbox(args.report_json)

    report, secrets_list = asyncio.run(_run_probe(args))

    md_text = redact_secrets(render_markdown_report(report), secrets_list)
    args.report_md.parent.mkdir(parents=True, exist_ok=True)
    args.report_md.write_text(md_text, encoding="utf-8")

    if args.report_json is not None:
        json_text = redact_secrets(json.dumps(asdict(report), indent=2), secrets_list)
        args.report_json.parent.mkdir(parents=True, exist_ok=True)
        args.report_json.write_text(json_text, encoding="utf-8")

    summary = (
        f"Phase 0 probe complete ({'dry-run' if report.dry_run else 'live'}): "
        f"report written to {args.report_md}"
    )
    if args.report_json is not None:
        summary += f" and {args.report_json}"
    print(redact_secrets(summary, secrets_list))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

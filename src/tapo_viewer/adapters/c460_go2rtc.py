"""On-demand hardened ``go2rtc`` adapter for Tapo C460 KIT (battery + solar).

Security & battery invariants:
- Spawns ``go2rtc`` ONLY when ``open_stream()`` is explicitly invoked.
- Writes an ephemeral ``0600`` YAML config under ``/run/user/$UID/tapo-viewer/``
  via ``write_private_runtime_file`` (never inside Dropbox).
- NEVER passes passwords or Tapo URIs on process ``argv``.
- Disables all unused ``go2rtc`` listeners (no HTTP API, no WebUI, no metrics,
  no WebRTC, no RTMP) and binds RTSP strictly to ``127.0.0.1:<ephemeral_port>``.
- Supervises the child with ``ManagedSubprocess`` (``start_new_session=True``,
  Linux ``PR_SET_PDEATHSIG(SIGKILL)``, hard max-lifetime watchdog, and full
  process-group kill + runtime config unlink on ``close_stream()``).
- Defaults to ``subtype=1`` to avoid the Tapo ``X-If-Encrypt: 1`` zero-byte
  issue (#2201), while allowing ``subtype=0`` when high-res main stream is
  explicitly requested or probed.
"""

from __future__ import annotations

import asyncio
from collections import deque
import hashlib
import logging
import re
import secrets
import shutil
import socket
import threading
import time
from pathlib import Path
from urllib.parse import quote

from tapo_viewer.contracts import (
    CameraConfig,
    CameraState,
    SessionTelemetry,
    StreamAdapter,
    StreamEndpoint,
    StreamQuality,
)
from tapo_viewer.platform.keyring import (
    ACCOUNT_C460_CLOUD,
    CredentialStoreBase,
    redact_secrets,
)
from tapo_viewer.platform.process import ManagedSubprocess, write_private_runtime_file

logger = logging.getLogger(__name__)


def _yaml_double_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _format_host(host: str) -> str:
    cleaned = host.strip()
    if not cleaned:
        raise ValueError("C460 host must not be empty")
    if ":" in cleaned and not cleaned.startswith("["):
        return f"[{cleaned}]"
    return cleaned


def allocate_ephemeral_loopback_port() -> int:
    """Reserve an available ephemeral TCP port on ``127.0.0.1``."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return int(sock.getsockname()[1])


_PREHASHED_HEX_RE = re.compile(r"^[0-9A-Fa-f]{32}$|^[0-9A-Fa-f]{64}$")


def build_go2rtc_tapo_source(
    host: str,
    *,
    password: str,
    username: str = "",
    subtype: int = 1,
    auth_hash: str = "auto",
) -> tuple[str, str]:
    """Build ``(raw_tapo_uri, redacted_tapo_uri)`` for go2rtc's ``tapo://`` source.

    In ``go2rtc`` (``pkg/tapo/client.go``), the Tapo protocol ONLY auto-hashes
    a plain Tapo Cloud password (MD5 / SHA256 + AES-CBC decryption) when the
    username component is omitted: ``tapo://<cloud-password>@host?subtype=1``.
    Passing a Tapo Cloud email as username breaks auth. The ``admin:<hash>``
    form is used when ``auth_hash`` is ``"md5"`` or ``"sha256"``, or when
    ``username == "admin"`` and ``password`` is already a 32-char (MD5) or
    64-char (SHA256) hex digest.

    ``subtype=1`` is the default (720p sub-stream, avoiding ``X-If-Encrypt: 1``
    issue #2201 on newer Tapo battery firmware); ``subtype=0`` requests main 4K.
    """
    if subtype not in (0, 1):
        raise ValueError(f"Tapo subtype must be 0 or 1, got {subtype!r}")
    if auth_hash not in ("auto", "md5", "sha256"):
        raise ValueError(f"auth_hash must be 'auto', 'md5', or 'sha256', got {auth_hash!r}")
    formatted_host = _format_host(host)
    if not password:
        raise ValueError("C460 cloud/device password is required to open go2rtc Tapo stream")

    enc_pass = quote(password, safe="")
    cleaned_user = username.strip()
    if auth_hash == "md5":
        digest = hashlib.md5(password.encode("utf-8")).hexdigest().upper()
        raw = f"tapo://admin:{digest}@{formatted_host}?subtype={subtype}"
    elif auth_hash == "sha256":
        digest = hashlib.sha256(password.encode("utf-8")).hexdigest().upper()
        raw = f"tapo://admin:{digest}@{formatted_host}?subtype={subtype}"
    elif cleaned_user.lower() == "admin" and _PREHASHED_HEX_RE.match(password):
        raw = f"tapo://admin:{password.upper()}@{formatted_host}?subtype={subtype}"
    else:
        raw = f"tapo://{enc_pass}@{formatted_host}?subtype={subtype}"
    redacted = f"tapo://***:***@{formatted_host}?subtype={subtype}"
    return raw, redacted


def render_go2rtc_config(
    *,
    rtsp_port: int,
    stream_name: str,
    tapo_source_uri: str,
    log_level: str = "warn",
) -> str:
    """Render a hardened, loopback-only ``go2rtc`` YAML config.

    Explicitly disables ``api`` (REST/WebUI/metrics), ``webrtc``, and ``rtmp``,
    binding only ``rtsp`` to ``127.0.0.1:<rtsp_port>``.
    """
    if rtsp_port <= 0 or rtsp_port > 65535:
        raise ValueError(f"Invalid loopback RTSP port: {rtsp_port}")
    if not stream_name or "/" in stream_name or " " in stream_name:
        raise ValueError(f"Invalid go2rtc stream name: {stream_name!r}")
    safe_level = log_level if log_level in {"trace", "debug", "info", "warn", "error"} else "warn"

    lines = [
        "# Ephemeral Tapo Viewer C460 sidecar configuration (0600 runtime-only)",
        "api:",
        '  listen: ""',
        "rtmp:",
        '  listen: ""',
        "webrtc:",
        '  listen: ""',
        "rtsp:",
        f"  listen: {_yaml_double_quote(f'127.0.0.1:{rtsp_port}')}",
        "log:",
        f"  level: {safe_level}",
        "streams:",
        f"  {stream_name}:",
        f"    - {_yaml_double_quote(tapo_source_uri)}",
        "",
    ]
    return "\n".join(lines)


class C460Go2RtcAdapter(StreamAdapter):
    """Replaceable on-demand ``go2rtc`` adapter for Tapo C460 KIT."""

    def __init__(
        self,
        config: CameraConfig,
        *,
        password: str | None = None,
        credential_store: CredentialStoreBase | None = None,
        account_type: str = ACCOUNT_C460_CLOUD,
        go2rtc_binary: str = "go2rtc",
        subtype_override: int | None = None,
        startup_timeout_s: float = 8.0,
        runtime_base_dir: Path | None = None,
        log_level: str = "warn",
        auth_hash: str = "auto",
    ) -> None:
        self._config = config
        self._explicit_password = password
        self._credential_store = credential_store
        self._account_type = account_type
        self._go2rtc_binary = go2rtc_binary
        self._subtype_override = subtype_override
        self._startup_timeout_s = max(0.5, float(startup_timeout_s))
        self._runtime_base_dir = runtime_base_dir
        self._log_level = log_level
        self._auth_hash = auth_hash

        self._state: CameraState = CameraState.SLEEPING
        self._proc: ManagedSubprocess | None = None
        self._config_path: Path | None = None
        self._last_telemetry: SessionTelemetry | None = None
        self._last_argv: list[str] = []
        self._log_lines: deque[str] = deque(maxlen=100)
        self._log_lock = threading.Lock()

    @property
    def last_argv(self) -> list[str]:
        """Inspectable argv from the most recent launch (never contains secrets)."""
        return list(self._last_argv)

    @property
    def active_config_path(self) -> Path | None:
        return self._config_path

    def _resolve_password(self) -> str:
        if self._explicit_password is not None:
            return self._explicit_password
        if self._credential_store is not None:
            stored = self._credential_store.get_password(
                self._config.camera_id,
                account_type=self._account_type,
            )
            if stored:
                return stored
        return ""

    def _resolve_subtype(self, quality: StreamQuality) -> int:
        if self._subtype_override is not None:
            return self._subtype_override
        if quality == StreamQuality.MAIN:
            return 0
        # Default to config.c460_subtype (1 by default, avoiding X-If-Encrypt #2201).
        return 1 if self._config.c460_subtype not in (0, 1) else self._config.c460_subtype

    def _find_binary(self) -> str:
        candidate = Path(self._go2rtc_binary)
        if candidate.is_file():
            return str(candidate)
        resolved = shutil.which(self._go2rtc_binary)
        if not resolved and self._go2rtc_binary == "go2rtc":
            local_bin = Path.home() / ".local" / "bin" / "go2rtc"
            if local_bin.is_file():
                return str(local_bin)
        if not resolved:
            raise FileNotFoundError(
                f"go2rtc binary {self._go2rtc_binary!r} not found in PATH. "
                "Install go2rtc (e.g. ~/.local/bin/go2rtc) or configure --go2rtc-bin."
            )
        return resolved

    def _start_log_drain(self, proc: ManagedSubprocess, password: str) -> None:
        """Drain go2rtc stdout/stderr pipes into a bounded redacted ring buffer."""
        raw_proc = proc.process
        if raw_proc is None:
            return

        def _drain(stream) -> None:
            try:
                for raw_line in iter(stream.readline, b""):
                    text = raw_line.decode("utf-8", errors="replace").strip()
                    if not text:
                        continue
                    safe_line = redact_secrets(text, [password])
                    with self._log_lock:
                        self._log_lines.append(safe_line)
            except (OSError, ValueError):
                pass

        for stream in (raw_proc.stdout, raw_proc.stderr):
            if stream is not None:
                t = threading.Thread(target=_drain, args=(stream,), daemon=True)
                t.start()

    def get_recent_logs(self) -> list[str]:
        """Return recent redacted go2rtc stdout/stderr lines."""
        with self._log_lock:
            return list(self._log_lines)

    async def _wait_for_loopback_rtsp(
        self,
        port: int,
        proc: ManagedSubprocess,
        password: str,
    ) -> None:
        deadline = time.monotonic() + self._startup_timeout_s
        while time.monotonic() < deadline:
            if not proc.is_running:
                await asyncio.sleep(0.05)
                recent = self.get_recent_logs()
                safe_err = redact_secrets("\n".join(recent).strip(), [password])
                raise RuntimeError(
                    f"go2rtc exited early (rc={proc.returncode})"
                    + (f": {safe_err}" if safe_err else "")
                )

            def _try_connect() -> bool:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        return True
                except OSError:
                    return False

            if await asyncio.to_thread(_try_connect):
                return
            await asyncio.sleep(0.1)

        raise TimeoutError(
            f"go2rtc loopback RTSP listener on 127.0.0.1:{port} did not become ready "
            f"within {self._startup_timeout_s:.1f}s"
        )

    async def open_stream(self, quality: StreamQuality = StreamQuality.SUB) -> StreamEndpoint:
        """Spawn ephemeral ``go2rtc`` on loopback RTSP and return its local endpoint."""
        # Always tear down any prior process before starting a fresh one.
        if self._proc is not None:
            await self.close_stream()

        self._state = CameraState.WAKING
        password = self._resolve_password()
        subtype = self._resolve_subtype(quality)
        binary = self._find_binary()

        tapo_uri, redacted_tapo = build_go2rtc_tapo_source(
            self._config.host,
            password=password,
            username=self._config.username,
            subtype=subtype,
            auth_hash=self._auth_hash,
        )
        port = allocate_ephemeral_loopback_port()
        stream_name = "c460"
        yaml_content = render_go2rtc_config(
            rtsp_port=port,
            stream_name=stream_name,
            tapo_source_uri=tapo_uri,
            log_level=self._log_level,
        )

        config_name = f"go2rtc-{self._config.camera_id}-{secrets.token_hex(6)}.yaml"
        config_path = write_private_runtime_file(
            config_name,
            yaml_content,
            base_dir=self._runtime_base_dir,
        )
        # Hard OS-level watchdog slightly above the session hard cap.
        watchdog_seconds = float(self._config.c460_max_session_seconds) + 30.0
        # NEVER pass secrets on argv — pass only the 0600 runtime config path.
        argv = [binary, "-config", str(config_path)]
        self._last_argv = list(argv)

        proc = ManagedSubprocess(
            argv,
            max_lifetime_seconds=watchdog_seconds,
            grace_seconds=2.0,
            cleanup_files=(config_path,),
        )
        self._proc = proc
        self._config_path = config_path

        with self._log_lock:
            self._log_lines.clear()

        try:
            proc.start()
            self._start_log_drain(proc, password)
            await self._wait_for_loopback_rtsp(port, proc, password)
        except BaseException as exc:
            self.close_sync()
            self._state = CameraState.ERROR
            if isinstance(exc, asyncio.CancelledError):
                raise
            safe_msg = redact_secrets(str(exc), [password])
            raise RuntimeError(safe_msg) from None

        local_rtsp_uri = f"rtsp://127.0.0.1:{port}/{stream_name}"
        label = (
            f"{self._config.name} · 4K Main (subtype=0)"
            if subtype == 0
            else f"{self._config.name} · 720p Sub (subtype=1)"
        )
        self._state = CameraState.LIVE
        logger.debug(
            "C460 go2rtc started on %s (upstream %s)",
            local_rtsp_uri,
            redacted_tapo,
        )
        return StreamEndpoint(
            uri=local_rtsp_uri,
            is_gst_pipeline=False,
            quality=quality,
            label=label,
            redacted_uri=local_rtsp_uri,
        )

    def close_sync(self) -> None:
        """Synchronously terminate the ``go2rtc`` process group and unlink config."""
        proc = self._proc
        cfg_path = self._config_path
        self._proc = None
        self._config_path = None
        self._state = CameraState.STOPPING
        try:
            if proc is not None:
                proc.terminate(grace_seconds=2.0)
            elif cfg_path is not None:
                cfg_path.unlink(missing_ok=True)
        finally:
            self._state = CameraState.SLEEPING

    async def close_stream(self) -> None:
        """Terminate the ``go2rtc`` process group and remove the ``0600`` config."""
        await asyncio.to_thread(self.close_sync)

    def get_state(self) -> CameraState:
        if self._proc is not None and not self._proc.is_running and self._state == CameraState.LIVE:
            self._state = CameraState.ERROR
        return self._state

    def get_last_telemetry(self) -> SessionTelemetry | None:
        return self._last_telemetry


__all__ = [
    "C460Go2RtcAdapter",
    "allocate_ephemeral_loopback_port",
    "build_go2rtc_tapo_source",
    "render_go2rtc_config",
]

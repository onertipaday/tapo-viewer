"""TOML application configuration (strictly non-secret metadata only).

Passwords, API tokens, and credentials MUST NEVER be serialized into
``config.toml``. They live exclusively in GNOME Keyring via
:mod:`tapo_viewer.platform.keyring`.
"""

from __future__ import annotations

import os
import secrets
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tapo_viewer.contracts import CameraConfig, CameraKind
from tapo_viewer.platform.paths import assert_not_in_dropbox, config_file

_FORBIDDEN_KEY_SUBSTRINGS = ("password", "passwd", "secret", "token", "apikey", "api_key")


def _has_forbidden_host_chars(host: str) -> bool:
    """Return True if ``host`` contains URI/credential characters (not a bare IP/hostname)."""
    return "://" in host or "@" in host or "/" in host or any(ch.isspace() for ch in host)


def default_cameras() -> list[CameraConfig]:
    """Return sensible first-run two-camera configuration (C210 Indoor + C460 Outdoor)."""
    return [
        CameraConfig(
            camera_id="c210_indoor",
            name="Tapo C210 · Indoor",
            kind=CameraKind.C210_WIRED,
            host="",
            rtsp_port=554,
            onvif_port=2020,
            c460_adapter="none",
            c460_subtype=1,
            c460_session_seconds=120,
            c460_max_session_seconds=600,
            username="",
        ),
        CameraConfig(
            camera_id="c460_outdoor",
            name="Tapo C460 KIT · Outdoor",
            kind=CameraKind.C460_BATTERY,
            host="",
            rtsp_port=554,
            onvif_port=2020,
            c460_adapter="mock",
            c460_subtype=1,
            c460_session_seconds=120,
            c460_max_session_seconds=600,
            username="",
        ),
    ]


@dataclass
class AppConfig:
    """Top-level persistent application configuration (non-secret fields only)."""

    cameras: list[CameraConfig] = field(default_factory=default_cameras)
    dark_mode: bool = True
    muted_by_default: bool = True
    compact_mode: bool = False
    default_c460_seconds: int = 120
    mock_mode: bool = False
    mock_scenario: str = "normal"
    connection_mode: str = "auto"
    cloud_email: str = ""
    home_wifi_ssid: str = ""
    auto_privacy_c210_at_home: bool = False

    def get_camera(self, camera_id: str) -> CameraConfig | None:
        """Return camera config matching ``camera_id``, if present."""
        for cam in self.cameras:
            if cam.camera_id == camera_id:
                return cam
        return None

    def get_by_kind(self, kind: CameraKind) -> CameraConfig | None:
        """Return the first camera matching ``kind``, if present."""
        for cam in self.cameras:
            if cam.kind == kind:
                return cam
        return None

    def upsert_camera(self, camera: CameraConfig) -> None:
        """Replace an existing camera with the same ``camera_id`` or append it."""
        for idx, existing in enumerate(self.cameras):
            if existing.camera_id == camera.camera_id:
                self.cameras[idx] = camera
                return
        self.cameras.append(camera)


def _toml_escape_str(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\b", "\\b")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
        .replace("\f", "\\f")
        .replace("\r", "\\r")
    )
    return f'"{escaped}"'


def _toml_format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return _toml_escape_str(value)
    raise TypeError(f"Unsupported TOML value type: {type(value).__name__}")


def _sanitize_host(host: str) -> str:
    cleaned = host.strip()
    if cleaned and _has_forbidden_host_chars(cleaned):
        raise ValueError(
            "Camera host must be a bare IP/hostname and must never contain URI schemes, paths, or credentials"
        )
    return cleaned


def _serialize_config(cfg: AppConfig) -> str:
    lines: list[str] = [
        "# Tapo Viewer configuration (non-secret settings only).",
        "# Passwords are stored exclusively in GNOME Keyring (libsecret).",
        "",
        "[app]",
        f"dark_mode = {_toml_format_value(bool(cfg.dark_mode))}",
        f"muted_by_default = {_toml_format_value(bool(cfg.muted_by_default))}",
        f"compact_mode = {_toml_format_value(bool(cfg.compact_mode))}",
        f"default_c460_seconds = {_toml_format_value(max(15, int(cfg.default_c460_seconds)))}",
        f"mock_mode = {_toml_format_value(bool(cfg.mock_mode))}",
        f"mock_scenario = {_toml_format_value(str(cfg.mock_scenario or 'normal'))}",
        f"connection_mode = {_toml_format_value(str(cfg.connection_mode if cfg.connection_mode in ('auto', 'lan', 'cloud') else 'auto'))}",
        f"cloud_email = {_toml_format_value(str(cfg.cloud_email or '').strip())}",
        f"home_wifi_ssid = {_toml_format_value(str(cfg.home_wifi_ssid or '').strip())}",
        f"auto_privacy_c210_at_home = {_toml_format_value(bool(cfg.auto_privacy_c210_at_home))}",
    ]

    for cam in cfg.cameras:
        host = _sanitize_host(cam.host)
        session_s = max(15, int(cam.c460_session_seconds))
        max_session_s = max(session_s, int(cam.c460_max_session_seconds))
        # Allowlist only non-secret CameraConfig fields; never serialize passwords.
        cam_fields: list[tuple[str, Any]] = [
            ("camera_id", str(cam.camera_id)),
            ("name", str(cam.name)),
            ("kind", str(cam.kind.value if isinstance(cam.kind, CameraKind) else cam.kind)),
            ("host", host),
            ("rtsp_port", int(cam.rtsp_port)),
            ("onvif_port", int(cam.onvif_port)),
            ("c460_adapter", str(cam.c460_adapter)),
            ("c460_subtype", int(cam.c460_subtype)),
            ("c460_session_seconds", session_s),
            ("c460_max_session_seconds", max_session_s),
            ("username", str(cam.username)),
        ]
        lines.append("")
        lines.append("[[cameras]]")
        for key, val in cam_fields:
            if any(bad in key.lower() for bad in _FORBIDDEN_KEY_SUBSTRINGS):
                raise ValueError(f"Refusing to serialize forbidden secret key: {key}")
            lines.append(f"{key} = {_toml_format_value(val)}")

    lines.append("")
    return "\n".join(lines)


def _parse_camera(raw: dict[str, Any]) -> CameraConfig:
    raw_kind = str(raw.get("kind", CameraKind.C210_WIRED.value))
    try:
        kind = CameraKind(raw_kind)
    except ValueError:
        kind = CameraKind.C460_BATTERY if "460" in raw_kind else CameraKind.C210_WIRED

    session_s = max(15, int(raw.get("c460_session_seconds", 120)))
    max_session_s = max(session_s, int(raw.get("c460_max_session_seconds", 600)))
    host = str(raw.get("host", "")).strip()
    if host and _has_forbidden_host_chars(host):
        host = ""

    return CameraConfig(
        camera_id=str(raw.get("camera_id", "camera")),
        name=str(raw.get("name", "Tapo Camera")),
        kind=kind,
        host=host,
        rtsp_port=int(raw.get("rtsp_port", 554)),
        onvif_port=int(raw.get("onvif_port", 2020)),
        c460_adapter=str(raw.get("c460_adapter", "mock")),
        c460_subtype=int(raw.get("c460_subtype", 1)),
        c460_session_seconds=session_s,
        c460_max_session_seconds=max_session_s,
        username=str(raw.get("username", "")),
    )


def load_config(path: Path | None = None) -> AppConfig:
    """Load :class:`AppConfig` from TOML, returning sensible defaults on first run."""
    target = Path(path).expanduser() if path is not None else config_file(create_dir=False)
    assert_not_in_dropbox(target)
    if not target.exists():
        return AppConfig()

    data = tomllib.loads(target.read_text(encoding="utf-8"))
    app_section = data.get("app", {})
    if not isinstance(app_section, dict):
        app_section = {}

    raw_cameras = data.get("cameras", [])
    cameras: list[CameraConfig] = []
    if isinstance(raw_cameras, list):
        for entry in raw_cameras:
            if isinstance(entry, dict):
                cameras.append(_parse_camera(entry))

    if not cameras:
        cameras = default_cameras()

    raw_conn_mode = str(app_section.get("connection_mode", "auto") or "auto").strip().lower()
    if raw_conn_mode not in ("auto", "lan", "cloud"):
        raw_conn_mode = "auto"

    return AppConfig(
        cameras=cameras,
        dark_mode=bool(app_section.get("dark_mode", True)),
        muted_by_default=bool(app_section.get("muted_by_default", True)),
        compact_mode=bool(app_section.get("compact_mode", False)),
        default_c460_seconds=max(15, int(app_section.get("default_c460_seconds", 120))),
        mock_mode=bool(app_section.get("mock_mode", False)),
        mock_scenario=str(app_section.get("mock_scenario", "normal") or "normal"),
        connection_mode=raw_conn_mode,
        cloud_email=str(app_section.get("cloud_email", "") or "").strip(),
        home_wifi_ssid=str(app_section.get("home_wifi_ssid", "") or "").strip(),
        auto_privacy_c210_at_home=bool(app_section.get("auto_privacy_c210_at_home", False)),
    )


def save_config(cfg: AppConfig, path: Path | None = None) -> Path:
    """Atomically write :class:`AppConfig` to TOML outside Dropbox (never secrets)."""
    target = Path(path).expanduser() if path is not None else config_file(create_dir=True)
    assert_not_in_dropbox(target)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    rendered = _serialize_config(cfg)
    # Round-trip sanity check with stdlib tomllib before replacing on disk.
    tomllib.loads(rendered)

    tmp_path = target.parent / f".{target.name}.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(tmp_path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(rendered.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        os.chmod(target, 0o600)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return target

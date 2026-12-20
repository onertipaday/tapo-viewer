"""Tapo C210 direct RTSP stream adapter and async PTZ/privacy control adapter.

Design invariants:
- C210 uses direct GStreamer RTSP (`stream2` for SUB, `stream1` for MAIN).
  It NEVER spawns `go2rtc` or any sidecar process.
- Credentials are resolved lazily from `CredentialStoreBase` (GNOME Keyring) or
  an explicit runtime password parameter; `CameraConfig` never stores passwords.
- Redacted URIs never contain raw or URL-encoded passwords.
- `C210ControlAdapter` runs all blocking `pytapo` / ONVIF SOAP calls on a
  dedicated single-thread executor so it never blocks the GTK main loop.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import secrets
import socket
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from tapo_viewer.contracts import (
    CameraConfig,
    CameraState,
    ControlAdapter,
    SessionTelemetry,
    StreamAdapter,
    StreamEndpoint,
    StreamQuality,
)
from tapo_viewer.platform.keyring import (
    ACCOUNT_C210_CAMERA,
    CredentialStoreBase,
    redact_secrets,
)

logger = logging.getLogger(__name__)


class ControlUnavailableError(RuntimeError):
    """Raised when a requested camera control feature is unavailable."""


def _format_host(host: str) -> str:
    cleaned = host.strip()
    if not cleaned:
        raise ValueError("Camera host must not be empty")
    if ":" in cleaned and not cleaned.startswith("["):
        return f"[{cleaned}]"
    return cleaned


def build_rtsp_uri(
    host: str,
    port: int,
    stream_path: str,
    username: str = "",
    password: str = "",
) -> tuple[str, str]:
    """Build ``(raw_uri, redacted_uri)`` with RFC 3986 URL-encoded credentials.

    ``redacted_uri`` NEVER contains the raw or URL-encoded password.
    """
    formatted_host = _format_host(host)
    if port <= 0 or port > 65535:
        raise ValueError(f"Invalid RTSP port: {port}")
    path = stream_path.lstrip("/")
    if not path:
        raise ValueError("RTSP stream path must not be empty")

    if username or password:
        enc_user = quote(username, safe="")
        enc_pass = quote(password, safe="")
        raw_uri = f"rtsp://{enc_user}:{enc_pass}@{formatted_host}:{port}/{path}"
        redacted_uri = f"rtsp://***:***@{formatted_host}:{port}/{path}"
    else:
        raw_uri = f"rtsp://{formatted_host}:{port}/{path}"
        redacted_uri = raw_uri

    return raw_uri, redacted_uri


class C210RtspAdapter(StreamAdapter):
    """Direct RTSP stream endpoint builder for wired Tapo C210 cameras.

    Maps ``StreamQuality.SUB`` -> ``stream2`` and ``StreamQuality.MAIN`` -> ``stream1``.
    No sidecar process is ever spawned for C210.
    """

    def __init__(
        self,
        config: CameraConfig,
        *,
        password: str | None = None,
        credential_store: CredentialStoreBase | None = None,
        account_type: str = ACCOUNT_C210_CAMERA,
    ) -> None:
        self._config = config
        self._explicit_password = password
        self._credential_store = credential_store
        self._account_type = account_type
        self._state: CameraState = CameraState.CONNECTING
        self._active_endpoint: StreamEndpoint | None = None

    @property
    def config(self) -> CameraConfig:
        return self._config

    @property
    def active_endpoint(self) -> StreamEndpoint | None:
        return self._active_endpoint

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

    def set_state(self, state: CameraState) -> None:
        """Allow player/UI layer to synchronize observed transport state."""
        self._state = state

    async def open_stream(self, quality: StreamQuality = StreamQuality.SUB) -> StreamEndpoint:
        """Return direct RTSP endpoint (``stream2`` for SUB, ``stream1`` for MAIN)."""
        stream_path = "stream1" if quality == StreamQuality.MAIN else "stream2"
        label = (
            f"{self._config.name} · Main (3MP HD)"
            if quality == StreamQuality.MAIN
            else f"{self._config.name} · Sub (360p)"
        )
        password = self._resolve_password()
        raw_uri, redacted_uri = build_rtsp_uri(
            host=self._config.host,
            port=self._config.rtsp_port,
            stream_path=stream_path,
            username=self._config.username,
            password=password,
        )
        endpoint = StreamEndpoint(
            uri=raw_uri,
            is_gst_pipeline=False,
            quality=quality,
            label=label,
            redacted_uri=redacted_uri,
        )
        self._active_endpoint = endpoint
        self._state = CameraState.LIVE
        logger.debug("C210 direct RTSP endpoint prepared: %s", redacted_uri)
        return endpoint

    async def close_stream(self) -> None:
        """Clear active endpoint state (direct RTSP teardown is handled by GStreamer)."""
        self._state = CameraState.STOPPING
        self._active_endpoint = None
        self._state = CameraState.SLEEPING

    def get_state(self) -> CameraState:
        return self._state

    def get_last_telemetry(self) -> SessionTelemetry | None:
        # Wired mains-powered camera: no battery/solar telemetry.
        return None

    async def probe_tcp_reachable(self, timeout_s: float = 2.0) -> bool:
        """Non-authenticated TCP reachability probe on the C210 RTSP port."""
        host = self._config.host.strip()
        port = self._config.rtsp_port
        if not host:
            return False

        def _connect() -> bool:
            try:
                with socket.create_connection((host, port), timeout=timeout_s):
                    return True
            except OSError:
                return False

        return await asyncio.to_thread(_connect)


# ---------------------------------------------------------------------------
# Lightweight stdlib ONVIF SOAP PTZ client (zero third-party dependencies)
# ---------------------------------------------------------------------------

_SOAP_NS = "http://www.w3.org/2003/05/soap-envelope"
_WSSE_NS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
_WSU_NS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
_TPTZ_NS = "http://www.onvif.org/ver20/ptz/wsdl"
_TT_NS = "http://www.onvif.org/ver10/schema"
_PASS_DIGEST_TYPE = (
    "http://docs.oasis-open.org/wss/2004/01/"
    "oasis-200401-wss-username-token-profile-1.0#PasswordDigest"
)
_BASE64_ENC_TYPE = (
    "http://docs.oasis-open.org/wss/2004/01/"
    "oasis-200401-wss-soap-message-security-1.0#Base64Binary"
)


def _xml_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def _build_wsse_header(username: str, password: str) -> str:
    if not username and not password:
        return ""
    nonce_bytes = secrets.token_bytes(16)
    nonce_b64 = base64.b64encode(nonce_bytes).decode("ascii")
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest_raw = hashlib.sha1(
        nonce_bytes + created.encode("utf-8") + password.encode("utf-8")
    ).digest()
    digest_b64 = base64.b64encode(digest_raw).decode("ascii")
    return (
        f'<s:Header><Security s:mustUnderstand="1" xmlns="{_WSSE_NS}">'
        f"<UsernameToken>"
        f"<Username>{_xml_escape(username)}</Username>"
        f'<Password Type="{_PASS_DIGEST_TYPE}">{digest_b64}</Password>'
        f'<Nonce EncodingType="{_BASE64_ENC_TYPE}">{nonce_b64}</Nonce>'
        f'<Created xmlns="{_WSU_NS}">{created}</Created>'
        f"</UsernameToken></Security></s:Header>"
    )


def _build_soap_envelope(body_xml: str, username: str = "", password: str = "") -> bytes:
    header = _build_wsse_header(username, password)
    xml_text = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<s:Envelope xmlns:s="{_SOAP_NS}" xmlns:tptz="{_TPTZ_NS}" xmlns:tt="{_TT_NS}">'
        f"{header}<s:Body>{body_xml}</s:Body></s:Envelope>"
    )
    return xml_text.encode("utf-8")


def parse_onvif_presets_xml(xml_bytes: bytes) -> list[tuple[str, str]]:
    """Parse an ONVIF ``GetPresetsResponse`` SOAP payload into ``(token, name)`` pairs."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []
    presets: list[tuple[str, str]] = []
    for elem in root.iter():
        tag = elem.tag.split("}", 1)[-1]
        if tag != "Preset":
            continue
        token = (elem.attrib.get("token") or "").strip()
        name = ""
        for child in elem:
            child_tag = child.tag.split("}", 1)[-1]
            if child_tag == "Name" and child.text:
                name = child.text.strip()
                break
        if token:
            presets.append((token, name or f"Preset {token}"))
    return presets


class _OnvifSoapPtzClient:
    """Minimal stdlib ONVIF SOAP PTZ client targeting Tapo's port 2020 service."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        *,
        profile_token: str = "profile_1",
        timeout_s: float = 3.0,
    ) -> None:
        self._url = f"http://{_format_host(host)}:{port}/onvif/service"
        self._username = username
        self._password = password
        self._profile_token = profile_token
        self._timeout_s = timeout_s

    def _post_soap(self, action: str, body_xml: str) -> bytes:
        payload = _build_soap_envelope(body_xml, self._username, self._password)
        req = urllib.request.Request(
            self._url,
            data=payload,
            headers={
                "Content-Type": (
                    f'application/soap+xml; charset=utf-8; action="{_TPTZ_NS}/{action}"'
                ),
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout_s) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            detail = redact_secrets(f"ONVIF {action} HTTP {exc.code}", [self._password])
            raise RuntimeError(detail) from None
        except OSError as exc:
            detail = redact_secrets(f"ONVIF {action} transport error: {exc}", [self._password])
            raise RuntimeError(detail) from None

    def continuous_move(self, pan: float, tilt: float) -> None:
        body = (
            "<tptz:ContinuousMove>"
            f"<tptz:ProfileToken>{_xml_escape(self._profile_token)}</tptz:ProfileToken>"
            "<tptz:Velocity>"
            f'<tt:PanTilt x="{pan:.3f}" y="{tilt:.3f}"/>'
            "</tptz:Velocity>"
            "</tptz:ContinuousMove>"
        )
        self._post_soap("ContinuousMove", body)

    def stop(self) -> None:
        body = (
            "<tptz:Stop>"
            f"<tptz:ProfileToken>{_xml_escape(self._profile_token)}</tptz:ProfileToken>"
            "<tptz:PanTilt>true</tptz:PanTilt>"
            "<tptz:Zoom>false</tptz:Zoom>"
            "</tptz:Stop>"
        )
        self._post_soap("Stop", body)

    def get_presets(self) -> list[tuple[str, str]]:
        body = (
            "<tptz:GetPresets>"
            f"<tptz:ProfileToken>{_xml_escape(self._profile_token)}</tptz:ProfileToken>"
            "</tptz:GetPresets>"
        )
        raw = self._post_soap("GetPresets", body)
        return parse_onvif_presets_xml(raw)

    def goto_preset(self, preset_id: str) -> None:
        body = (
            "<tptz:GotoPreset>"
            f"<tptz:ProfileToken>{_xml_escape(self._profile_token)}</tptz:ProfileToken>"
            f"<tptz:PresetToken>{_xml_escape(preset_id)}</tptz:PresetToken>"
            "</tptz:GotoPreset>"
        )
        self._post_soap("GotoPreset", body)


class C210ControlAdapter(ControlAdapter):
    """In-process async control adapter for Tapo C210 (PTZ, presets, privacy).

    Prefers ``pytapo`` when installed (supporting PTZ, presets, AND physical lens
    privacy shutter) and falls back automatically to lightweight stdlib ONVIF
    SOAP over ``config.onvif_port`` (default 2020) for PTZ and presets when
    ``pytapo`` is absent. All blocking network calls execute on a dedicated
    worker thread so the GTK4/GLib main loop is never blocked.
    """

    def __init__(
        self,
        config: CameraConfig,
        *,
        password: str | None = None,
        credential_store: CredentialStoreBase | None = None,
        account_type: str = ACCOUNT_C210_CAMERA,
        timeout_s: float = 3.0,
        prefer_pytapo: bool = True,
        privacy_fallback: ControlAdapter | None = None,
    ) -> None:
        self._config = config
        self._explicit_password = password
        self._credential_store = credential_store
        self._account_type = account_type
        self._timeout_s = timeout_s
        self._prefer_pytapo = prefer_pytapo
        self._privacy_fallback = privacy_fallback
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="c210-ctrl")
        self._pytapo_client: Any | None = None
        self._pytapo_checked: bool = False
        self._pytapo_available: bool = False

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

    def _get_pytapo_client(self) -> Any | None:
        if not self._prefer_pytapo:
            return None
        if self._pytapo_client is not None:
            return self._pytapo_client
        if self._pytapo_checked and not self._pytapo_available:
            return None

        self._pytapo_checked = True
        try:
            from pytapo import Tapo  # type: ignore[import-not-found]
        except ImportError:
            self._pytapo_available = False
            logger.debug("Optional dependency 'pytapo' is not installed; using ONVIF SOAP fallback")
            return None

        self._pytapo_available = True
        password = self._resolve_password()
        try:
            self._pytapo_client = Tapo(
                self._config.host,
                self._config.username,
                password,
            )
        except Exception as exc:
            safe_msg = redact_secrets(str(exc), [password])
            logger.warning("pytapo client initialization failed (%s); falling back to ONVIF", safe_msg)
            self._pytapo_client = None
        return self._pytapo_client

    def _make_onvif_client(self) -> _OnvifSoapPtzClient:
        return _OnvifSoapPtzClient(
            host=self._config.host,
            port=self._config.onvif_port,
            username=self._config.username,
            password=self._resolve_password(),
            timeout_s=self._timeout_s,
        )

    async def _run_worker(self, fn: Any, *args: Any) -> Any:
        loop = asyncio.get_running_loop()
        password = self._resolve_password()
        try:
            return await loop.run_in_executor(self._executor, fn, *args)
        except ControlUnavailableError:
            raise
        except Exception as exc:
            safe_msg = redact_secrets(str(exc), [password])
            raise RuntimeError(safe_msg) from None

    async def move_ptz(self, pan: float, tilt: float, duration_s: float = 0.25) -> None:
        clamped_pan = max(-1.0, min(1.0, float(pan)))
        clamped_tilt = max(-1.0, min(1.0, float(tilt)))
        clamped_dur = max(0.05, min(5.0, float(duration_s)))

        def _pytapo_or_onvif_start() -> bool:
            client = self._get_pytapo_client()
            if client is not None and hasattr(client, "moveMotor"):
                # Tapo moveMotor takes relative degree steps (roughly -360..360).
                step_x = int(round(clamped_pan * 20 * (clamped_dur / 0.25)))
                step_y = int(round(clamped_tilt * 15 * (clamped_dur / 0.25)))
                client.moveMotor(step_x, step_y)
                return True
            self._make_onvif_client().continuous_move(clamped_pan, clamped_tilt)
            return False

        used_step_move = await self._run_worker(_pytapo_or_onvif_start)
        if not used_step_move:
            try:
                await asyncio.sleep(clamped_dur)
            finally:
                await self.stop_ptz()

    async def stop_ptz(self) -> None:
        def _stop() -> None:
            client = self._get_pytapo_client()
            if client is not None and hasattr(client, "stopMotor"):
                client.stopMotor()
                return
            self._make_onvif_client().stop()

        await self._run_worker(_stop)

    async def list_presets(self) -> list[tuple[str, str]]:
        def _list() -> list[tuple[str, str]]:
            client = self._get_pytapo_client()
            if client is not None and hasattr(client, "getPresets"):
                raw = client.getPresets()
                if isinstance(raw, dict):
                    return [(str(k), str(v)) for k, v in raw.items()]
            return self._make_onvif_client().get_presets()

        return await self._run_worker(_list)

    async def goto_preset(self, preset_id: str) -> None:
        if not preset_id:
            raise ValueError("preset_id must not be empty")

        def _goto() -> None:
            client = self._get_pytapo_client()
            if client is not None and hasattr(client, "setPreset"):
                client.setPreset(preset_id)
                return
            self._make_onvif_client().goto_preset(preset_id)

        await self._run_worker(_goto)

    async def get_privacy_mode(self) -> bool | None:
        def _get() -> bool | None:
            client = self._get_pytapo_client()
            if client is None or not hasattr(client, "getPrivacyMode"):
                return None
            result = client.getPrivacyMode()
            if isinstance(result, dict):
                val = result.get("enabled")
                if isinstance(val, str):
                    return val.lower() == "on"
                return bool(val)
            return bool(result)

        try:
            state = await self._run_worker(_get)
        except Exception as exc:
            if self._privacy_fallback is not None:
                logger.debug("pytapo get_privacy_mode failed (%s); falling back to cloud", exc)
                return await self._privacy_fallback.get_privacy_mode()
            raise
        if state is None and self._privacy_fallback is not None:
            return await self._privacy_fallback.get_privacy_mode()
        return state

    async def set_privacy_mode(self, enabled: bool) -> bool:
        def _set() -> bool:
            client = self._get_pytapo_client()
            if client is None or not hasattr(client, "setPrivacyMode"):
                raise ControlUnavailableError(
                    "Privacy lens shutter requires optional dependency 'pytapo' "
                    "or a configured Tapo Cloud account."
                )
            client.setPrivacyMode(bool(enabled))
            return bool(enabled)

        try:
            return await self._run_worker(_set)
        except (ControlUnavailableError, RuntimeError) as exc:
            if self._privacy_fallback is not None:
                logger.debug(
                    "pytapo set_privacy_mode unavailable/failed (%s); falling back to cloud",
                    exc,
                )
                return await self._privacy_fallback.set_privacy_mode(bool(enabled))
            raise

    def shutdown(self) -> None:
        """Release the dedicated control worker thread."""
        self._executor.shutdown(wait=False, cancel_futures=True)
        self._pytapo_client = None
        if self._privacy_fallback is not None:
            fb_shutdown = getattr(self._privacy_fallback, "shutdown", None)
            if callable(fb_shutdown):
                try:
                    fb_shutdown()
                except Exception:
                    pass


__all__ = [
    "C210ControlAdapter",
    "C210RtspAdapter",
    "ControlUnavailableError",
    "build_rtsp_uri",
    "parse_onvif_presets_xml",
]

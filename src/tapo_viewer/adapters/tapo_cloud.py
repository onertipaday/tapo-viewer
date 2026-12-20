"""Tapo Cloud Relay client, loopback MPEG-TS bridge, and Stream/Control adapters.

Enables secure remote viewing and control of TP-Link Tapo cameras (such as C210
and battery/solar C460 KIT) from outside the home LAN with zero port forwarding
and zero extra home hardware, using TP-Link's CIPC cloud relay protocol.

Protocol credit:
  The Tapo Cloud API signing, CIPC relay handshake, multipart MPEG-TS framing,
  and ``services-sync`` control payloads are adapted from the MIT-licensed
  ``filirnd/topo`` project (https://github.com/filirnd/topo).

Security & battery invariants:
- Passwords and cloud session tokens are stored exclusively via
  ``CredentialStoreBase`` (GNOME Keyring / libsecret) under
  ``ACCOUNT_C460_CLOUD`` and ``ACCOUNT_TAPO_CLOUD_SESSION`` — NEVER in TOML
  files, argv, or Dropbox.
- The local MPEG-TS bridge binds strictly to ``127.0.0.1:<ephemeral_port>`` and
  accepts a single local GStreamer consumer.
- Strictly on-demand for C460: never connects on ``__init__``, never polls in
  background, and immediately closes the TLS relay socket on ``close_stream()``
  so the battery camera returns to sleep promptly.
- All error messages and logs are scrubbed through ``redact_secrets``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import http.client
import json
import logging
import platform
import socket
import ssl
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

from tapo_viewer.contracts import (
    CameraConfig,
    CameraKind,
    CameraState,
    ControlAdapter,
    SessionTelemetry,
    StreamAdapter,
    StreamEndpoint,
    StreamQuality,
)
from tapo_viewer.platform.keyring import (
    ACCOUNT_C460_CLOUD,
    ACCOUNT_TAPO_CLOUD_SESSION,
    CredentialStoreBase,
    redact_secrets,
)

logger = logging.getLogger(__name__)

# Public app-level constants matching the Tapo Android client (from filirnd/topo, MIT).
_APP_NAME = "TP-Link_Tapo_Android"
_APP_VERSION = "3.21.114"
_TERMINAL_NAME = "Tapo Viewer Linux"
_LOGIN_URL = "https://n-wap-gw.tplinkcloud.com"
_ACCESS_KEY = "4d11b6b9d5ea4d19a829adbb9714b057"
_ACCESS_SECRET = "6ed7d97f3e73467f8a5bab90b577ba4c"
_CLOUD_SESSION_KEY_ID = "tapo_cloud_account"

_RELAY_HEARTBEAT_INTERVAL_S = 15.0
_RELAY_ACK_EVERY_PARTS = 20

_DEVICE_ERROR_MESSAGES: dict[int, str] = {
    -64303: "motor busy; wait for movement to finish",
    -64304: "maximum pan/tilt limit reached",
    -64324: "privacy mode enabled",
    -64336: "movement blocked by a privacy zone",
}

_CERTS_PATH = Path(__file__).resolve().parent / "certs" / "tapo-cloud-roots.pem"


class TapoCloudError(RuntimeError):
    """Raised when a Tapo Cloud API or relay operation fails."""


class TapoCloudMfaRequiredError(TapoCloudError):
    """Raised when TP-Link Cloud requires multi-factor authentication."""

    def __init__(
        self,
        *,
        base_url: str,
        process_id: str,
        supported_types: list[int],
        email: str,
    ) -> None:
        super().__init__(
            "Tapo Cloud requires multi-factor authentication (email or Tapo app code)"
        )
        self.base_url = base_url
        self.process_id = process_id
        self.supported_types = list(supported_types)
        self.email = email


def _error_code(value: object) -> int:
    if not isinstance(value, dict):
        return -1
    for key in ("error_code", "errorCode", "code"):
        raw = value.get(key)
        if isinstance(raw, int):
            return raw
        if isinstance(raw, str) and raw.lstrip("-").isdigit():
            return int(raw)
    return 0


def _result_of(response: dict[str, Any]) -> dict[str, Any]:
    res = response.get("result")
    return res if isinstance(res, dict) else {}


def create_cloud_ssl_context(ca_bundle: Path | None = None) -> ssl.SSLContext:
    """Create a verifying TLS context trusting both system roots and Tapo CAs."""
    ctx = ssl.create_default_context()
    bundle = ca_bundle if ca_bundle is not None else _CERTS_PATH
    if bundle.is_file():
        ctx.load_verify_locations(cafile=str(bundle))
    return ctx


def _extract_cloud_battery_telemetry(data: dict[str, Any]) -> SessionTelemetry | None:
    """Best-effort extraction of battery/solar state from cloud device metadata."""
    battery_pct: int | None = None
    solar_charging: bool | None = None

    def _walk(node: Any) -> None:
        nonlocal battery_pct, solar_charging
        if isinstance(node, dict):
            for key, val in node.items():
                low = str(key).lower()
                if battery_pct is None and low in {
                    "battery_percentage",
                    "battery_percent",
                    "battery",
                    "bat_percent",
                }:
                    try:
                        pct = int(val)
                        if 0 <= pct <= 100:
                            battery_pct = pct
                    except (TypeError, ValueError):
                        pass
                if solar_charging is None and low in {
                    "is_charging",
                    "charging",
                    "solar_charging",
                    "charge_status",
                    "battery_charging",
                }:
                    if isinstance(val, bool):
                        solar_charging = val
                    elif isinstance(val, (int, float)):
                        solar_charging = bool(val)
                    elif isinstance(val, str):
                        sval = val.strip().lower()
                        if sval in {"0", "false", "off", "no", "normal", "not_charging", "discharging", "none"}:
                            solar_charging = False
                        elif sval in {"1", "true", "on", "yes", "charging", "solar", "solar_charging", "usb_charging", "fast_charging"} or "charg" in sval:
                            solar_charging = True
                if isinstance(val, (dict, list)):
                    _walk(val)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(data)
    if battery_pct is None and solar_charging is None:
        return None
    return SessionTelemetry(
        battery_percent=battery_pct,
        solar_charging=solar_charging,
        captured_at=time.time(),
    )


class TapoCloudClient:
    """Thread-safe Tapo Cloud API client backed by GNOME Keyring session storage."""

    def __init__(
        self,
        *,
        email: str = "",
        password: str | None = None,
        credential_store: CredentialStoreBase | None = None,
        password_camera_id: str = "c460_outdoor",
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._email = email.strip()
        self._explicit_password = password
        self._credential_store = credential_store
        self._password_camera_id = password_camera_id
        self._ssl_context = ssl_context or create_cloud_ssl_context()

        self._lock = threading.RLock()
        self._token: str = ""
        self._base_url: str = _LOGIN_URL
        self._terminal_uuid: str = ""
        self._cipc_url: str = ""
        self._cipc_discovered_for: str = ""
        self._iot_app_server: str = ""
        self._services_sync_version: str = "v2"
        self._cached_cameras: list[dict[str, Any]] = []
        self._cameras_cached_at: float = 0.0

        self._load_session_from_keyring()

    @property
    def email(self) -> str:
        return self._email

    @email.setter
    def email(self, value: str) -> None:
        with self._lock:
            cleaned = value.strip()
            if cleaned != self._email:
                self._email = cleaned

    @property
    def is_authenticated(self) -> bool:
        with self._lock:
            return bool(self._token)

    @property
    def verify_context(self) -> ssl.SSLContext:
        return self._ssl_context

    def _resolve_password(self) -> str:
        if self._explicit_password is not None:
            return self._explicit_password
        if self._credential_store is not None:
            for cid in (self._password_camera_id, "c460_outdoor", "tapo-c460"):
                if not cid:
                    continue
                val = self._credential_store.get_password(
                    cid, account_type=ACCOUNT_C460_CLOUD
                )
                if val:
                    return val
        return ""

    def _secrets(self) -> list[str]:
        items: list[str] = []
        pw = self._resolve_password()
        if pw:
            items.append(pw)
        with self._lock:
            if self._token:
                items.append(self._token)
        return items

    def _load_session_from_keyring(self) -> None:
        if self._credential_store is None:
            self._terminal_uuid = uuid.uuid4().hex.upper()
            return
        try:
            raw = self._credential_store.get_password(
                _CLOUD_SESSION_KEY_ID,
                account_type=ACCOUNT_TAPO_CLOUD_SESSION,
            )
            if raw:
                data = json.loads(raw)
                if isinstance(data, dict):
                    self._token = str(data.get("token") or "")
                    self._base_url = str(data.get("base_url") or _LOGIN_URL)
                    self._terminal_uuid = str(data.get("terminal_uuid") or "")
        except Exception:
            logger.debug("Unable to load Tapo Cloud session from keyring", exc_info=True)
        if not self._terminal_uuid:
            self._terminal_uuid = uuid.uuid4().hex.upper()

    def _save_session_to_keyring(self) -> None:
        if self._credential_store is None:
            return
        payload = json.dumps(
            {
                "token": self._token,
                "base_url": self._base_url,
                "terminal_uuid": self._terminal_uuid,
            },
            separators=(",", ":"),
        )
        try:
            self._credential_store.set_password(
                _CLOUD_SESSION_KEY_ID,
                payload,
                account_type=ACCOUNT_TAPO_CLOUD_SESSION,
                label="Tapo Cloud Session Token",
            )
        except Exception:
            logger.debug("Unable to persist Tapo Cloud session to keyring", exc_info=True)

    def clear_session(self) -> None:
        """Clear cached cloud session token (keeps terminal UUID for MFA trust)."""
        with self._lock:
            self._token = ""
            self._base_url = _LOGIN_URL
            self._cipc_url = ""
            self._cipc_discovered_for = ""
            self._iot_app_server = ""
            self._cached_cameras = []
            self._cameras_cached_at = 0.0
            if self._credential_store is not None:
                try:
                    self._credential_store.delete_password(
                        _CLOUD_SESSION_KEY_ID,
                        account_type=ACCOUNT_TAPO_CLOUD_SESSION,
                    )
                except Exception:
                    pass

    @staticmethod
    def _encode_body(payload: dict[str, Any]) -> bytes:
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    def _signed_headers(self, body: bytes, endpoint: str) -> dict[str, str]:
        nonce = str(uuid.uuid4())
        timestamp = "9999999999"
        content_md5 = base64.b64encode(hashlib.md5(body).digest()).decode("ascii")
        message = "\n".join((content_md5, timestamp, nonce, endpoint))
        signature = hmac.new(
            _ACCESS_SECRET.encode("ascii"), message.encode("ascii"), hashlib.sha1
        ).hexdigest()
        return {
            "Content-Type": "application/json; charset=UTF-8",
            "Content-MD5": content_md5,
            "X-Authorization": (
                f"Timestamp={timestamp}, Nonce={nonce}, "
                f"AccessKey={_ACCESS_KEY}, Signature={signature}"
            ),
            "User-Agent": "okhttp/3.12.13",
        }

    def _post_cloud(
        self,
        base_url: str,
        endpoint: str,
        payload: dict[str, Any],
        *,
        use_token: bool,
        timeout_s: float = 20.0,
    ) -> dict[str, Any]:
        body = self._encode_body(payload)
        url = base_url.rstrip("/") + endpoint
        if use_token:
            with self._lock:
                tok = self._token
            if not tok:
                raise TapoCloudError("Tapo Cloud session token is missing")
            url += "?" + urlencode({"token": tok})
        req = Request(
            url,
            data=body,
            headers=self._signed_headers(body, endpoint),
            method="POST",
        )
        try:
            with urlopen(req, context=self._ssl_context, timeout=timeout_s) as resp:
                raw = resp.read()
        except HTTPError as exc:
            raw = exc.read()
        except URLError as exc:
            raise TapoCloudError(
                redact_secrets(f"Tapo Cloud network error ({endpoint}): {exc.reason}", self._secrets())
            ) from None
        except OSError as exc:
            raise TapoCloudError(
                redact_secrets(f"Tapo Cloud connection error ({endpoint}): {exc}", self._secrets())
            ) from None
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise TapoCloudError(f"Non-JSON response from Tapo Cloud ({endpoint})") from None
        if not isinstance(decoded, dict):
            raise TapoCloudError(f"Unexpected Tapo Cloud response ({endpoint})")
        return decoded

    def _post_cipc(
        self,
        endpoint: str,
        payload: dict[str, Any],
        player_id: str,
        *,
        timeout_s: float = 20.0,
    ) -> dict[str, Any]:
        with self._lock:
            cipc_url = self._cipc_url
            tok = self._token
        if not cipc_url or not tok:
            raise TapoCloudError("Tapo CIPC endpoint not initialized")
        body = self._encode_body(payload)
        url = cipc_url.rstrip("/") + endpoint
        req = Request(
            url,
            data=body,
            headers={
                "Authorization": tok,
                "Content-Type": "application/json; charset=UTF-8",
                "User-Agent": (
                    f"Tapo_APP/Linux/{_APP_VERSION}_Android/Android {platform.release()}"
                ),
                "X-Client-Id": player_id,
                "X-Source": "tapo-app",
                "X-Brand": "TPLINK",
                "X-Ca-Type": "cloud-self",
                "X-Request-Signature": uuid.uuid4().hex[:10],
            },
            method="POST",
        )
        try:
            with urlopen(req, context=self._ssl_context, timeout=timeout_s) as resp:
                raw = resp.read()
        except HTTPError as exc:
            raw = exc.read()
        except URLError as exc:
            with self._lock:
                self._cipc_discovered_for = ""
            raise TapoCloudError(
                redact_secrets(f"Tapo CIPC network error: {exc.reason}", self._secrets())
            ) from None
        except OSError as exc:
            raise TapoCloudError(
                redact_secrets(f"Tapo CIPC connection error: {exc}", self._secrets())
            ) from None
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise TapoCloudError("Tapo CIPC returned a non-JSON response") from None
        if not isinstance(decoded, dict):
            raise TapoCloudError("Unexpected Tapo CIPC response")
        return decoded

    def login(self, email: str | None = None, password: str | None = None) -> str:
        """Authenticate to TP-Link Cloud and cache the session token in keyring."""
        user_email = (email if email is not None else self._email).strip()
        user_pw = password if password is not None else self._resolve_password()
        if not user_email:
            raise TapoCloudError("Tapo Cloud email is required for Cloud Relay")
        if not user_pw:
            raise TapoCloudError(
                "Tapo Cloud password is required in GNOME Keyring for Cloud Relay"
            )

        with self._lock:
            if not self._terminal_uuid:
                self._terminal_uuid = uuid.uuid4().hex.upper()
            term_uuid = self._terminal_uuid

        payload = {
            "appType": _APP_NAME,
            "appVersion": _APP_VERSION,
            "cloudPassword": user_pw,
            "cloudUserName": user_email,
            "platform": f"Android {platform.release()}",
            "refreshTokenNeeded": False,
            "supportBindAccount": False,
            "terminalMeta": "1",
            "terminalName": _TERMINAL_NAME,
            "terminalUUID": term_uuid,
        }
        resp = self._post_cloud(_LOGIN_URL, "/api/v2/account/login", payload, use_token=False)
        if _error_code(resp) != 0:
            raise TapoCloudError(f"Tapo Cloud login rejected (code {_error_code(resp)})")
        result = _result_of(resp)
        base_url = _LOGIN_URL
        if _error_code(result) == -20212 and result.get("appServerUrl"):
            base_url = str(result["appServerUrl"])
            resp = self._post_cloud(base_url, "/api/v2/account/login", payload, use_token=False)
            if _error_code(resp) != 0:
                raise TapoCloudError(
                    f"Tapo Cloud regional login rejected (code {_error_code(resp)})"
                )
            result = _result_of(resp)

        if result.get("MFAProcessId"):
            raw_types = result.get("supportedMFATypes") or [2]
            types = [int(t) for t in raw_types if isinstance(t, (int, str)) and str(t).isdigit()]
            raise TapoCloudMfaRequiredError(
                base_url=base_url,
                process_id=str(result["MFAProcessId"]),
                supported_types=types or [2],
                email=user_email,
            )

        token = str(result.get("token") or "")
        if not token:
            code = _error_code(result)
            raise TapoCloudError(f"Tapo Cloud login failed (code {code})")

        with self._lock:
            self._email = user_email
            self._base_url = base_url
            self._token = token
            self._cipc_discovered_for = ""
            self._iot_app_server = ""
            self._save_session_to_keyring()
        return token

    def request_mfa(
        self,
        *,
        base_url: str,
        mfa_type: int,
        email: str | None = None,
        password: str | None = None,
    ) -> None:
        """Trigger an email (2) or Tapo app push (1) MFA verification code."""
        if mfa_type not in (1, 2):
            raise ValueError("MFA type must be 1 (Tapo app) or 2 (email)")
        user_email = (email if email is not None else self._email).strip()
        user_pw = password if password is not None else self._resolve_password()
        endpoint = (
            "/api/v2/account/getPushVC4TerminalMFA"
            if mfa_type == 1
            else "/api/v2/account/getEmailVC4TerminalMFA"
        )
        with self._lock:
            term_uuid = self._terminal_uuid
        resp = self._post_cloud(
            base_url,
            endpoint,
            {
                "appType": _APP_NAME,
                "cloudPassword": user_pw,
                "cloudUserName": user_email,
                "terminalUUID": term_uuid,
            },
            use_token=False,
        )
        outer = _error_code(resp)
        inner = _error_code(_result_of(resp))
        if outer != 0 or inner != 0:
            code = inner if inner != 0 else outer
            raise TapoCloudError(f"Tapo MFA request failed (code {code})")

    def verify_mfa(
        self,
        *,
        base_url: str,
        process_id: str,
        code: str,
        mfa_type: int,
        email: str | None = None,
    ) -> str:
        """Complete a pending MFA login and persist the resulting session token."""
        cleaned_code = code.strip()
        if not cleaned_code:
            raise TapoCloudError("MFA verification code is required")
        user_email = (email if email is not None else self._email).strip()
        resp = self._post_cloud(
            base_url,
            "/api/v2/account/checkMFACodeAndLogin",
            {
                "appType": _APP_NAME,
                "cloudUserName": user_email,
                "code": cleaned_code,
                "MFAProcessId": process_id,
                "MFAType": int(mfa_type),
                "terminalBindEnabled": True,
            },
            use_token=False,
        )
        outer = _error_code(resp)
        res = _result_of(resp)
        inner = _error_code(res)
        if outer != 0 or inner != 0:
            err = inner if inner != 0 else outer
            raise TapoCloudError(f"Tapo MFA verification rejected (code {err})")
        token = str(res.get("token") or "")
        if not token:
            raise TapoCloudError("Tapo MFA verification succeeded without a session token")
        with self._lock:
            self._email = user_email
            self._base_url = base_url
            self._token = token
            self._cipc_discovered_for = ""
            self._iot_app_server = ""
            self._save_session_to_keyring()
        return token

    def ensure_authenticated(self) -> None:
        """Ensure a valid session token is available, logging in if necessary."""
        with self._lock:
            if self._token:
                return
        self.login()

    def _call_with_reauth(self, fn: Any) -> Any:
        """Run a cloud call, transparently re-logging in once if token expired."""
        self.ensure_authenticated()
        try:
            return fn()
        except TapoCloudMfaRequiredError:
            raise
        except TapoCloudError as exc:
            msg = str(exc).lower()
            if any(tok in msg for tok in ("-20651", "-20600", "token", "401", "expired")):
                logger.info("Tapo Cloud token appears expired; refreshing session")
                self.login()
                return fn()
            raise

    def list_cameras(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        """List Tapo IP cameras registered to the cloud account."""
        with self._lock:
            if (
                not force_refresh
                and self._cached_cameras
                and (time.monotonic() - self._cameras_cached_at) < 300.0
            ):
                return list(self._cached_cameras)

        def _fetch() -> list[dict[str, Any]]:
            with self._lock:
                base_url = self._base_url
            resp = self._post_cloud(
                base_url,
                "/api/v2/common/getDeviceListByPage",
                {"deviceTypeList": ["SMART.IPCAMERA"], "index": 0, "limit": 20},
                use_token=True,
            )
            code = _error_code(resp)
            if code != 0:
                raise TapoCloudError(f"Tapo Cloud device list rejected (code {code})")
            raw = _result_of(resp).get("deviceList", [])
            return [d for d in raw if isinstance(d, dict)]

        devices = self._call_with_reauth(_fetch)
        with self._lock:
            self._cached_cameras = list(devices)
            self._cameras_cached_at = time.monotonic()
        return list(devices)

    def find_camera(self, config: CameraConfig) -> dict[str, Any]:
        """Match a local :class:`CameraConfig` to its Tapo Cloud camera entry."""
        cameras = self.list_cameras()
        if not cameras:
            raise TapoCloudError("No Tapo cameras found on this Tapo Cloud account")

        target_tokens = ["c460", "c425", "c420"] if config.kind == CameraKind.C460_BATTERY else [
            "c210",
            "c200",
            "c220",
            "c211",
        ]
        name_low = config.name.lower()

        # 1. Exact model match (e.g. "C460" or "C210")
        for cam in cameras:
            model = str(cam.get("deviceModel") or "").lower()
            if any(tok in model for tok in target_tokens):
                return cam

        # 2. Alias / deviceName substring match
        for cam in cameras:
            alias = str(cam.get("alias") or cam.get("deviceName") or "").lower()
            if alias and (alias in name_low or any(tok in alias for tok in target_tokens)):
                return cam

        # 3. Last resort when only a single camera exists
        if len(cameras) == 1:
            return cameras[0]

        models = ", ".join(str(c.get("deviceModel") or "?") for c in cameras)
        raise TapoCloudError(
            f"Could not match {config.name!r} to any Tapo Cloud camera (found: {models})"
        )

    def discover_cipc_url(self, *, force: bool = False) -> str:
        with self._lock:
            base_url = self._base_url
            if not force and self._cipc_discovered_for == base_url and self._cipc_url:
                return self._cipc_url

        def _fetch() -> str:
            with self._lock:
                cur_base = self._base_url
            resp = self._post_cloud(
                cur_base,
                "/api/v2/common/getAppServiceUrl",
                {"serviceIds": ["cipc.api.cloud"]},
                use_token=True,
            )
            code = _error_code(resp)
            if code != 0:
                raise TapoCloudError(f"CIPC endpoint discovery failed (code {code})")
            services = _result_of(resp).get("serviceUrls")
            if not isinstance(services, dict) or not services.get("cipc.api.cloud"):
                raise TapoCloudError("cipc.api.cloud endpoint missing from cloud response")
            url = str(services["cipc.api.cloud"]).replace("http://", "https://", 1)
            with self._lock:
                self._cipc_url = url
                self._cipc_discovered_for = cur_base
            return url

        return self._call_with_reauth(_fetch)

    def discover_iot_app_server(self) -> str:
        with self._lock:
            if self._iot_app_server:
                return self._iot_app_server

        def _fetch() -> str:
            with self._lock:
                cur_base = self._base_url
            resp = self._post_cloud(
                cur_base,
                "/api/v2/common/getAppServiceUrl",
                {"serviceIds": ["nbu.iot-app-server.app"]},
                use_token=True,
            )
            code = _error_code(resp)
            if code != 0:
                raise TapoCloudError(f"Cloud control endpoint discovery failed (code {code})")
            services = _result_of(resp).get("serviceUrls")
            if not isinstance(services, dict) or not services.get("nbu.iot-app-server.app"):
                raise TapoCloudError("nbu.iot-app-server.app missing from cloud response")
            url = str(services["nbu.iot-app-server.app"]).replace("http://", "https://", 1)
            with self._lock:
                self._iot_app_server = url
            return url

        return self._call_with_reauth(_fetch)

    def request_relay(self, device: dict[str, Any], *, resolution: str = "VGA") -> dict[str, str]:
        """Request a CIPC cloud relay session for ``device``."""
        device_id = str(device.get("deviceId") or "")
        if not device_id:
            raise TapoCloudError("Camera metadata missing deviceId")
        res_mode = "HD" if resolution.upper() == "HD" else "VGA"
        self.discover_cipc_url()

        def _req() -> dict[str, str]:
            player_id = str(uuid.uuid4())
            payload = {
                "deviceId": device_id,
                "dataTimeoutCount": 0,
                "cloudType": 2,
                "deviceType": str(device.get("deviceType") or "SMART.IPCAMERA"),
                "playerId": player_id,
                "rootCaVer": "1",
                "streamType": 0,
                "preConnection": 0,
                "resolution": res_mode,
            }
            resp = self._post_cipc("/v2/relay/request", payload, player_id)
            code = _error_code(resp)
            rinfo = _result_of(resp)
            if code != 0 or not rinfo:
                raise TapoCloudError(f"Tapo Cloud relay request rejected (code {code})")
            relay_url = str(rinfo.get("relayUrl") or "")
            relay_token = str(rinfo.get("relayToken") or rinfo.get("sessionToken") or "")
            if not relay_url or not relay_token:
                raise TapoCloudError("Tapo Cloud relay response missing relayUrl or relayToken")
            return {
                "relay_url": relay_url,
                "relay_token": relay_token,
                "elb_cookie": str(rinfo.get("elbCookie") or ""),
                "player_id": player_id,
                "device_model": str(device.get("deviceModel") or "C200"),
                "resolution": res_mode,
            }

        return self._call_with_reauth(_req)

    def services_sync(
        self,
        device: dict[str, Any],
        requests_list: list[dict[str, Any]],
        *,
        timeout_s: float = 12.0,
    ) -> list[dict[str, Any]]:
        """Execute camera control methods via Tapo's IoT cloud gateway."""
        device_id = str(device.get("deviceId") or "")
        if not device_id:
            raise TapoCloudError("Camera metadata missing deviceId")
        iot_server = self.discover_iot_app_server()
        envelope = {
            "inputParams": {
                "requestData": {
                    "method": "multipleRequest",
                    "params": {"requests": requests_list},
                }
            },
            "serviceId": "passthrough",
        }
        body = self._encode_body(envelope)

        def _send_once(version: str) -> tuple[int, bytes]:
            with self._lock:
                tok = self._token
                term_uuid = self._terminal_uuid
            url = (
                iot_server.rstrip("/")
                + f"/{version}/things/"
                + quote(device_id, safe="")
                + "/services-sync"
            )
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            port = parsed.port or 443
            path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            headers = {
                "Authorization": f"ut|{tok}",
                "app-cid": f"app:{_APP_NAME}:{term_uuid}",
                "x-app-name": _APP_NAME,
                "x-app-version": _APP_VERSION,
                "x-term-id": term_uuid,
                "x-ospf": f"{platform.system()} {platform.release()}",
                "x-net-type": "wifi",
                "x-strict": "0",
                "x-locale": "en_US",
                "Content-Type": "application/json; charset=UTF-8",
                "User-Agent": f"{_APP_NAME}/{_APP_VERSION}(cloud-only;Linux)",
            }
            conn = http.client.HTTPSConnection(
                host, port, timeout=timeout_s, context=self._ssl_context
            )
            try:
                conn.request("POST", path, body=body, headers=headers)
                resp = conn.getresponse()
                return resp.status, resp.read()
            finally:
                conn.close()

        def _exec() -> list[dict[str, Any]]:
            with self._lock:
                ver = self._services_sync_version
            try:
                status, raw = _send_once(ver)
                if status in (404, 405, 501) and ver == "v2":
                    with self._lock:
                        self._services_sync_version = "v1"
                    status, raw = _send_once("v1")
            except (http.client.HTTPException, OSError) as exc:
                raise TapoCloudError(
                    redact_secrets(f"Cloud control network error: {exc}", self._secrets())
                ) from None
            if status >= 400:
                raise TapoCloudError(f"Cloud control rejected (HTTP {status})")
            try:
                decoded = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise TapoCloudError("Cloud control returned non-JSON response") from None
            resp_data = (decoded.get("outputParams") or {}).get("responseData") or {}
            if _error_code(resp_data) != 0:
                raise TapoCloudError(
                    f"Cloud control rejected (code {_error_code(resp_data)})"
                )
            responses = (resp_data.get("result") or {}).get("responses") or []
            if not isinstance(responses, list):
                raise TapoCloudError("Cloud control returned empty responses")
            return responses

        return self._call_with_reauth(_exec)

    @staticmethod
    def _check_service_response(responses: list[dict[str, Any]], method: str) -> dict[str, Any]:
        if not responses or not isinstance(responses[0], dict):
            raise TapoCloudError(f"Incomplete cloud response for {method}")
        first = responses[0]
        code = _error_code(first)
        if code != 0:
            detail = _DEVICE_ERROR_MESSAGES.get(code, "")
            suffix = f" ({detail})" if detail else ""
            raise TapoCloudError(f"{method} rejected by camera (code {code}{suffix})")
        return first

    def get_privacy_mode(self, device: dict[str, Any]) -> bool:
        responses = self.services_sync(
            device,
            [{"method": "getLensMaskConfig", "params": {"lens_mask": {"name": ["lens_mask_info"]}}}],
        )
        first = self._check_service_response(responses, "getLensMaskConfig")
        enabled = (
            (first.get("result") or {})
            .get("lens_mask", {})
            .get("lens_mask_info", {})
            .get("enabled")
        )
        if enabled not in ("on", "off"):
            raise TapoCloudError("Privacy mode state missing from cloud response")
        return enabled == "on"

    def set_privacy_mode(self, device: dict[str, Any], enabled: bool) -> bool:
        responses = self.services_sync(
            device,
            [
                {
                    "method": "setLensMaskConfig",
                    "params": {
                        "lens_mask": {"lens_mask_info": {"enabled": "on" if enabled else "off"}}
                    },
                }
            ],
        )
        self._check_service_response(responses, "setLensMaskConfig")
        for delay in (0.3, 0.7, 1.2):
            time.sleep(delay)
            try:
                if self.get_privacy_mode(device) == enabled:
                    return enabled
            except TapoCloudError:
                continue
        return enabled

    def move_motor(self, device: dict[str, Any], x: int, y: int) -> None:
        clamped_x = max(-200, min(200, int(x)))
        clamped_y = max(-200, min(200, int(y)))
        responses = self.services_sync(
            device,
            [
                {
                    "method": "motorMove",
                    "params": {"motor": {"move": {"x_coord": str(clamped_x), "y_coord": str(clamped_y)}}},
                }
            ],
        )
        self._check_service_response(responses, "motorMove")

    def list_presets(self, device: dict[str, Any]) -> list[tuple[str, str]]:
        try:
            responses = self.services_sync(
                device,
                [{"method": "getPresetConfig", "params": {"preset": {"name": ["preset"]}}}],
            )
            first = self._check_service_response(responses, "getPresetConfig")
            preset_block = ((first.get("result") or {}).get("preset") or {}).get("preset") or {}
            ids = preset_block.get("id") or []
            names = preset_block.get("name") or []
            if isinstance(ids, list) and isinstance(names, list):
                return [(str(pid), str(name)) for pid, name in zip(ids, names)]
        except TapoCloudError:
            logger.debug("Cloud presets unavailable for device", exc_info=True)
        return []

    def goto_preset(self, device: dict[str, Any], preset_id: str) -> None:
        responses = self.services_sync(
            device,
            [{"method": "gotoPreset", "params": {"preset": {"goto_preset": {"id": str(preset_id)}}}}],
        )
        self._check_service_response(responses, "gotoPreset")

    def get_device_telemetry(self, device: dict[str, Any]) -> SessionTelemetry | None:
        """Fetch active-session battery % and solar charging via ``getDeviceInfo``.

        MUST ONLY be called while a C460 session is already active (never polled
        while sleeping).
        """
        try:
            responses = self.services_sync(
                device,
                [{"method": "getDeviceInfo", "params": {"device_info": {"name": ["basic_info"]}}}],
                timeout_s=6.0,
            )
            first = self._check_service_response(responses, "getDeviceInfo")
            return _extract_cloud_battery_telemetry(first)
        except TapoCloudError:
            logger.debug("Cloud telemetry read failed during active session", exc_info=True)
            return None


# ---------------------------------------------------------------------------
# Ephemeral Loopback MPEG-TS Cloud Relay Bridge (127.0.0.1 only)
# ---------------------------------------------------------------------------


def _build_relay_control_frame(
    payload: dict[str, Any],
    *,
    sequence: int | None = None,
    data_received: str = "",
    session_id: str = "",
) -> bytes:
    """Serialize a Tapo CIPC multipart JSON control frame."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers = [
        b"----client-stream-boundary--\r\n",
        b"Content-Type: application/json\r\n",
        b"X-Data-Window-Size: 50\r\n",
    ]
    if sequence is not None:
        headers.append(f"X-Data-Sequence: {sequence}\r\n".encode("ascii"))
    if data_received:
        headers.append(f"X-Data-Received: {data_received}\r\n".encode("ascii"))
    if session_id:
        headers.append(f"X-Session-Id: {session_id}\r\n".encode("ascii"))
    headers.append(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii"))
    return b"".join(headers) + body + b"\r\n"


def _read_stream_line(sock: socket.socket, buf: bytearray, max_len: int = 16384) -> bytes:
    while True:
        idx = buf.find(b"\n")
        if idx >= 0:
            line = bytes(buf[: idx + 1])
            del buf[: idx + 1]
            return line.rstrip(b"\r\n")
        if len(buf) > max_len:
            raise TapoCloudError("Relay header line exceeded limit")
        chunk = sock.recv(8192)
        if not chunk:
            raise EOFError("Relay closed connection")
        buf.extend(chunk)


def _read_stream_exact(sock: socket.socket, buf: bytearray, length: int) -> bytes:
    while len(buf) < length:
        chunk = sock.recv(min(16384, length - len(buf)))
        if not chunk:
            raise EOFError("Relay closed mid-frame")
        buf.extend(chunk)
    out = bytes(buf[:length])
    del buf[:length]
    return out


class CloudRelayBridge:
    """Loopback-only TCP bridge forwarding Tapo CIPC MPEG-TS to GStreamer.

    Opens the TLS relay socket to Tapo Cloud, negotiates ``preview``, strips the
    ``--device-stream-boundary--`` multipart envelope, handles heartbeats/acks,
    and writes raw ``video/mp2t`` packets directly to one local ``127.0.0.1``
    GStreamer ``tcpclientsrc`` client.
    """

    def __init__(
        self,
        relay_params: dict[str, str],
        ssl_context: ssl.SSLContext,
    ) -> None:
        self._relay_params = dict(relay_params)
        self._ssl_context = ssl_context

        self._stop_event = threading.Event()
        self._server_sock: socket.socket | None = None
        self._client_sock: socket.socket | None = None
        self._tls_sock: ssl.SSLSocket | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._port: int = 0
        self._last_error: str | None = None

    @property
    def port(self) -> int:
        return self._port

    @property
    def uri(self) -> str:
        return f"tcp://127.0.0.1:{self._port}"

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def start(self) -> int:
        """Bind ephemeral ``127.0.0.1`` TCP listener and start the relay pump."""
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        srv.settimeout(1.0)
        self._server_sock = srv
        self._port = int(srv.getsockname()[1])

        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"tapo-cloud-relay-{self._port}",
            daemon=True,
        )
        self._thread.start()
        return self._port

    def close(self) -> None:
        """Immediately stop relay pump and close both TLS and local TCP sockets."""
        self._stop_event.set()
        with self._lock:
            socks = [self._tls_sock, self._client_sock, self._server_sock]
            self._tls_sock = None
            self._client_sock = None
            self._server_sock = None
        for sock in socks:
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
        t = self._thread
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=2.5)

    def _connect_tls_relay(self) -> tuple[ssl.SSLSocket, bytearray]:
        relay_url = self._relay_params["relay_url"]
        relay_token = self._relay_params["relay_token"]
        player_id = self._relay_params["player_id"]
        model = self._relay_params.get("device_model") or "C200"
        elb_cookie = self._relay_params.get("elb_cookie") or ""

        parsed = urlsplit(relay_url if "://" in relay_url else "https://" + relay_url)
        host = parsed.hostname
        if not host:
            raise TapoCloudError("Tapo relay URL has no hostname")
        port = parsed.port or 443
        path = parsed.path or "/"
        path += ("?" + parsed.query + "&retryTime=0") if parsed.query else "?retryTime=0"

        headers = {
            "Host": host,
            "User-Agent": f"Client={_APP_NAME} Android {_APP_VERSION}/1.3",
            "Keep-Relay": "3600",
            "Accept": "*/*",
            "Content-Type": "multipart/mixed;boundary=--client-stream-boundary--",
            "Content-Length": "9223372036854775807",
            "X-token": relay_token,
            "X-Client-Model": model,
            "X-Client-UUID": player_id,
            "X-Redirect-Times": "0",
            "X-Pull-Mode": "2",
            "X-Version": "2.0",
            "X-Arrive-Latency": "0",
            "Connection": "Keep-alive",
        }
        if elb_cookie:
            headers["Cookie"] = elb_cookie

        raw_req = (
            f"POST {path} HTTP/1.1\r\n"
            + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
            + "\r\n"
        ).encode("ascii")

        plain = socket.create_connection((host, port), timeout=15.0)
        tls = self._ssl_context.wrap_socket(plain, server_hostname=host)
        tls.settimeout(15.0)
        with self._lock:
            if self._stop_event.is_set():
                tls.close()
                raise EOFError("Stopped during relay connect")
            self._tls_sock = tls

        tls.sendall(raw_req)
        buf = bytearray()
        while b"\r\n\r\n" not in buf and len(buf) < 65536:
            chunk = tls.recv(8192)
            if not chunk:
                raise TapoCloudError("Tapo Cloud relay closed before HTTP headers")
            buf.extend(chunk)
        hdr_end = buf.find(b"\r\n\r\n")
        if hdr_end < 0:
            raise TapoCloudError("Tapo Cloud relay HTTP headers malformed")
        status_line = bytes(buf[: buf.find(b"\r\n")]).decode("latin1", "replace")
        del buf[: hdr_end + 4]
        if "200" not in status_line:
            raise TapoCloudError(f"Tapo Cloud relay rejected handshake: {status_line}")

        resolution = self._relay_params.get("resolution") or "VGA"
        preview_req = _build_relay_control_frame(
            {
                "type": "request",
                "seq": 1,
                "params": {
                    "method": "get",
                    "preview": {
                        "channels": [0],
                        "resolutions": [resolution],
                        "audio": ["default"],
                    },
                },
            }
        )
        tls.sendall(preview_req)
        return tls, buf

    def _accept_local_client(self, timeout_s: float = 15.0) -> socket.socket | None:
        deadline = time.monotonic() + timeout_s
        while not self._stop_event.is_set() and time.monotonic() < deadline:
            srv = self._server_sock
            if srv is None:
                return None
            try:
                conn, _addr = srv.accept()
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                with self._lock:
                    self._client_sock = conn
                return conn
            except socket.timeout:
                continue
            except OSError:
                return None
        return None

    def _run_loop(self) -> None:
        try:
            client = self._accept_local_client(timeout_s=15.0)
            if client is None or self._stop_event.is_set():
                return

            tls, buf = self._connect_tls_relay()
            tls.settimeout(1.0)
            control_seq = 2
            session_id = ""
            parts_since_ack = 0
            last_data_seq = ""
            next_heartbeat = time.monotonic() + _RELAY_HEARTBEAT_INTERVAL_S

            def _maybe_heartbeat() -> None:
                nonlocal control_seq, next_heartbeat
                if time.monotonic() < next_heartbeat:
                    return
                frame = _build_relay_control_frame(
                    {"type": "notification", "params": {"event_type": "heartbeat"}},
                    sequence=control_seq,
                    session_id=session_id,
                )
                tls.sendall(frame)
                control_seq += 1
                next_heartbeat = time.monotonic() + _RELAY_HEARTBEAT_INTERVAL_S

            while not self._stop_event.is_set():
                try:
                    boundary = _read_stream_line(tls, buf)
                except socket.timeout:
                    _maybe_heartbeat()
                    continue
                if not boundary or b"--device-stream-boundary--" not in boundary:
                    continue

                part_headers: dict[str, str] = {}
                while True:
                    line = _read_stream_line(tls, buf)
                    if not line:
                        break
                    if b":" in line:
                        k, v = line.decode("latin1").split(":", 1)
                        part_headers[k.strip().lower()] = v.strip()

                if part_headers.get("x-if-encrypt") == "1":
                    raise TapoCloudError("Tapo Cloud relay returned encrypted video payload")

                length = int(part_headers.get("content-length", "0") or "0")
                content_type = part_headers.get("content-type", "").lower()
                if part_headers.get("x-session-id"):
                    session_id = part_headers["x-session-id"]
                if part_headers.get("x-data-sequence"):
                    last_data_seq = part_headers["x-data-sequence"]
                if length <= 0:
                    continue

                payload = _read_stream_exact(tls, buf, length)
                if "json" in content_type:
                    try:
                        msg = json.loads(payload.decode("utf-8", "replace"))
                    except json.JSONDecodeError:
                        msg = {}
                    if isinstance(msg, dict):
                        params = msg.get("params")
                        if isinstance(params, dict):
                            if params.get("session_id"):
                                session_id = str(params["session_id"])
                            if params.get("event_type") == "connection_closed":
                                return
                    continue

                client.sendall(payload)
                parts_since_ack += 1
                if parts_since_ack >= _RELAY_ACK_EVERY_PARTS and last_data_seq:
                    parts_since_ack = 0
                    ack = _build_relay_control_frame(
                        {"type": "notification", "params": {"event_type": "heartbeat"}},
                        sequence=control_seq,
                        data_received=last_data_seq,
                        session_id=session_id,
                    )
                    tls.sendall(ack)
                    control_seq += 1
                    next_heartbeat = time.monotonic() + _RELAY_HEARTBEAT_INTERVAL_S
                else:
                    _maybe_heartbeat()

        except (EOFError, BrokenPipeError, ConnectionResetError):
            pass
        except OSError as exc:
            if not self._stop_event.is_set():
                self._last_error = str(exc)
                logger.debug("Cloud relay bridge socket closed: %s", exc)
        except Exception as exc:
            if not self._stop_event.is_set():
                self._last_error = str(exc)
                logger.warning("Cloud relay bridge error: %s", exc)
        finally:
            with self._lock:
                for sock in (self._tls_sock, self._client_sock, self._server_sock):
                    if sock is not None:
                        try:
                            sock.close()
                        except OSError:
                            pass
                self._tls_sock = None
                self._client_sock = None
                self._server_sock = None


# ---------------------------------------------------------------------------
# StreamAdapter & ControlAdapter Implementations
# ---------------------------------------------------------------------------


class TapoCloudStreamAdapter(StreamAdapter):
    """On-demand Tapo Cloud Relay ``StreamAdapter`` for C210 and C460 KIT."""

    def __init__(
        self,
        config: CameraConfig,
        cloud_client: TapoCloudClient,
    ) -> None:
        self._config = config
        self._client = cloud_client
        self._state: CameraState = CameraState.SLEEPING
        self._bridge: CloudRelayBridge | None = None
        self._last_telemetry: SessionTelemetry | None = None
        self._device: dict[str, Any] | None = None

    def _open_blocking(
        self, quality: StreamQuality
    ) -> tuple[CloudRelayBridge, dict[str, Any], str, SessionTelemetry | None]:
        device = self._client.find_camera(self._config)
        resolution = "HD" if quality == StreamQuality.MAIN else "VGA"
        relay_params = self._client.request_relay(device, resolution=resolution)
        bridge = CloudRelayBridge(relay_params, self._client.verify_context)
        bridge.start()
        telemetry: SessionTelemetry | None = None
        if self._config.kind == CameraKind.C460_BATTERY:
            telemetry = self._client.get_device_telemetry(device)
        return bridge, device, resolution, telemetry

    async def open_stream(self, quality: StreamQuality = StreamQuality.SUB) -> StreamEndpoint:
        if self._bridge is not None:
            await self.close_stream()

        self._state = (
            CameraState.WAKING
            if self._config.kind == CameraKind.C460_BATTERY
            else CameraState.CONNECTING
        )
        try:
            bridge, device, resolution, telemetry = await asyncio.to_thread(
                self._open_blocking, quality
            )
        except BaseException:
            self._state = CameraState.ERROR
            raise

        self._bridge = bridge
        self._device = device
        if self._config.kind == CameraKind.C460_BATTERY:
            tel = telemetry or _extract_cloud_battery_telemetry(device)
            if tel is not None:
                self._last_telemetry = tel
        self._state = CameraState.LIVE

        qual_tag = "4K UHD" if (resolution == "HD" and self._config.kind == CameraKind.C460_BATTERY) else ("HD" if resolution == "HD" else "VGA")
        label = f"{self._config.name} · Cloud Relay ({qual_tag})"
        return StreamEndpoint(
            uri=bridge.uri,
            is_gst_pipeline=False,
            quality=quality,
            label=label,
            redacted_uri=bridge.uri,
        )

    def close_sync(self) -> None:
        bridge = self._bridge
        self._bridge = None
        self._state = CameraState.STOPPING
        try:
            if bridge is not None:
                bridge.close()
        finally:
            self._state = CameraState.SLEEPING

    async def close_stream(self) -> None:
        await asyncio.to_thread(self.close_sync)

    def get_state(self) -> CameraState:
        return self._state

    def get_last_telemetry(self) -> SessionTelemetry | None:
        return self._last_telemetry


class TapoCloudControlAdapter(ControlAdapter):
    """Async PTZ, presets, and privacy control over Tapo Cloud ``services-sync``."""

    def __init__(
        self,
        config: CameraConfig,
        cloud_client: TapoCloudClient,
    ) -> None:
        self._config = config
        self._client = cloud_client
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tapo-cloud-ctrl")

    def _device(self) -> dict[str, Any]:
        return self._client.find_camera(self._config)

    async def _run(self, fn: Any, *args: Any) -> Any:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, fn, *args)

    async def move_ptz(self, pan: float, tilt: float, duration_s: float = 0.25) -> None:
        step_x = int(round(max(-1.0, min(1.0, float(pan))) * 15))
        step_y = int(round(max(-1.0, min(1.0, float(tilt))) * 15))
        if step_x == 0 and step_y == 0:
            return
        await self._run(lambda: self._client.move_motor(self._device(), step_x, step_y))

    async def stop_ptz(self) -> None:
        # Cloud motorMove executes discrete bounded steps; no continuous stop needed.
        return None

    async def list_presets(self) -> list[tuple[str, str]]:
        return await self._run(lambda: self._client.list_presets(self._device()))

    async def goto_preset(self, preset_id: str) -> None:
        await self._run(lambda: self._client.goto_preset(self._device(), preset_id))

    async def get_privacy_mode(self) -> bool | None:
        return await self._run(lambda: self._client.get_privacy_mode(self._device()))

    async def set_privacy_mode(self, enabled: bool) -> bool:
        return await self._run(lambda: self._client.set_privacy_mode(self._device(), enabled))

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


__all__ = [
    "CloudRelayBridge",
    "TapoCloudClient",
    "TapoCloudControlAdapter",
    "TapoCloudError",
    "TapoCloudMfaRequiredError",
    "TapoCloudStreamAdapter",
    "create_cloud_ssl_context",
]

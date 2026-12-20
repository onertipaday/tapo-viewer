"""GNOME Keyring (libsecret) credential storage and log/diagnostic secret redaction.

Credentials are stored per ``camera_id`` with distinct account namespaces
(``c210_camera_account`` vs ``c460_tapo_cloud``) exclusively in the OS keyring.
Passwords are NEVER written to TOML configuration files, argv, or Dropbox.
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from collections.abc import Iterable
from urllib.parse import quote, quote_plus

logger = logging.getLogger(__name__)

ACCOUNT_C210_CAMERA = "c210_camera_account"
ACCOUNT_C460_CLOUD = "c460_tapo_cloud"
ACCOUNT_TAPO_CLOUD_SESSION = "tapo_cloud_session"

_SCHEMA_NAME = "io.github.onertipaday.TapoViewer.Credential"
_URL_CRED_RE = re.compile(
    r"\b((?:rtsp|rtsps|tapo|https?|wss?)://)([^\s?,;'\"]+)@(?=\S)",
    flags=re.IGNORECASE,
)


def _redact_url_userinfo(match: re.Match[str]) -> str:
    scheme, userinfo = match.group(1), match.group(2)
    if ":" in userinfo:
        return f"{scheme}***:***@"
    return f"{scheme}***@"


class KeyringError(RuntimeError):
    """Raised when the system keyring backend cannot complete an operation."""


def default_account_type(camera_id_or_kind: str) -> str:
    """Infer the canonical credential account type from a camera id or kind."""
    lowered = camera_id_or_kind.lower()
    if "c460" in lowered or "battery" in lowered or "cloud" in lowered:
        return ACCOUNT_C460_CLOUD
    return ACCOUNT_C210_CAMERA


def redact_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """Scrub raw passwords, URL-encoded passwords, and URI credentials from text.

    Handles:
    - ``rtsp://user:pass@``, ``rtsps://user:pass@``, ``tapo://user:pass@``,
      ``http(s)://user:pass@``, ``ws(s)://user:pass@`` (including emails with ``@``
      in the username portion such as ``tapo://user@example.com:secret@host``).
    - Raw secret strings and their URL-encoded variants (``quote(..., safe='')``,
      ``quote_plus(...)``, and ``quote(...)``).
    """
    if not text:
        return text

    sanitized = _URL_CRED_RE.sub(_redact_url_userinfo, text)

    variants: set[str] = set()
    for raw in secrets:
        if not raw:
            continue
        variants.add(raw)
        variants.add(quote(raw, safe=""))
        variants.add(quote_plus(raw))
        variants.add(quote(raw))

    # Replace longest variants first so shorter substrings do not leave fragments.
    for token in sorted((v for v in variants if v), key=len, reverse=True):
        sanitized = sanitized.replace(token, "***")

    return sanitized


class CredentialStoreBase(ABC):
    """Abstract interface for per-camera secret storage."""

    @abstractmethod
    def set_password(
        self,
        camera_id: str,
        password: str,
        *,
        account_type: str = "",
        label: str | None = None,
    ) -> None:
        """Store or overwrite the password for ``(camera_id, account_type)``."""

    @abstractmethod
    def get_password(self, camera_id: str, *, account_type: str = "") -> str | None:
        """Return stored password for ``(camera_id, account_type)`` or ``None``."""

    @abstractmethod
    def delete_password(self, camera_id: str, *, account_type: str = "") -> bool:
        """Delete stored password; return ``True`` if an entry was removed."""

    def has_password(self, camera_id: str, *, account_type: str = "") -> bool:
        """Return ``True`` if a non-empty password exists for this camera."""
        val = self.get_password(camera_id, account_type=account_type)
        return bool(val)


class MemoryCredentialStore(CredentialStoreBase):
    """In-memory credential store for unit tests and mock/sandbox runs."""

    def __init__(self, initial: dict[tuple[str, str], str] | None = None) -> None:
        self._store: dict[tuple[str, str], str] = {}
        if initial:
            for (cam_id, acct), secret in initial.items():
                self._store[(cam_id, acct or "default")] = secret

    @staticmethod
    def _key(camera_id: str, account_type: str) -> tuple[str, str]:
        return (camera_id, account_type or "default")

    def set_password(
        self,
        camera_id: str,
        password: str,
        *,
        account_type: str = "",
        label: str | None = None,
    ) -> None:
        if not camera_id:
            raise ValueError("camera_id must be non-empty")
        self._store[self._key(camera_id, account_type)] = password

    def get_password(self, camera_id: str, *, account_type: str = "") -> str | None:
        return self._store.get(self._key(camera_id, account_type))

    def delete_password(self, camera_id: str, *, account_type: str = "") -> bool:
        return self._store.pop(self._key(camera_id, account_type), None) is not None

    def list_keys(self) -> list[tuple[str, str]]:
        """Return stored ``(camera_id, account_type)`` keys (never values)."""
        return sorted(self._store.keys())


class CredentialStore(CredentialStoreBase):
    """GNOME Keyring backend backed by ``gi.repository.Secret`` (libsecret 1)."""

    def __init__(self, *, collection: str | None = None) -> None:
        self._secret = None
        self._glib = None
        self._schema = None
        self._collection = collection
        self._load_backend()

    def _load_backend(self) -> None:
        try:
            import gi

            gi.require_version("Secret", "1")
            from gi.repository import GLib, Secret

            self._secret = Secret
            self._glib = GLib
            self._schema = Secret.Schema.new(
                _SCHEMA_NAME,
                Secret.SchemaFlags.NONE,
                {
                    "camera_id": Secret.SchemaAttributeType.STRING,
                    "account_type": Secret.SchemaAttributeType.STRING,
                },
            )
            if self._collection is None:
                self._collection = Secret.COLLECTION_DEFAULT
        except Exception as exc:
            logger.debug("libsecret backend unavailable: %s", exc)
            self._secret = None
            self._schema = None

    @property
    def available(self) -> bool:
        """Return ``True`` if ``gi.repository.Secret`` loaded cleanly."""
        return self._secret is not None and self._schema is not None

    @staticmethod
    def _attrs(camera_id: str, account_type: str) -> dict[str, str]:
        if not camera_id:
            raise ValueError("camera_id must be non-empty")
        return {
            "camera_id": camera_id,
            "account_type": account_type or "default",
        }

    def set_password(
        self,
        camera_id: str,
        password: str,
        *,
        account_type: str = "",
        label: str | None = None,
    ) -> None:
        if not self.available:
            raise KeyringError("GNOME Keyring (gi.repository.Secret 1) is unavailable")
        attrs = self._attrs(camera_id, account_type)
        entry_label = label or f"Tapo Viewer ({camera_id} · {attrs['account_type']})"
        try:
            ok = self._secret.password_store_sync(
                self._schema,
                attrs,
                self._collection,
                entry_label,
                password,
                None,
            )
            if not ok:
                raise KeyringError(f"Keyring refused to store credential for {camera_id}")
        except KeyringError:
            raise
        except Exception as exc:
            raise KeyringError(f"Failed to store credential for {camera_id}: {exc}") from exc

    def get_password(self, camera_id: str, *, account_type: str = "") -> str | None:
        if not self.available:
            raise KeyringError("GNOME Keyring (gi.repository.Secret 1) is unavailable")
        attrs = self._attrs(camera_id, account_type)
        try:
            return self._secret.password_lookup_sync(self._schema, attrs, None)
        except Exception as exc:
            raise KeyringError(f"Failed to read credential for {camera_id}: {exc}") from exc

    def delete_password(self, camera_id: str, *, account_type: str = "") -> bool:
        if not self.available:
            raise KeyringError("GNOME Keyring (gi.repository.Secret 1) is unavailable")
        attrs = self._attrs(camera_id, account_type)
        try:
            return bool(self._secret.password_clear_sync(self._schema, attrs, None))
        except Exception as exc:
            raise KeyringError(f"Failed to delete credential for {camera_id}: {exc}") from exc

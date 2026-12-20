"""Platform integration, security hygiene, config, keyring, suspend, and process supervision."""

from tapo_viewer.platform.config import AppConfig, default_cameras, load_config, save_config
from tapo_viewer.platform.keyring import (
    ACCOUNT_C210_CAMERA,
    ACCOUNT_C460_CLOUD,
    ACCOUNT_TAPO_CLOUD_SESSION,
    CredentialStore,
    CredentialStoreBase,
    KeyringError,
    MemoryCredentialStore,
    default_account_type,
    redact_secrets,
)
from tapo_viewer.platform.network import (
    NetworkChangeMonitor,
    detect_transport,
    get_active_network_connections,
    get_current_wifi_ssid,
)
from tapo_viewer.platform.paths import (
    APP_ID,
    APP_SLUG,
    assert_not_in_dropbox,
    config_dir,
    config_file,
    data_dir,
    recordings_dir,
    runtime_dir,
    snapshots_dir,
)
from tapo_viewer.platform.process import ManagedSubprocess, write_private_runtime_file
from tapo_viewer.platform.suspend import SuspendMonitor

__all__ = [
    "ACCOUNT_C210_CAMERA",
    "ACCOUNT_C460_CLOUD",
    "ACCOUNT_TAPO_CLOUD_SESSION",
    "APP_ID",
    "APP_SLUG",
    "AppConfig",
    "CredentialStore",
    "CredentialStoreBase",
    "KeyringError",
    "ManagedSubprocess",
    "MemoryCredentialStore",
    "NetworkChangeMonitor",
    "SuspendMonitor",
    "assert_not_in_dropbox",
    "config_dir",
    "config_file",
    "data_dir",
    "default_account_type",
    "default_cameras",
    "detect_transport",
    "get_active_network_connections",
    "get_current_wifi_ssid",
    "load_config",
    "recordings_dir",
    "redact_secrets",
    "runtime_dir",
    "save_config",
    "snapshots_dir",
    "write_private_runtime_file",
]

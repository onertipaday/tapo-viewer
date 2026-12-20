"""XDG-compliant runtime, configuration, and snapshot paths with Dropbox guard.

This project lives in a Dropbox-synced folder during development. Credentials,
virtual environments, runtime files, snapshots, and logs MUST NEVER be written
inside Dropbox. Every directory helper here enforces ``assert_not_in_dropbox``.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

APP_ID = "io.github.onertipaday.TapoViewer"
APP_SLUG = "tapo-viewer"


def _dropbox_roots() -> list[Path]:
    """Return known Dropbox root directories to forbid."""
    roots: list[Path] = [Path.home() / "Dropbox"]
    env_dropbox = os.environ.get("DROPBOX_DIR", "").strip()
    if env_dropbox:
        roots.append(Path(env_dropbox))
    resolved: list[Path] = []
    for root in roots:
        try:
            resolved.append(root.expanduser().resolve(strict=False))
        except OSError:
            resolved.append(root.expanduser())
    return resolved


def assert_not_in_dropbox(path: Path | str) -> None:
    """Raise ``ValueError`` if ``path`` (raw or resolved) resides inside Dropbox."""
    raw = Path(path).expanduser()
    resolved = raw.resolve(strict=False)

    for candidate in (raw, resolved):
        for part in candidate.parts:
            if part.lower() == "dropbox":
                raise ValueError(
                    f"Refusing to read/write sensitive or runtime path inside Dropbox: {resolved}"
                )

    for root in _dropbox_roots():
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        raise ValueError(
            f"Refusing to read/write sensitive or runtime path inside Dropbox ({root}): {resolved}"
        )


def config_dir(*, create: bool = True) -> Path:
    """Return ``$XDG_CONFIG_HOME/tapo-viewer`` or ``~/.config/tapo-viewer``."""
    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_config).expanduser() if xdg_config else (Path.home() / ".config")
    target = base / APP_SLUG
    assert_not_in_dropbox(target)
    if create:
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(target, 0o700)
        except OSError:
            pass
    return target


def config_file(*, create_dir: bool = True) -> Path:
    """Return the default TOML config path outside Dropbox."""
    return config_dir(create=create_dir) / "config.toml"


def runtime_dir(*, create: bool = True) -> Path:
    """Return private ``0700`` runtime directory (``$XDG_RUNTIME_DIR/tapo-viewer``).

    Falls back to ``/tmp/tapo-viewer-<uid>`` (mode ``0700``) when
    ``XDG_RUNTIME_DIR`` is unset or unusable.
    """
    uid = os.getuid()
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    candidates: list[Path] = []
    if xdg_runtime:
        candidates.append(Path(xdg_runtime).expanduser() / APP_SLUG)
    candidates.append(Path(f"/tmp/{APP_SLUG}-{uid}"))

    last_error: Exception | None = None
    for idx, target in enumerate(candidates):
        assert_not_in_dropbox(target)
        if not create:
            return target
        try:
            if target.is_symlink():
                raise PermissionError(f"Runtime directory must not be a symlink: {target}")
            target.mkdir(parents=True, exist_ok=True, mode=0o700)
            st = os.lstat(target)
            if not stat.S_ISDIR(st.st_mode):
                raise PermissionError(f"Runtime path is not a directory: {target}")
            if st.st_uid != uid:
                raise PermissionError(
                    f"Runtime directory {target} is owned by uid {st.st_uid}, expected {uid}"
                )
            os.chmod(target, 0o700)
            return target
        except OSError as exc:
            last_error = exc
            if idx == len(candidates) - 1:
                raise
            continue

    assert last_error is not None
    raise last_error


def snapshots_dir(*, create: bool = True) -> Path:
    """Return ``~/Pictures/Tapo`` (or ``$TAPO_VIEWER_SNAPSHOTS_DIR`` override)."""
    override = os.environ.get("TAPO_VIEWER_SNAPSHOTS_DIR", "").strip()
    target = Path(override).expanduser() if override else (Path.home() / "Pictures" / "Tapo")
    assert_not_in_dropbox(target)
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target


def recordings_dir(*, create: bool = True) -> Path:
    """Return ``~/Videos/Tapo`` (or ``$TAPO_VIEWER_RECORDINGS_DIR`` override)."""
    override = os.environ.get("TAPO_VIEWER_RECORDINGS_DIR", "").strip()
    target = Path(override).expanduser() if override else (Path.home() / "Videos" / "Tapo")
    assert_not_in_dropbox(target)
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target


def data_dir(*, create: bool = True) -> Path:
    """Return ``$XDG_DATA_HOME/tapo-viewer`` or ``~/.local/share/tapo-viewer``."""
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data).expanduser() if xdg_data else (Path.home() / ".local" / "share")
    target = base / APP_SLUG
    assert_not_in_dropbox(target)
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target

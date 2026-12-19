"""GTK4 + Libadwaita user interface for Tapo Viewer."""

from __future__ import annotations

from typing import Any

__all__ = [
    "C210CameraCard",
    "C460CameraCard",
    "C460SafetyBar",
    "FocusView",
    "TapoPreferencesDialog",
    "TapoViewerApplication",
    "TapoViewerWindow",
    "main",
]


def __getattr__(name: str) -> Any:
    if name in ("TapoViewerApplication", "main"):
        from tapo_viewer.ui import app as _app

        return getattr(_app, name)
    if name == "TapoViewerWindow":
        from tapo_viewer.ui.window import TapoViewerWindow

        return TapoViewerWindow
    if name in ("C210CameraCard", "C460CameraCard", "C460SafetyBar"):
        from tapo_viewer.ui import camera_card as _cards

        return getattr(_cards, name)
    if name == "FocusView":
        from tapo_viewer.ui.focus_view import FocusView

        return FocusView
    if name == "TapoPreferencesDialog":
        from tapo_viewer.ui.preferences import TapoPreferencesDialog

        return TapoPreferencesDialog
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

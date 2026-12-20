"""Adw.Application entrypoint (`io.github.onertipaday.TapoViewer`) and CLI launcher."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")

from gi.repository import Adw, Gio

from tapo_viewer.media.mock_sources import MockC460Scenario
from tapo_viewer.platform.config import AppConfig, load_config
from tapo_viewer.platform.keyring import CredentialStoreBase
from tapo_viewer.platform.paths import APP_ID
from tapo_viewer.ui.window import TapoViewerWindow

logger = logging.getLogger(__name__)


class TapoViewerApplication(Adw.Application):
    """Single-instance Libadwaita desktop application for Tapo C210 & C460 KIT."""

    def __init__(
        self,
        *,
        config: AppConfig | None = None,
        credential_store: CredentialStoreBase | None = None,
        mock_mode: bool | None = None,
        compact_mode: bool | None = None,
        connection_mode: str | None = None,
        mock_scenario: str | None = None,
        mock_wake_delay_s: float = 1.2,
        force_headless: bool = False,
        persist_config: bool = True,
        non_unique: bool = False,
    ) -> None:
        flags = (
            Gio.ApplicationFlags.NON_UNIQUE
            if non_unique
            else Gio.ApplicationFlags.DEFAULT_FLAGS
        )
        super().__init__(application_id=APP_ID, flags=flags)

        self._config = config
        self._credential_store = credential_store
        self._mock_mode = mock_mode
        self._compact_mode = compact_mode
        self._connection_mode = connection_mode
        self._mock_scenario = mock_scenario
        self._mock_wake_delay_s = mock_wake_delay_s
        self._force_headless = force_headless
        self._persist_config = persist_config
        self._window: TapoViewerWindow | None = None

        self.connect("activate", self._on_activate)
        self.connect("shutdown", self._on_shutdown)

    @property
    def window(self) -> TapoViewerWindow | None:
        return self._window

    def _on_activate(self, _app: Adw.Application) -> None:
        if self._window is None:
            cfg = self._config if self._config is not None else load_config()
            self._window = TapoViewerWindow(
                application=self,
                config=cfg,
                credential_store=self._credential_store,
                mock_mode=self._mock_mode,
                compact_mode=self._compact_mode,
                connection_mode=self._connection_mode,
                mock_scenario=self._mock_scenario,
                mock_wake_delay_s=self._mock_wake_delay_s,
                force_headless=self._force_headless,
                persist_config=self._persist_config,
            )
        # Single-instance activation raises existing window instantaneously
        self._window.present()

    def _on_shutdown(self, _app: Adw.Application) -> None:
        if self._window is not None:
            self._window.shutdown()
            self._window = None


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tapo-viewer",
        description=(
            "Fast, battery-safe Fedora 45 GNOME/Wayland desktop viewer for "
            "Tapo C210 (indoor wired) and Tapo C460 KIT (outdoor battery + solar)."
        ),
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        default=None,
        help="Launch immediately with deterministic Mock C210 + Mock C460 Simulator",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        default=None,
        help="Start in compact 680x420 Glance window layout",
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "lan", "cloud"),
        default=None,
        help="Connection transport: auto (LAN at home, Cloud away), lan, or cloud",
    )
    parser.add_argument(
        "--scenario",
        type=str,
        default=None,
        help=(
            "Mock C460 scenario: normal, delayed_wake, auth_failure, "
            "zero_byte, stall, cancel_during_wake, failed_teardown"
        ),
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging (secrets are always redacted)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint registered as `tapo-viewer`."""
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )

    scenario: str | None = args.scenario
    if scenario is not None:
        try:
            MockC460Scenario.from_cli(scenario)
        except ValueError as exc:
            parser.error(str(exc))

    mock_flag = True if (args.mock or scenario is not None) else None

    app = TapoViewerApplication(
        mock_mode=mock_flag,
        compact_mode=True if args.compact else None,
        connection_mode=args.mode,
        mock_scenario=scenario,
    )
    # Pass empty argv to Gio.Application so custom argparse flags are not re-parsed by GTK
    return int(app.run([]))


if __name__ == "__main__":
    raise SystemExit(main())

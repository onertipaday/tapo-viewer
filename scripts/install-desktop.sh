#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"

APP_ID="io.github.onertipaday.TapoViewer"
APPS_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/applications"
ICONS_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/icons/hicolor/scalable/apps"
VENV_BIN="${XDG_DATA_HOME:-${HOME}/.local/share}/tapo-viewer/venv/bin/tapo-viewer"

mkdir -p "${APPS_DIR}" "${ICONS_DIR}"

install -m 0644 "${REPO_ROOT}/data/icons/${APP_ID}.svg" "${ICONS_DIR}/${APP_ID}.svg"

DESKTOP_SRC="${REPO_ROOT}/data/${APP_ID}.desktop"
DESKTOP_DST="${APPS_DIR}/${APP_ID}.desktop"

if [[ -x "${VENV_BIN}" ]]; then
    sed "s|^Exec=tapo-viewer|Exec=${VENV_BIN}|g" "${DESKTOP_SRC}" > "${DESKTOP_DST}"
else
    install -m 0644 "${DESKTOP_SRC}" "${DESKTOP_DST}"
fi
chmod 0644 "${DESKTOP_DST}"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${APPS_DIR}" || true
fi

if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-${HOME}/.local/share}/icons/hicolor" 2>/dev/null || true
fi

echo "Installed desktop entry: ${DESKTOP_DST}"
echo "Installed scalable icon: ${ICONS_DIR}/${APP_ID}.svg"
if [[ -x "${VENV_BIN}" ]]; then
    echo "Bound Exec= to venv binary: ${VENV_BIN}"
else
    echo "Note: ${VENV_BIN} not found yet; Exec= uses 'tapo-viewer' from PATH."
fi

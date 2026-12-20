# Tapo Viewer (Linux · GTK4 / Libadwaita / GStreamer)

Fast, native **GTK4 + Libadwaita + GStreamer** Linux desktop viewer designed for an asymmetric two-camera TP-Link Tapo setup:

- **Tapo C210 (Indoor, wired):** Always-ready low-latency direct GStreamer RTSP (`stream2` in 2-up dashboard, auto-upgrading to `stream1` 3MP HD in Focus view) with local & remote PTZ, presets, 1-click dashboard physical privacy shutter (`P`), and optional **Auto-Privacy at Home** (closes lens shutter on Home LAN, re-arms when away) — **no mandatory `go2rtc` sidecar**.
- **Tapo C460 KIT (Outdoor, battery + solar):** Strictly **on-demand Click-to-Wake** (never auto-wakes on launch, never polled in background). Shows a memory-only timestamped last frame while sleeping, an always-visible `[● LIVE countdown | +2m | End Live View]` safety bar while live, automatic teardown on timer expiry / window close / laptop suspend (`org.freedesktop.login1` `PrepareForSleep`), real battery & solar telemetry during active wakes, **Hybrid 4K UHD (`3840×2160` H.265)** upgrade on demand, and isolated ephemeral `go2rtc` handling with `0600` runtime config and `PR_SET_PDEATHSIG` orphan protection.
- **Hybrid Home LAN + Tapo Cloud Relay:** Works automatically both inside your house (fast LAN) and away from home (encrypted Tapo Cloud Relay with 2FA/MFA support) — **zero port forwarding and zero extra home server required**.
- **SD-Card Recordings Timeline & One-Click MP4 Export:** Browse the last 14 days of microSD recordings on both cameras (inside or outside home), filter Motion Events, play instantly, or export lossless MP4s to `~/Videos/Tapo/`.

> **User Manual (Bilingual EN / IT):** [`docs/Tapo_Viewer_Manual_EN_IT.pdf`](./docs/Tapo_Viewer_Manual_EN_IT.pdf) (reproducible Typst source: [`docs/manual_en_it.typ`](./docs/manual_en_it.typ))
>
> **Scope & Disclaimer:** Tapo Viewer is an independent, unofficial open-source project and is not affiliated with or endorsed by TP-Link / Tapo. It is tested live on **Tapo C210 (HW 1.0, FW 1.5.2)** and **Tapo C460 KIT (HW 1.0, FW 1.2.2)** and should work with many other Tapo C2xx wired and C4xx battery cameras that use standard Tapo RTSP/ONVIF and Tapo Cloud endpoints. Version `0.3.0` is purpose-built around a focused **2-camera asymmetric layout** (1 wired + 1 battery) rather than a generic N-camera NVR — PRs to generalize multi-camera grids are welcome.

---

## Screenshots (Mock Mode)

| 2-Up Dashboard (C210 Live + C460 Battery Sleeping) | Focus View (C460 Awake + Always-Visible Safety Bar) |
|---|---|
| ![Dashboard Mock Mode](./docs/screenshots/dashboard-mock.png) | ![Focus View C460 Mock Mode](./docs/screenshots/focus-c460-mock.png) |

---

## Quick Start (Mock Mode — No Cameras Required)

Try the full UI immediately with your system Python (no cameras or venv needed):

```bash
PYTHONPATH=src /usr/bin/python3 -m tapo_viewer.ui.app --mock
```

Useful launch flags:
- `--mock`: Deterministic synthetic Tapo C210 + Tapo C460 battery/solar simulator.
- `--compact`: Start in compact "Glance" window mode (`680×420`, toggle anytime with `Ctrl+G`).
- `--mode <auto|lan|cloud>`: Transport selection — `auto` (default: Home LAN when at home, automatic Tapo Cloud Relay when away), `lan` (local only), or `cloud` (force Tapo Cloud Relay).
- `--scenario <normal|delayed_wake|auth_failure|zero_byte|stall>`: Test C460 edge cases visually.

---

## Linux Installation

### 1. System Packages (GTK4, Libadwaita, GStreamer, libsecret, ffmpeg)

**Fedora (primary target — tested on Fedora 45 GNOME / Wayland):**
```bash
sudo dnf install -y \
  python3-gobject gtk4 libadwaita libsecret ffmpeg \
  gstreamer1-plugins-base gstreamer1-plugins-good gstreamer1-plugins-bad-free \
  gstreamer1-plugin-libav gstreamer1-plugin-gtk4 gstreamer1-vaapi
```

**Debian / Ubuntu:**
```bash
sudo apt install -y \
  python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-secret-1 ffmpeg \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad \
  gstreamer1.0-libav gstreamer1.0-gtk4 gstreamer1.0-vaapi
```

**Arch Linux:**
```bash
sudo pacman -S --needed \
  python-gobject gtk4 libadwaita libsecret ffmpeg \
  gst-plugins-base gst-plugins-good gst-plugins-bad gst-libav gst-plugin-gtk gst-vaapi
```

> **Optional (`go2rtc`):** Only needed if you want local LAN `720p` sub-stream wakes for Tapo C460 (`~/.local/bin/go2rtc` or on `$PATH`). Tapo C210 LAN RTSP, Tapo Cloud Relay (including C460 4K UHD), and SD-card MP4 downloads work without `go2rtc`.

### 2. Python Virtual Environment (Outside Synced Folders)

Create a `--system-site-packages` venv (so PyGObject/GTK4/GStreamer system bindings remain visible) and install in editable mode:

```bash
/usr/bin/python3 -m venv --system-site-packages ~/.local/share/tapo-viewer/venv
~/.local/share/tapo-viewer/venv/bin/pip install --no-build-isolation -e ".[tapo,dev]"
```

> **Dropbox / cloud-sync hygiene:** Never create virtual environments, logs, snapshots, runtime configs, or credentials inside a synced checkout. All runtime data lives under standard XDG directories (`~/.config/tapo-viewer`, `$XDG_RUNTIME_DIR/tapo-viewer`, `~/.local/share/tapo-viewer`, `~/Pictures/Tapo`, `~/Videos/Tapo`), and all passwords/tokens live exclusively in **GNOME Keyring** (`libsecret`).

### 3. Desktop Launcher & Icon

Install the GNOME `.desktop` entry and SVG icon into `~/.local/share/`:

```bash
./scripts/install-desktop.sh
```

---

## Hardware Probe CLI (Optional LAN Diagnostics)

Verify GStreamer hardware decoders (`nvh264dec` / `nvh265dec` / `vaapi`), C210 RTSP + PTZ/privacy, and C460 cold-wake / teardown / `SIGKILL` recovery on your home LAN:

```bash
PYTHONPATH=src:. /usr/bin/python3 tools/tapo_probe.py --help
```

The probe reads secrets interactively or from GNOME Keyring, redacts all credentials from output, and writes its Markdown report to `/tmp/tapo-probe-report.md`.

---

## Security & Storage Layout

| Purpose | Location | Permissions / Guard |
|---|---|---|
| Non-secret app config | `$XDG_CONFIG_HOME/tapo-viewer/config.toml` (`~/.config/tapo-viewer/config.toml`) | `0600`, zero passwords |
| Passwords & Cloud session tokens | GNOME Keyring (`gi.repository.Secret` 1) | Encrypted OS keyring, separate per-camera keys |
| Ephemeral runtime files (`go2rtc` config, temp Play MP4) | `$XDG_RUNTIME_DIR/tapo-viewer/` (fallback `/tmp/tapo-viewer-$UID`) | Dir `0700`, files `0600`, deleted on exit |
| User snapshots (`S` key) | `~/Pictures/Tapo/` | Saved only on explicit user action |
| Exported SD clips (*Save MP4*) | `~/Videos/Tapo/` | Saved only on explicit user action |
| C460 last-seen preview frame | RAM only | Cleared immediately on exit / privacy mode |

---

## Keyboard Shortcuts

- `1` / `2`: Focus Tapo C210 or Tapo C460
- `Esc`: Return from Focus view to 2-up dashboard
- `Arrow keys` / `WASD`: Pan & tilt C210 in Focus view
- `S`: Save snapshot PNG to `~/Pictures/Tapo`
- `H`: Open SD-Card Recordings timeline & MP4 downloader (`~/Videos/Tapo`)
- `P`: Toggle Tapo C210 physical privacy shutter
- `M`: Mute / unmute audio (muted by default)
- `F`: Toggle fullscreen
- `Ctrl+G`: Toggle compact Glance mode (`680×420`)
- `Ctrl+,`: Open Preferences

---

## Running Tests

```bash
PYTHONPATH=src:. /usr/bin/python3 -m unittest discover -s tests -v
# or with pytest inside ~/.local/share/tapo-viewer/venv:
~/.local/share/tapo-viewer/venv/bin/pytest
```

---

## Project Status (v0.3.0)

- **Phase 0 (Home-LAN Hardware Verification) — Complete:** C210 direct RTSP (`stream2` / `stream1` 3MP HD, hardware `nvh264dec`), PTZ presets, privacy shutter; C460 KIT on-demand `go2rtc` wake (~4.8s), clean ~5 ms teardown, `0600` unlink, and `PR_SET_PDEATHSIG` `SIGKILL` recovery.
- **Phase 1 (Native GNOME Desktop App v0.1.0) — Complete:** Out-of-Dropbox venv, GNOME Keyring (`io.github.onertipaday.TapoViewer.Credential`), `0600` TOML config, and desktop launcher.
- **Phase 2 (Remote Access — Hybrid Home LAN + Tapo Cloud Relay) — Complete:** Pure-stdlib Tapo Cloud CIPC relay client + loopback MPEG-TS bridge (`127.0.0.1`), 2FA/MFA dialog, live Inside/Outside Wi-Fi & `Gio.NetworkMonitor` auto-switching, clickable header mode pill, and `--mode` CLI flag.
- **Phase 3 (C460 Hybrid 4K UHD + Real Battery Telemetry & SD-Card Recordings) — Complete:**
  - `C460HybridAdapter`: fast local LAN `go2rtc` (`720p Sub`) at home, automatic Cloud Relay wake fallback from deep sleep, on-demand **4K UHD (`3840×2160` H.265 `nvh265dec`)** upgrade even at home, and real **battery % & solar charging** strictly during active wakes.
  - Native Libadwaita **SD-Card Recordings Timeline & MP4 Downloader** (`H` shortcut): 14-day calendar, Motion-Only filter, ephemeral Play, and lossless `ffmpeg` MP4 export to `~/Videos/Tapo/`.
  - Bilingual (**EN / IT**) 8-page PDF User Manual & full test suite passing (**85/85**).

---

## Roadmap

- **Multi-camera generalization:** Optional N-camera configuration beyond the 2-camera wired + battery layout.
- **Flatpak packaging:** Sandboxed Flatpak distribution using GNOME portals & Secret portal.
- **Optional Tailscale subnet router guide & local AI alerts:** Private LAN-only remote access alternative and optional GPU-accelerated local person/package alerts.

---

## License & Attribution

Released under the **MIT License** — see [`LICENSE`](./LICENSE).

The pure-Python Tapo Cloud CIPC relay protocol client in `src/tapo_viewer/adapters/tapo_cloud.py` is adapted from the MIT-licensed [`filirnd/topo`](https://github.com/filirnd/topo) project.

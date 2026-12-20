# Tapo Viewer (Fedora GNOME / Wayland)

Fast, native **GTK4 + Libadwaita + GStreamer** desktop live viewer designed for an asymmetric two-camera home setup:

- **Tapo C210 (Indoor, wired):** Always-ready low-latency direct GStreamer RTSP (`stream2` in 2-up dashboard, auto-upgrading to `stream1` 3MP HD in Focus view) with local PTZ, presets, and privacy shutter control — **no mandatory `go2rtc` sidecar**.
- **Tapo C460 KIT (Outdoor, battery + solar):** Strictly **on-demand Click-to-Wake** (never auto-wakes on launch, never polled in background). Shows a memory-only timestamped last frame while sleeping, an always-visible `[● LIVE countdown | +2m | End Live View]` safety bar while live, automatic teardown on timer expiry / window close / laptop suspend (`org.freedesktop.login1` `PrepareForSleep`), and an isolated ephemeral adapter (`go2rtc` / `pytapo`) with `0600` runtime config and orphan-proof `PR_SET_PDEATHSIG` process-group cleanup.

> **User Manual (EN / IT):** See [`docs/Tapo_Viewer_Manual_EN_IT.pdf`](./docs/Tapo_Viewer_Manual_EN_IT.pdf) (compiled from [`docs/manual_en_it.typ`](./docs/manual_en_it.typ)).
>
> **Dropbox hygiene:** Never create virtual environments, logs, snapshots, runtime configs, or credentials inside a Dropbox-synced checkout. All runtime artifacts live under XDG directories outside Dropbox (`~/.config/tapo-viewer`, `$XDG_RUNTIME_DIR/tapo-viewer`, `~/.local/share/tapo-viewer`, `~/Pictures/Tapo`), and all passwords are stored exclusively in **GNOME Keyring** (`libsecret`).

---

## Quick Start (Mock Mode — No Cameras Required)

Launch directly with Fedora's system Python (no venv needed to try mock mode):

```bash
PYTHONPATH=src /usr/bin/python3 -m tapo_viewer.ui.app --mock
```

Useful launch flags:
- `--mock`: Deterministic synthetic Tapo C210 + Tapo C460 battery/solar simulator.
- `--compact`: Start in compact "Glance" window mode (`680×420`, toggle anytime with `Ctrl+G`).
- `--mode <auto|lan|cloud>`: Transport selection — `auto` (default: Home LAN when at home, automatic Tapo Cloud Relay when away), `lan` (local only), or `cloud` (force Tapo Cloud Relay).
- `--scenario <normal|delayed_wake|auth_failure|zero_byte|stall>`: Test C460 edge cases visually.

---

## Fedora 45 Setup (Outside Dropbox)

1. **Verify Fedora system packages** (GTK4, Libadwaita, GStreamer + VA-API, libsecret):
   ```bash
   sudo dnf install -y \
     python3-gobject gtk4 libadwaita libsecret \
     gstreamer1-plugins-base gstreamer1-plugins-good gstreamer1-plugins-bad-free \
     gstreamer1-plugin-libav gstreamer1-plugin-gtk4 gstreamer1-vaapi
   ```

2. **Create a system-site-packages venv OUTSIDE Dropbox** and install in editable mode:
   ```bash
   /usr/bin/python3 -m venv --system-site-packages ~/.local/share/tapo-viewer/venv
   ~/.local/share/tapo-viewer/venv/bin/pip install --no-build-isolation -e .
   ```
   Optional extras (when you want real `pytapo` control / C460 probing or `pytest`):
   ```bash
   ~/.local/share/tapo-viewer/venv/bin/pip install --no-build-isolation -e ".[tapo,dev]"
   ```

3. **Install GNOME desktop launcher & icon** (`~/.local/share/applications/` and `~/.local/share/icons/hicolor/scalable/apps/`):
   ```bash
   ./scripts/install-desktop.sh
   ```

---

## Phase 0 Home-LAN Hardware Probe

Before enabling live C460 streaming on your home LAN, run the Phase 0 probe CLI to verify:
1. **C210** RTSP `stream1` / `stream2` playback, GStreamer VA-API decoder/caps negotiation, and PTZ/privacy control.
2. **C460** 4-capability matrix: cold wake from deep sleep, auth/negotiation, decoded frames on `subtype=0` vs `subtype=1` (catching the `X-If-Encrypt: 1` zero-byte condition), clean session release & return to sleep, SIGKILL recovery, and WAN-blocked LAN-only behavior.

```bash
PYTHONPATH=src:. /usr/bin/python3 tools/tapo_probe.py --help
```

The probe reads secrets interactively or from GNOME Keyring, redacts all credentials from output, and writes its Markdown report to `/tmp/tapo-probe-report.md` (never inside Dropbox).

---

## Security & Storage Layout

| Purpose | Location | Permissions / Guard |
|---|---|---|
| Non-secret app config | `$XDG_CONFIG_HOME/tapo-viewer/config.toml` (`~/.config/tapo-viewer/config.toml`) | `0600`, zero passwords |
| Passwords (C210 Camera Account & C460 Tapo Cloud) | GNOME Keyring (`gi.repository.Secret` 1) | Separate per-`camera_id` entries |
| Ephemeral runtime files (`go2rtc` config) | `$XDG_RUNTIME_DIR/tapo-viewer/` (fallback `/tmp/tapo-viewer-$UID`) | Dir `0700`, files `0600`, deleted on exit |
| User snapshots (`S` key) | `~/Pictures/Tapo/` | Saved only on explicit user action |
| C460 last-seen preview frame | RAM only | Cleared immediately on privacy mode |

---

## Keyboard Shortcuts

- `1` / `2`: Focus Tapo C210 or Tapo C460
- `Esc`: Return from Focus view to 2-up dashboard
- `Arrow keys` / `WASD`: Pan & tilt C210 in Focus view
- `S`: Save snapshot PNG to `~/Pictures/Tapo`
- `H`: Open SD-Card Recordings timeline & MP4 downloader (`~/Videos/Tapo`)
- `M`: Mute / unmute audio (muted by default)
- `F`: Toggle fullscreen
- `Ctrl+G`: Toggle compact Glance mode
- `Ctrl+,`: Open Preferences

---

## Running Tests

```bash
PYTHONPATH=src:. /usr/bin/python3 -m unittest discover -s tests -v
# or with pytest inside ~/.local/share/tapo-viewer/venv:
~/.local/share/tapo-viewer/venv/bin/pytest
```

---

## Project Status (2026-12-20)

- **Phase 0 (Home-LAN Hardware Verification) — Complete:**
  - **Tapo C210 (HW 1.0, FW 1.5.2):** Direct GStreamer RTSP (`stream2` sub & `stream1` 3MP HD, ~342 ms TTFF, hardware `nvh264dec`), PTZ presets, and physical privacy shutter verified on home LAN.
  - **Tapo C460 KIT (HW 1.0, FW 1.2.2):** On-demand wake (~4.8s cold wake to first frame via ephemeral `go2rtc` v1.11.0 + `nvh264dec`), `subtype=1` verified (confirmed `subtype=0` stalls on FW 1.2.2), clean ~5 ms teardown, `0600` runtime config unlink, and `PR_SET_PDEATHSIG` `SIGKILL` orphan cleanup verified.
- **Phase 1 (Native Fedora GNOME Desktop App v0.1.0) — Complete:**
  - Out-of-Dropbox venv (`~/.local/share/tapo-viewer/venv`), GNOME Keyring (`io.github.onertipaday.TapoViewer.Credential`), `~/.config/tapo-viewer/config.toml`, and GNOME desktop launcher installed and live-tested.
- **Phase 2 (Remote Access Outside Home — Hybrid Home LAN + Tapo Cloud Relay) — Complete:**
  - Added pure-stdlib Tapo Cloud CIPC Relay client + loopback-only MPEG-TS bridge (`127.0.0.1` → GStreamer `tcpclientsrc ! decodebin3`, zero FFmpeg/WebKit bloat, protocol adapted from MIT-licensed `filirnd/topo`), storing cloud session tokens exclusively in GNOME Keyring (with MFA dialog support).
  - Verified live over Tapo Cloud Relay on **both** cameras with zero extra home hardware: **C210** (`VGA` & `HD` via `nvh264dec`, plus remote privacy shutter, PTZ, and presets) and **C460 KIT** (`VGA` via `nvh264dec` & **4K UHD `3840x2160` `HD` via `nvh265dec`** with identical battery-safe countdown & teardown guardrails).
  - Added `Auto` / `Home LAN` / `Cloud Relay` hybrid routing with live Inside/Outside Wi-Fi & `Gio.NetworkMonitor` switching, clickable header transport switcher, `--mode` CLI flag, and Remote Access controls in Preferences.
- **Phase 3 (C460 Hybrid 4K UHD + Real Battery Telemetry & SD-Card Recordings) — Complete:**
  - `C460HybridAdapter`: keeps fast local LAN `go2rtc` (`720p Sub`) at home, automatically wakes deep-sleeping C460 via Tapo Cloud Relay when unreachable on LAN, upgrades to **4K UHD (`3840×2160` H.265 `nvh265dec`)** on demand even while at home, and reads real **battery % & solar charging** strictly during active wakes.
  - Native Libadwaita **SD-Card Recordings Timeline & MP4 Downloader** (`H` shortcut, Focus View button, or camera card button): browse last 14 days of SD recordings on both C210 & C460 (inside or outside home), filter Motion Events, play clips, or save lossless MP4s to `~/Videos/Tapo/`.
  - Full test suite passing (`85/85`).

---

## v2 Roadmap

- **Optional Tailscale VPN subnet router:** Add an always-on home node for private LAN-only remote access independent of Tapo Cloud endpoints.
- **Flatpak packaging:** Explore sandboxed Flatpak distribution matching GNOME portals & Secret portal.
- **Home/Away Auto-Privacy Shutter & Local GPU Smart Alerts:** Optional automatic C210 shutter control on home/away or screen-lock, plus local ONNX person/package alerts on NVIDIA GPU.

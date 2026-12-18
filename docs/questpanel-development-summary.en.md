# QuestPanel Development Summary

> Formal delivery summary document (English version). Chinese version: `questpanel-development-summary.zh.md`.
> This document covers all incremental development from this session, organized by feature module + development process.

---

## 1. Project Overview

**QuestPanel** is a desktop configuration-panel application for **Meta Quest 3** that
communicates with the headset over ADB, wrapping tedious adb commands into graphical
operations. Built on **PySide6** — lightweight, no third-party runtime (PySide6 only).

| Item | Description |
|---|---|
| Runtime | Python 3.14.8 + PySide6 ≥ 6.12.0 |
| Entry point | `questpanel/main.py` |
| Launch | Double-click `启动QuestPanel.bat` one-click launch (recommended) |
| Target device | Meta Quest 3, serial `2G0YC5ZH0105MV` (Android 14 / eureka) |
| Channel | ADB over USB / Wi-Fi ADB |

## 2. Tech Stack & Installation Requirements

### 2.1 Tech Stack

| Tech | Version | Notes |
|---|---|---|
| Language | **Python 3.14.8** | App development language (venv in use) |
| GUI framework | **PySide6 ≥ 6.12.0** | Qt for Python desktop UI; the only dependency |
| Communication | **ADB (Android Debug Bridge)** | Sole channel to the Quest 3 |
| Debug tools | **Android platform-tools** (adb.exe) | Installed via WinGet, auto-detected |
| Build tooling | None | Pure Python scripts, no compile/packaging |

> Note: this project has **no third-party runtime** — the dependency list is just
> `PySide6-Essentials` (see `questpanel/requirements.txt`); everything else is Python stdlib.

### 2.2 Fresh-Machine Install Checklist

When moving to a new computer, install in this order (**all versions required** —
missing one will fail startup):

1. **Python 3.14** (>= 3.14 is fine)
   - Download: https://www.python.org/downloads/
   - During install check **Add python.exe to PATH** (for pip)
2. **Create virtualenv + install deps** (run in project root):
   ```bash
   python -m venv venv
   venv\Scripts\python -m pip install -r questpanel\requirements.txt
   # China mirror:
   venv\Scripts\python -m pip install -r questpanel\requirements.txt --trusted-host mirrors.aliyun.com
   ```
3. **Android platform-tools (adb)** — required for the app to run:
   ```bash
   winget install Google.PlatformTools
   ```
   Or manually download/unzip: https://developer.android.com/tools/releases/platform-tools
   The app auto-detects common paths; prompts to install if not found.
4. **(Optional) Meta Quest Developer Hub / Oculus driver**: may be needed on first USB
   detection of the headset; Windows usually auto-installs drivers.
5. Launch: double-click `启动QuestPanel.bat`

**Version compatibility notes**:
- PySide6 ≥ 6.12 matches Python 3.14 (verified running on this project).
- Prefer a recent adb (≥ 34.x); older versions have worse command compatibility
  with Android 14 (the Quest 3 OS).
- The headset must have **developer mode** enabled (Meta Horizon app → Devices →
  Developer Mode).

## 3. Feature Overview

| Page | Core capabilities |
|---|---|
| **Dashboard** | Device status, hardware overview (model/OS/build/battery/CPU/GPU/resolution), network info (IP/SSID), RAM usage |
| **Apps** | App list (with Chinese usage descriptions), launch/stop/uninstall, filter, version query |
| **Files** | Normal push/pull, **large-file streaming push (live progress + space pre-check)**, **APK install & batch install** |
| **ADB Toolbox** | One-click ops (reboot device/restart SystemUI/restart adb server/clear logcat/reset battery stats etc.), key simulation (HOME/back/power/volume), app cleanup & memory diagnostics, app permission grant/revoke, free command box |
| **System** | WiFi scan/connect, wake/sleep, foreground app diagnosis, etc. |

## 4. Incremental Development This Session

### 4.1 ADB Toolbox (new page)

Added `questpanel/views/adb_tools_view.py` + `questpanel/services/adb_tools_service.py`,
aggregating common adb commands into visual buttons:

- **One-click ops**: reboot device, restart SystemUI, enable/disable wireless ADB, clear
  logcat, reset battery stats
- **Key simulation**: HOME (3), back (4), power (26), volume± (24/25), menu (82)
- **App ops**: memory usage (`dumpsys meminfo`), clear app data, grant/revoke runtime permissions
- **Free command box**: type and run any adb shell command

### 4.2 App Description Dictionary (new)

`questpanel/services/app_descriptions.py` — built-in Chinese usage descriptions for ~25
common apps (Bilibili HD, VRChat, HereSphere, Steam Link, Meta official components, etc.),
resolved in **exact package → prefix rule → generic fallback** order. Descriptions appear
in the app list and filter, so users know "what this app is for".

### 4.3 Dashboard Enhancements

`questpanel/views/dashboard_view.py` expanded the hardware overview card: added resolution,
density, CPU ABI, GPU renderer, Wi-Fi SSID, IP address, RAM usage progress bar.

### 4.4 File Import to Headset + APK Install

`questpanel/views/apps_view.py` file-transfer section refactored into three functional areas:

- **Normal transfer**: pick file/directory → push to headset; pull from headset. Target
  directory is **smart-detected**: `.apk` → `/sdcard/Download/`, others → `/sdcard/Movies/`
  (user can override)
- **Large-file push**: one-click push of 20G-class videos with live progress bar
- **APK install**: single file + directory batch install (`install -r` supports overwrite)

### 4.5 Large-File (Video) Streaming Push — Session Core

For the "push 20G videos" requirement, a three-layer design was made
(see design doc `docs/large-file-push-design.en.md`):

| Layer | File | Responsibility |
|---|---|---|
| Communication | `core/adb_service.py` | Added `push_with_progress`: reads `[xx%]` output of adb push in chunks for live progress; added `on_start` callback for the USB-fast-transfer case (no percentage output) |
| Service | `services/app_service.py` | Added `push_large_file`: **`df` free-space pre-check** (intercept if insufficient), timeout relaxed to 3600s |
| View | `views/apps_view.py` | Progress bar + file-size label + "Start transferring N GB" phase hint |

**Key insight**: USB direct push is extremely fast (measured 1.5GB / 0.85s ≈ 1806 MB/s),
so `[xx%]` progress never gets a chance to output — the bar jumps 0→100. An **`on_start`
transfer-start callback** was therefore added so the UI instantly shows "Start transferring
{filename} ({size})" the moment the task launches, avoiding a "clicked but nothing happens"
gap; Wi-Fi ADB slow transfers still get per-percent updates.

## 5. Architecture & Design Highlights

```
questpanel/
├── main.py                 # Entry
├── core/
│   └── adb_service.py      # ADB layer (command exec/parsing/error mapping/streaming push)
├── services/
│   ├── adb_tools_service.py # ADB toolbox service
│   ├── app_descriptions.py  # App Chinese description dictionary
│   ├── app_service.py       # App & file service
│   ├── device_service.py    # Device info collection
│   └── system_service.py    # System control (WiFi/power/foreground)
└── views/
    ├── main_window.py       # Main window + navigation
    ├── dashboard_view.py    # Dashboard
    ├── apps_view.py         # Apps & files page
    ├── adb_tools_view.py    # ADB toolbox page
    └── system_view.py       # System control page
```

**Core design patterns**:
- **QThreadPool + QRunnable + Signal**: all device ops run in background, never block the UI;
  signals are cross-thread safe
- **`_emit_safe`**: signal emission wrapped in `try/except RuntimeError`, no crash after window close
- **Structured result `AdbResult`**: command, stdout/stderr, return code, duration unified;
  exceptions folded into the result
- **Error mapping**: no device / unauthorized / offline / timeout → clear Chinese error hints

## 6. Verification

| Item | Result |
|---|---|
| Offline smoke (offscreen build of each page) | ✅ Passed |
| Callback chain (on_start → progress → 100) | ✅ Real device, 2MB file, sequence `['start', 100]` |
| Large-file real test (1.5GB) | ✅ Push succeeded, device-side size byte-identical, space pre-check returned 322GB free |
| Space pre-check interception | ✅ Code review + unit test (intercepts only when certainly insufficient; missing read does not false-positive) |
| APK install | ✅ `install -r` compatible with existing apps |
| Permission grant/revoke | ✅ Success path (CAMERA) and failure path (INTERNET normal permission) both verified |

## 7. Known Issues & Notes

- **VR screenshot limitation**: Quest 3 renders in-VR via a dedicated composer, so
  `screencap` produces a 0-byte file — a platform limitation, not an app defect.
- **Third-party app "虚拟阁" (com.pipi.pipi520x)**: ships with boot auto-start +
  AccessibilityService + input method, repeatedly grabbing foreground. This is app behavior;
  a description reminder was added in-app, no forced handling (user deferred).
- **USB fast-transfer progress**: on USB the bar shows two nodes "start → done", which is
  expected; per-percent updates only on slow Wi-Fi ADB. Prefer USB for 20G-class pushes.
- **adb path**: auto-detected (winget install path preferred); if missing, a prompt to
  install platform-tools is shown.

## 8. Usage

1. Double-click `启动QuestPanel.bat` in the project root (install dependencies first on first
   run — see prompt inside the script).
2. Connect Quest 3 via USB, enable **developer mode** on the headset, allow the USB-debugging
   popup.
3. Wait for the dashboard to show device ready, then operate on any page.
4. Large-file push: Files page → 「📦 推大文件(视频)」→ pick file → watch the progress bar.

---

*Document generated: 2026-11-26. Read together with the Chinese version
`questpanel-development-summary.zh.md`.*

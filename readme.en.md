# QuestPanel

[English](readme.en.md) · [中文](readme.zh.md)

QuestPanel is a Windows desktop utility for Meta Quest 3. Connect over USB or wireless ADB to check headset status, install APKs, transfer files and adjust rendering settings. The Chinese-language interface uses Python and PySide6.

![Dashboard with no headset connected](docs/images/dashboard.png)

## 1. Features

| Page | What you can do |
| --- | --- |
| Dashboard | Inspect battery, temperature, memory, storage and network status. Open separate windows for devices by serial number |
| Mirroring and capture | Preview a frame every 1, 2 or 5 seconds, crop either half and save a PNG. Launch scrcpy in a separate window |
| Apps and files | Drop APKs for batch installation after confirmation, export a filtered app list and open download, screenshot and video folders |
| Rendering | Save named presets, import and export JSON, verify writes and restore the last snapshot for the same headset during the current session |
| Performance | Chart two minutes of CPU and GPU usage and export up to 1,800 recent samples |
| Network, logs and system tools | Diagnose connections, filter logs, check foreground apps and manage startup behavior |
| Media library | Search local videos, use Windows thumbnails, match subtitle files, resume transfers and share selected files over a private LAN |
| Diagnostics and history | Compare anonymized snapshots, inspect storage categories and RSS rankings, and request system settings when the headset menu is unavailable |
| Task center | Track installation, backup and transfer jobs. Media transfers support pause, cancellation and retry |
| Settings | Reorder shortcuts, select a theme, switch navigation to English and check a public GitHub repository for releases |

![Performance panel before sampling](docs/images/performance.png)

## 2. Run from source

Install 64-bit Python 3.13 and [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools) on Windows. Add the directory containing adb.exe to PATH. The repository excludes virtual environments and third-party binaries. Run these commands in PowerShell from the project root.

```powershell
py -3.13 -m venv venv
.\venv\Scripts\python.exe -m pip install -r questpanel\requirements.txt
.\启动QuestPanel.bat
```

Enable developer mode on the headset, connect a USB data cable and accept the USB debugging prompt inside the headset. Run `adb devices -l` and look for the `device` state. If it shows `unauthorized`, wake the headset and check for the prompt.

For high-resolution mirroring, install [scrcpy](https://github.com/Genymobile/scrcpy/releases) separately and select scrcpy.exe under 投屏与采集. The built-in preview has no audio and stops when you leave the page.

## 3. Reliability and limitations

- The dashboard batches device queries. Performance sampling pauses when hidden. Permissions can limit available metrics. Temperature warnings are estimates.
- Failed transfers do not report completion. Renaming stops on a name conflict. A failed startup restriction does not automatically disable the entire app.
- Rendering snapshots live in memory. Export JSON to keep settings across sessions. Install APKs only from trusted sources.
- In some VR Home environments, the menu may become inaccessible and prevent switching back to passthrough. A fix has yet to be verified.

## 4. Verification

```powershell
.\启动QuestPanel.bat --self-check
.\venv\Scripts\python.exe -B -m unittest discover -s tests
```

All 36 offline tests passed across monitoring, transfers, app management, rendering presets and UI behavior. All 13 pages opened and switched successfully in offscreen checks. Permissions and firmware differences still require verification on the target headset.

USB checks on one Quest 3 running Android 14 confirmed device detection, hardware snapshots, app listing, CPU/GPU sampling and two consecutive 4128 × 2208 preview frames. Preview and performance sampling stopped on leaving each page. The test did not install apps, change settings or reboot the headset.

## 5. Desktop 3.1

- Keep the complete local `dist/QuestPanel` directory together and launch `QuestPanel.exe`. The local build includes Python, Qt, ADB and scrcpy 5.1. These binaries are excluded from Git. The portable build script expects local runtime and dependency directories. Run `./scripts/verify.ps1 -Portable` in PowerShell to check both builds.
- For wireless ADB, use a trusted LAN. Pairing and connection ports can differ. Automatic reconnection is opt-in. The built-in preview retries while the headset sleeps. For high resolution, use the separate scrcpy window. To crop one eye, get a preview first.
- Drag in one APK or a ZIP with one APK and standard main/patch OBB files. Cancellation takes effect between device commands. If an OBB fails, the APK or temporary files may remain. Backups include APK splits and optionally readable shared data. Restore of private app data is not supported.
- Media sharing is disabled by default. Anyone with the temporary HTTP link can read the selected files until you stop sharing or close the app. Changing pages does not stop sharing. HTTP is unencrypted. Resumable uploads verify SHA-256 before completion.
- History stays in `runtime/monitor.sqlite3`. Under Diagnostics, run a scan before and after an issue and compare the last two records. Opening Settings does not prove passthrough is working. Application preset associations need confirmation and affect the whole device. Restore the snapshot manually before closing.
- USB checks on a sleeping Quest 3 verified automatic preview retries, six CPU clock readings, GPU clock, seven storage categories and process RSS. Battery power was unavailable. Installer writes, Wi-Fi pairing, HD capture and restoration after waking still need hardware validation.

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

All 22 offline tests passed across monitoring, transfers, app management, rendering presets and UI behavior. All nine pages opened and switched successfully in offscreen checks. Permissions and firmware differences still require verification on the target headset.

USB checks on one Quest 3 running Android 14 confirmed device detection, hardware snapshots, app listing, CPU/GPU sampling and two consecutive 4128 × 2208 preview frames. Preview and performance sampling stopped on leaving each page. The test did not install apps, change settings or reboot the headset.

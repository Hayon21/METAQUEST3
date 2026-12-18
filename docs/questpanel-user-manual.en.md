# QuestPanel User Manual

> End-user operations manual (English version). Chinese version: `questpanel-user-manual.zh.md`.
> Covers: launch, per-page usage, on-device file management, and a versioned **Fix Log**.

---

## 1. Getting Started

### 1.1 Launching the App

1. Place the project folder on your machine (install dependencies first — see below).
2. **Double-click `启动QuestPanel.bat`** in the project root to launch.
   - The script auto-checks venv and dependencies, prompting to install if missing.
   - Before launching it checks headset connectivity and shows troubleshooting hints if none is found.
3. Wait for the window to appear; the Dashboard reads device info automatically.

### 1.2 Installing Dependencies (new machine)

On a fresh machine, complete in order:

```bash
python -m venv venv
venv\Scripts\python -m pip install -r questpanel\requirements.txt
winget install Google.PlatformTools
```

- Requires **Python 3.14+**, **PySide6 ≥ 6.12**, **Android platform-tools (adb)**.
- The headset must have **developer mode** enabled (Meta Horizon app → Devices → Developer Mode).
- Full install checklist: chapter 2 of `docs/questpanel-development-summary.en.md`.

### 1.3 Connecting the Headset

1. Connect Quest 3 to the PC over USB.
2. Put on the headset and tap **Allow** in the "Allow USB debugging" dialog (otherwise the panel
   shows "unauthorized").
3. When the device status shows "connected / device", you're ready.

> For slow transfers prefer Wi-Fi ADB: ADB Toolbox page → enable wireless ADB and connect as prompted.

---

## 2. Page Overview

| Page | What you can do |
|---|---|
| **Dashboard** | Device status, battery, CPU/GPU, resolution, IP, Wi-Fi SSID, RAM usage |
| **Apps** | App list (with Chinese usage notes), launch/stop/uninstall, filter by name, version lookup |
| **Files** | **Device-directory browsing + push/pull any file**, on-device right-click operations, APK install |
| **ADB Toolbox** | Reboot device/SystemUI, clear logcat, key simulation, app cleanup, permission grant/revoke, free command box |
| **System** | WiFi scan/connect, wake/sleep, foreground app diagnosis |

---

## 3. File Management (Focus Area)

The right side of the Files page is the transfer area, built around a **device-directory browser**.

### 3.1 Push to the Headset

1. In "Local file / directory path", **pick a file** or **pick a directory**.
2. In the **device directory list**, click into any folder — **the folder you are currently in is
   the push target**.
3. Click **Push to headset**.
   - After pushing video/image/audio files, the app automatically triggers a **media scan**, so the
     file manager/player **sees them immediately** — no manual refresh or restart needed.
   - Push APKs to the device, then install them with the "📦 Install APK" button below.
4. Watch the progress bar: large files show live percentage and transfer rate; over USB it is so
   fast it jumps "start → done".

> **Small vs large files**: the app no longer separates "normal push / large-file push" — every
> transfer uses streaming push with progress bar and free-space pre-check (intercepts and warns
> when space is insufficient).

### 3.2 Pull from the Headset

1. Enter the device folder containing the target file.
2. Click **Pull from headset** — the file is saved on the PC (in the launch directory).

### 3.3 On-Device Right-Click Operations

In the device directory list, **select one or more files/folders** then **right-click**:

| Operation | Notes |
|---|---|
| **✏️ Rename** (single selection only) | A dialog shows the original name with an **empty input field** for the full new name. Renames the original file exactly as typed — **no copy, no suffix modification, no backup**. Supports Chinese/English/special characters. |
| **📋 Copy** | Single: defaults to `original_name_copy`, editable target path; Multi: type a target directory, each is copied into it. |
| **📦 Move** | Single: defaults to the same directory (editable); Multi: type a target directory. |
| **🗑 Delete** | Confirmation dialog ("this cannot be undone"), supports multi-select. |

- Rename example: file `S Model 138.mp4`, type `my_favorite.mp4` → it becomes `my_favorite.mp4`
  (extension kept because you typed it).
- Names containing spaces, brackets, or Chinese characters are handled safely — no garbling or
  truncation.

### 3.4 APK Install

- **📦 Install APK**: pick a single APK and install (supports overwrite install).
- **📦 Batch install directory**: pick a folder; installs every `*.apk` inside, reporting results
  one by one.

---

## 4. FAQ

| Symptom | Cause & fix |
|---|---|
| Startup says no device found | Check USB connection, whether you allowed "USB debugging", and whether developer mode is on |
| Panel shows "unauthorized" | Put the headset back on and tap **Allow** in the dialog; re-plug USB if needed |
| File not found on device after push | **Fixed**: media files auto-trigger a media scan (visible immediately in gallery/player), and after a push the official file manager's list cache is refreshed (visible on reopening — see Fix Log #9). If still missing, confirm you pushed to the right folder (e.g. video → Movies/Download). |
| Progress bar stuck at 0% | **Fixed**: no longer depends on adb's percentage output; a background thread polls device-side written bytes to estimate progress (see Fix Log #1). |
| Garbled Chinese file names | **Fixed**: push always specifies the full remote file name, avoiding adb's auto-derived basename truncating Chinese on Windows (see Fix Log #2). |

---

## 5. Fix Log

> Maintained per version; each entry records a user-reported issue fixed in that release. Format
> `version-index`.

### v2.1 — Large-file push progress stuck at 0% (Fix #1)

- **Symptom**: the progress bar stayed at 0% until the transfer finished, then jumped to 100%.
- **Root cause**: `adb push` only emits `[xx%]` progress when stdout is a **terminal (TTY)**. The
  app captures stdout through a pipe, so adb never prints percentages — progress had no source.
- **Fix**: `push_with_progress` in `core/adb_service.py` gained a **background polling thread**
  that every 0.5s queries device-side written bytes via `adb shell stat -c %s <remote>` and reports
  estimated percent (`written/total`); on completion the real rate (MB/s) is shown under the bar.
- **Result**: real progress on both USB and Wi-Fi; slow links tick percentage by percentage.

### v2.2 — Garbled Chinese/special-char file names (Fix #2)

- **Symptom**: pushing `测试文件.mp4` to the device produced `测试` (extension and tail lost).
- **Root cause**: on Windows, `adb push local dir/` (letting adb derive the remote basename)
  corrupts Chinese file names.
- **Fix**: `push_any_file` in `services/app_service.py` always **specifies the full remote path**
  `<target dir>/<original name>` instead of relying on adb's auto-naming; names with spaces,
  brackets, or Chinese are shell single-quote-escaped and land byte-identical.
- **Result**: Chinese/English/special-char names are pushed verbatim; on-device name matches local.

### v2.3 — File not visible in device file manager/player after push (Fix #3)

- **Symptom**: the file clearly pushed (visible via `ls`, correct size), but not listed in Quest's
  file manager/player.
- **Root cause**: Quest's gallery/player reads the **Android MediaStore database**; new files are
  not auto-indexed and the system must be told to scan.
- **Fix**: after pushing media extensions (mp4/mkv/avi/webm/mov/3gp/jpg/png/gif/bmp/webp/mp3/wav/
  flac/ogg/m4a), `push_any_file` auto-calls `scan_media_file()`, sending the
  `MEDIA_SCANNER_SCAN_FILE` broadcast (`file://` with URL-encoded Chinese path) to rescan.
- **Result**: after pushing video/image/audio, the file manager and player **show the file
  immediately**, no refresh or restart needed.

### v2.4 — Removed "Push large file (video)" button; device-directory browsing for any file (Fix #4)

- **Symptom**: the "📦 Push large file (video)" button was single-purpose (video only, fixed
  target) and duplicated normal push.
- **Change**: deleted that button and the fixed target input; the transfer area became a
  **device-directory browser**:
  - Lists any folder under `/storage/emulated/0` (shown as `/sdcard`), click to enter.
  - **The current folder is the push target** — enter any directory and push any file.
  - Entries parsed with `ls -p`, folders vs files distinguished, folders first, plus an
    "⬆ Up" button.
  - The `/sdcard` symlink is normalized to the real path `/storage/emulated/0` to avoid
    non-clickable entries.

### v2.5 — On-device right-click ops: delete/copy/move (Fix #5)

- **Added**: the device directory list supports **multi-select** + right-click menu with
  "📋 Copy", "📦 Move", "🗑 Delete".
- Delete has a confirmation dialog; copy/move support single (default `original_name_copy` / same
  dir) and multi (type a target directory).
- On-device commands (`cp -r` / `mv` / `rm -rf`) are shell single-quote-escaped for spaces,
  brackets, and Chinese; the current directory refreshes after each op.

### v2.6 — Right-click rename: Chinese/English/special chars, true "rename in place" (Fix #6)

- **Symptom** (user correction): the early rename dialog pre-filled the old name, so it was
  unclear whether this was "rename or copy", and users worried about suffix changes/backups.
- **Change**:
  - Right-click on a single item shows "✏️ Rename"; the dialog opens with an **empty input**,
    showing the original name and a hint "type the full name including .mp4 to keep the suffix".
  - Service `rename_remote` implements it as `adb shell mv <original> <same dir>/<new name>` —
    **renames the original file itself**, not a copy; **does not change the suffix** (uses exactly
    what you type); **creates no backup**.
  - The new name supports Chinese/English/special characters (shell-escaped); empty names or names
    containing slashes are rejected with a hint.

### v2.7 — One-click launcher + pre-launch device check (Fix #7)

- **Added**: root-level `启动QuestPanel.bat` with `chcp 65001` for Chinese output; auto-detects
  venv and dependencies; new `questpanel/check_device.py` checks headset connectivity before
  launch and prints troubleshooting hints; the window stays open on errors so you can read the
  message.
- Note: the script must keep **CRLF line endings** (required by the Windows command processor);
  editing it to LF breaks multi-line block parsing.

### v2.8 — Unified push: any file/dir + space pre-check + live progress (Fix #8)

- **Merged**: the old "normal push" and "large-file push" paths became one `push_any_file`; files
  of any size use streaming `push_with_progress` (small files finish instantly, large files show
  live progress).
- Before file push, `df` checks free device space — **intercepts and warns when insufficient**
  (never false-blocks when free space can't be read).
- Directories are recursively pushed to `target dir/dir name/`.

### v2.9 — Official file manager list doesn't refresh after push (Fix #9)

- **Symptom**: pushed an mp4 to `Movies`; the file is really on the device (`ls` shows it, and
  MediaStore has indexed it — hence the file manager header showing "1 file"), but **the official
  file manager's folder list doesn't show it once opened**; it only appears after reopening /
  re-entering the folder.
- **Root cause**: Quest's **official file manager**
  (`com.oculus.systemutilities`'s FileManagerActivity, process `:file_manager`) snapshots its
  folder list when it opens; newly pushed files do not appear in an **already-open** list. The
  MediaStore scan broadcast only affects gallery/player, not the file manager's directory snapshot.
- **Important**: there are **two same-named "Files" UIs** on the device —
  - **Official**: `com.oculus.systemutilities/.FileManagerActivity` (the "Files" tab in the Quest
    home UI, what the user actually uses);
  - **Hidden**: `com.android.documentsui` (Android-native DocumentsUI, a different set with a
    completely different layout).
  - Both are named "Files" but look different — **refresh the official one**, not DocumentsUI,
    or you'll disturb the window the user is looking at.
- **Fix**: `push_any_file` in `services/app_service.py` (both file and directory branches) calls
  `refresh_file_manager()` on success: `am force-stop com.oculus.systemutilities`, forcing the
  official file manager process to rebuild and re-enumerate the directory. Verified this process
  can be force-stopped and does not auto-restart (unlike the persistent `com.oculus.externalstorage`).
- **Result**: after a push, the next time the official file manager is opened the new file is
  visible immediately — no manual refresh or re-entry needed.

---

## 6. Verification (regression for the fix log)

| Fix | Verification | Result |
|---|---|---|
| #1 progress polling | Real device, 200MB file, observed progress events | ✅ Progress incremented to 100, rate correct |
| #2 Chinese names | Real device, push `测试文件.mp4`, compare `ls` on device | ✅ Name identical to local, no truncation |
| #3 media scan | After push, query MediaStore via `content query` | ✅ File indexed |
| #5/#6 right-click ops | Real device, delete/copy/move/rename on names with spaces/Chinese | ✅ All succeeded, dir auto-refreshed |
| #7 launcher | Cold start via double-click BAT on a fresh dependency install | ✅ Main window loads normally |
| #9 file-manager refresh | After push, verify `com.oculus.systemutilities` is force-stopped; visible on reopen | ✅ Push ok, process refreshed/stopped, file lands correctly |

---

*Document version: v2.9 · Generated: 2026-11-26. Kept in sync with the Chinese version
`questpanel-user-manual.zh.md`.*

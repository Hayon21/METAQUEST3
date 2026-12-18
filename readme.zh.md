# QuestPanel

[English](readme.en.md) · [中文](readme.zh.md)

QuestPanel 是一款面向 Meta Quest 3 的 Windows 桌面管理工具。通过 USB 或无线 ADB 连接头显，可以查看设备状态、安装 APK、传输文件和调整画质。界面使用中文，基于 Python 和 PySide6 构建。

![未连接头显时的仪表盘](docs/images/dashboard.png)

## 1. 功能

| 页面 | 可以做什么 |
| --- | --- |
| 设备仪表盘 | 查看电量、温度、内存、存储和网络状态。多台设备可按序列号分别打开窗口 |
| 投屏与采集 | 每隔 1、2 或 5 秒预览画面，裁切左右半屏并保存 PNG。可启动独立的 scrcpy 投屏窗口 |
| 应用与文件 | 拖放 APK，确认后批量安装，按筛选结果导出应用列表，快速访问下载、截图和录像目录 |
| 显示与渲染 | 保存命名预设、导入导出 JSON、回读验证写入结果。在同一运行会话内恢复该设备最近一次修改前的快照 |
| 性能与功耗 | 绘制近两分钟 CPU 和 GPU 曲线，可导出最近 1,800 条采样记录 |
| 网络、日志与系统工具 | 诊断连接、筛选日志、检查前台应用和管理自启 |

![性能面板的空状态](docs/images/performance.png)

## 2. 从源码启动

在 Windows 上安装 64 位 Python 3.13 和 [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools)，把 adb.exe 所在目录加入 PATH。仓库不包含虚拟环境和第三方二进制文件。在项目根目录运行 PowerShell 命令。

```powershell
py -3.13 -m venv venv
.\venv\Scripts\python.exe -m pip install -r questpanel\requirements.txt
.\启动QuestPanel.bat
```

头显开启开发者模式后，用数据线连接电脑，戴上头显允许 USB 调试。运行 `adb devices -l`，状态为 `device` 时即可使用。若显示 `unauthorized`，请唤醒头显检查授权弹窗。

高清投屏可另行安装 [scrcpy](https://github.com/Genymobile/scrcpy/releases)，然后在「投屏与采集」选择 scrcpy.exe。内置预览无音频，离开页面时停止。

## 3. 可靠性与限制

- 仪表盘批量读取设备数据，性能页隐藏后暂停采样。权限不足时部分读数不可用。温度预警仅供参考。
- 传输失败不会上报完成，重命名遇到同名文件时停止。禁止自启失败时不会自动禁用整个应用。
- 画质快照仅保存在内存中。需要长期保留的参数请导出 JSON。只安装可信来源的 APK。
- 已知问题包括部分系统 VR Home 场景下菜单无法打开、无法切回透视。目前没有经过验证的修复方法。

## 4. 验证

```powershell
.\启动QuestPanel.bat --self-check
.\venv\Scripts\python.exe -B -m unittest discover -s tests
```

本次离线验证通过 22 项测试，覆盖监控、文件传输、应用管理、画质预设和界面行为。九个页面已通过离屏启动与切换检查。设备权限和固件差异仍需在目标头显上验证。

已在一台 Quest 3（Android 14）上通过 USB 验证设备识别、硬件快照、应用列表、CPU/GPU 采样与连续两帧 4128 × 2208 预览。离开页面后预览与性能采样均停止。未在该设备上执行安装、改写参数或重启。

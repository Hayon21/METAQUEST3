# QuestPanel 开发总结

> 面向交付的正式总结文档（中文版）。英文版见 `questpanel-development-summary.en.md`。
> 本文件按功能模块 + 开发过程两个维度梳理，覆盖本次会话的全部增量开发。

---

## 1. 项目概览

**QuestPanel** 是一款面向 **Meta Quest 3** 的可视化配置面板桌面应用，通过 ADB 协议
与头显通信，把繁琐的 adb 命令封装成图形化操作。基于 **PySide6** 构建，轻量、免第三方
运行时（仅依赖 PySide6）。

| 项目 | 说明 |
|---|---|
| 运行环境 | Python 3.14.8 + PySide6 ≥ 6.12.0 |
| 入口 | `questpanel/main.py` |
| 启动方式 | 双击 `启动QuestPanel.bat` 一键启动（推荐） |
| 目标设备 | Meta Quest 3，序列号 `2G0YC5ZH0105MV`（Android 14 / eureka） |
| 通信通道 | ADB over USB / Wi-Fi ADB |

## 2. 技术栈与安装要求

### 2.1 技术栈

| 技术 | 版本 | 说明 |
|---|---|---|
| 语言 | **Python 3.14.8** | 应用开发语言（当前 venv 所用版本） |
| GUI 框架 | **PySide6 ≥ 6.12.0** | Qt for Python，桌面界面；依赖仅此一项 |
| 通信协议 | **ADB (Android Debug Bridge)** | 与 Quest 3 通信的唯一通道 |
| 调试通道 | **Android platform-tools**（含 adb.exe） | 通过 WinGet 安装，自动探测路径 |
| 构建工具 | 无 | 纯 Python 脚本，无编译/打包步骤 |

> 注意：本项目**无第三方运行时**——依赖清单只有 `PySide6-Essentials` 一项
> （见 `questpanel/requirements.txt`），其余均为 Python 标准库。

### 2.2 新电脑环境安装清单

换到新电脑后，按以下顺序安装（**必须版本齐全，缺失会导致启动失败**）：

1. **Python 3.14**（>= 3.14 即可）
   - 官网下载：https://www.python.org/downloads/
   - 安装时勾选 **Add python.exe to PATH**（便于 pip 使用）
2. **创建虚拟环境 + 安装依赖**（项目根目录执行）：
   ```bash
   python -m venv venv
   venv\Scripts\python -m pip install -r questpanel\requirements.txt
   # 国内镜像加速：
   venv\Scripts\python -m pip install -r questpanel\requirements.txt --trusted-host mirrors.aliyun.com
   ```
3. **Android platform-tools（adb）** —— 应用运行必需：
   ```bash
   winget install Google.PlatformTools
   ```
   或手动下载解压：https://developer.android.com/tools/releases/platform-tools
   应用会自动探测常见安装路径；找不到时提示安装。
4. **（可选）Meta Quest Developer Hub / Oculus 驱动**：首次 USB 识别头显可能需要，
   Windows 通常会自动装驱动。
5. 启动：双击 `启动QuestPanel.bat`

**版本兼容性说明**：
- PySide6 ≥ 6.12 与 Python 3.14 匹配（本项目已验证运行正常）。
- adb 版本建议较新（≥ 34.x），旧版对 Android 14（Quest 3 系统）命令兼容性较差。
- 头显侧需开启**开发者模式**（Meta Horizon 应用 → 设备 → 开发者模式）。

## 4. 功能总览

| 页面 | 核心能力 |
|---|---|
| **仪表盘** | 设备状态、硬件概况（型号/系统/构建号/电量/CPU/GPU/分辨率）、网络信息（IP/SSID）、运行内存使用率 |
| **应用管理** | 应用列表（含中文用途描述）、启动/停止/卸载、筛选、版本查询 |
| **文件管理** | 普通推送/拉取、**大文件流式推送（实时进度 + 空间预检）**、**APK 安装与批量安装** |
| **ADB 工具箱** | 一键操作（重启设备/重启SystemUI/重启adb服务/清logcat/重置电池统计等）、按键模拟（HOME/返回/电源/音量）、应用清理与内存诊断、应用权限授予/撤销、自由命令框 |
| **系统控制** | WiFi 扫描/连接、唤醒/休眠、前台应用诊断等 |

## 5. 本次会话增量开发

### 5.1 ADB 工具箱（新增页面）

新增 `questpanel/views/adb_tools_view.py` + `questpanel/services/adb_tools_service.py`，
聚合常见 adb 命令为可视化按钮：

- **一键操作**：重启设备、重启 SystemUI、开启/关闭无线 ADB、清空 logcat、重置电池统计
- **按键模拟**：HOME（3）、返回（4）、电源（26）、音量±（24/25）、菜单（82）
- **应用操作**：查内存占用（`dumpsys meminfo`）、清理应用数据、授权/撤销运行时权限
- **自由命令框**：直接输入任意 adb shell 命令执行

### 5.2 应用描述字典（新增）

`questpanel/services/app_descriptions.py` —— 内置约 25 个常见应用的中文用途描述
（哔哩哔哩 HD、VRChat、HereSphere、Steam Link、Meta 官方组件等），按
**精确包名 → 前缀规则 → 通用兜底** 三级匹配。应用列表和筛选都显示描述，让用户
知道"这个应用是干什么的"。

### 5.3 仪表盘增强

`questpanel/views/dashboard_view.py` 扩充硬件概况卡片：新增分辨率、密度、CPU 架构、
GPU 渲染器、Wi-Fi SSID、IP 地址、运行内存使用率进度条。

### 5.4 文件导入头显 + APK 安装

`questpanel/views/apps_view.py` 文件传输区重构为三大功能区：

- **普通传输**：选文件/目录 → 推送到头显；从头显拉取。目标目录**智能判定**：
  `.apk` 自动落到 `/sdcard/Download/`，其他文件落到 `/sdcard/Movies/`（用户可改）
- **大文件推送**：一键推 20G 级视频，带实时进度条
- **APK 安装**：单文件安装 + 目录批量安装（`install -r` 支持覆盖）

### 5.5 大文件（视频）流式推送 —— 本次核心

针对"推送 20G 视频"需求做了三层设计（见设计文档 `docs/large-file-push-design.zh.md`）：

| 层次 | 文件 | 职责 |
|---|---|---|
| 通信层 | `core/adb_service.py` | 新增 `push_with_progress`：按块读取 adb push 的 `[xx%]` 输出实时回调进度；新增 `on_start` 回调应对 USB 快传无百分比的情况 |
| 服务层 | `services/app_service.py` | 新增 `push_large_file`：推送前 **`df` 预检剩余空间**（不足则拦截），超时放宽到 3600s |
| 视图层 | `views/apps_view.py` | 进度条 + 文件大小标签 + "开始传输 N GB"阶段提示 |

**关键洞察**：USB 直连推送极快（实测 1.5GB / 0.85s ≈ 1806 MB/s），`[xx%]` 进度根本
来不及输出，进度条会从 0 直接跳到 100。为此加了 **`on_start` 传输开始回调**，使 UI
在任务启动瞬间就显示"开始传输 {文件名}（{大小}）"，避免"点了没反应"的空白期；
Wi-Fi ADB 慢传时才有逐百分比走动。

## 6. 架构与设计要点

```
questpanel/
├── main.py                 # 入口
├── core/
│   └── adb_service.py      # ADB 通信层（命令执行/解析/异常映射/进度流式推送）
├── services/
│   ├── adb_tools_service.py # ADB 工具箱服务
│   ├── app_descriptions.py  # 应用中文描述字典
│   ├── app_service.py       # 应用与文件服务
│   ├── device_service.py    # 设备信息采集
│   └── system_service.py    # 系统控制（WiFi/电源/前台）
└── views/
    ├── main_window.py       # 主窗口 + 导航
    ├── dashboard_view.py    # 仪表盘
    ├── apps_view.py         # 应用与文件页
    ├── adb_tools_view.py    # ADB 工具箱页
    └── system_view.py       # 系统控制页
```

**核心设计模式**：
- **QThreadPool + QRunnable + Signal**：所有设备操作后台执行，不阻塞 UI；信号跨线程安全
- **`_emit_safe`**：信号发射包 `try/except RuntimeError`，窗口关闭后不崩溃
- **结构化结果 `AdbResult`**：命令、stdout/stderr、返回码、耗时统一封装，异常折叠进结果
- **异常映射**：无设备/未授权/离线/超时 → 明确的中文错误提示

## 7. 验证情况

| 项目 | 结果 |
|---|---|
| 离线冒烟（offscreen 构建各页面） | ✅ 通过 |
| 回调链路（on_start → 进度 → 100） | ✅ 真机 2MB 文件验证，序列 `['start', 100]` |
| 大文件真机实测（1.5GB） | ✅ 推送成功、设备端大小逐字节一致、空间预检返回 322GB 剩余 |
| 空间预检拦截逻辑 | ✅ 代码审查 + 单测确认（剩余不足才拦截，读不到不误伤） |
| APK 安装 | ✅ `install -r` 兼容已装应用 |
| 权限授予/撤销 | ✅ 成功路径（CAMERA）与失败路径（INTERNET 普通权限）均验证 |

## 8. 已知问题与说明

- **VR 模式截图限制**：Quest 3 在 VR 内渲染走专用合成器，`screencap` 产生 0 字节文件，
  这是平台限制，非应用缺陷。
- **第三方应用"虚拟阁"（com.pipi.pipi520x）**：自带开机自启 + 无障碍服务 + 输入法，
  会反复抢占前台，属应用自身行为，应用内已加描述提醒，未做强制处理（用户暂缓）。
- **USB 快传进度**：进度条在 USB 下表现为"开始传输 → 立即完成"两个节点，属预期；
  慢速 Wi-Fi ADB 下才有逐百分比。推送 20G 级文件建议优先 USB。
- **adb 路径**：自动探测（winget 安装路径优先），找不到会提示安装 platform-tools。

## 9. 使用说明

1. 双击根目录 `启动QuestPanel.bat`（首次需先安装依赖，见脚本内提示）。
2. USB 连接 Quest 3，头显开启**开发者模式**，允许 USB 调试弹窗。
3. 等待仪表盘显示设备就绪，即可在任意页面操作。
4. 推送大文件：文件管理页 → 「📦 推大文件(视频)」→ 选文件 → 观察进度条。

---

*文档生成时间：2026-11-26。配合英文版 `questpanel-development-summary.en.md` 阅读。*

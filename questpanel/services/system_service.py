"""系统状态与救援服务层 —— 封装 Quest 系统级的诊断与操作能力。

本服务来自一次真实排障沉淀：头显被第三方应用（开机自启）抢占前台、
"虚拟阁"退不出、网络连不上外网等问题的全部排查手段：
- 前台 Activity 诊断（谁在栈顶，找到"卡住"的元凶）
- 强制停止 + 禁用开机自启（解除第三方应用对前台的霸占）
- 屏幕唤醒 / 保持常亮（解决休眠假死、画面冻结）
- WiFi 扫描与手动连接（解决 UU 热点无外网、切换正常路由器）
- 控制器/输入设备检测（判断"能看不能操作"是否缺输入设备）
- 截屏拉取到本地（可视化确认当前画面）

核心思路：通过 dumpsys / cmd wifi / am 等系统命令，把"看不到、点不了"
的困惑转化为可读的状态与一键修复。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from core.adb_service import AdbError, AdbService
from services.app_descriptions import describe_app


# ---------------------------------------------------------------- 数据模型

@dataclass
class WifiScanEntry:
    """一个扫描到的 WiFi 网络。"""

    ssid: str = ""
    bssid: str = ""
    frequency_mhz: int = 0       # 频段 2427/5200 等
    rssi: int = 0                # 信号强度 dBm（越接近 0 越强）
    security: str = ""           # WPA2 / WPA / 开放
    is_current: bool = False     # 是否当前连接

    @property
    def band(self) -> str:
        """频段名：2.4GHz / 5GHz / 6GHz。"""
        if self.frequency_mhz >= 6000:
            return "6GHz"
        if self.frequency_mhz >= 5160:
            return "5GHz"
        if self.frequency_mhz >= 2400:
            return "2.4GHz"
        return "未知"

    @property
    def signal_str(self) -> str:
        if self.rssi == 0:
            return "未知"
        if self.rssi >= -55:
            return f"{self.rssi} dBm (强)"
        if self.rssi >= -70:
            return f"{self.rssi} dBm (中)"
        return f"{self.rssi} dBm (弱)"


@dataclass
class PowerState:
    """屏幕电源状态。"""

    wakefulness: str = "未知"    # Awake / Asleep / Dreaming
    proximity_positive: bool = False  # 佩戴检测（Quest 无物理接近传感器，参考）
    stay_on: bool = False        # 是否保持常亮
    screen_timeout_ms: int = 0

    @property
    def is_asleep(self) -> bool:
        return self.wakefulness.lower() == "asleep"


@dataclass
class ForegroundInfo:
    """当前前台 Activity 诊断。"""

    resumed_activities: List[str] = field(default_factory=list)  # 栈顶活动，从顶到底
    focused_window: str = ""      # mCurrentFocus 窗口
    focused_app: str = ""         # mFocusedApp Activity
    visible_windows: List[str] = field(default_factory=list)     # 可见窗口包名列表

    @property
    def top_resumed(self) -> str:
        """最顶部的 Resumed Activity（常是"卡住前台的元凶"）。"""
        return self.resumed_activities[0] if self.resumed_activities else "（无）"


@dataclass
class ControllerInfo:
    """控制器 / 输入设备状态。"""

    controllers: int = 0         # VR 外设数量（Touch 控制器）
    bonded_devices: List[str] = field(default_factory=list)  # 蓝牙配对设备
    has_input_device: bool = False  # 是否有任何输入设备
    hand_tracking_hint: str = ""  # 手部追踪提示


@dataclass
class ForegroundAppDetail:
    """前台应用的详情：包名 + 是否开机自启。"""

    package: str = ""
    activity: str = ""
    boot_auto_start: bool = False   # 是否有 BOOT_AUTO_START 启动方式
    boot_receiver: Optional[str] = None  # 开机广播接收器组件名（可禁用）

    @property
    def display_name(self) -> str:
        return self.package or "（未知）"


@dataclass
class BootReceiverInfo:
    """一个应用的开机自启接收器组件。"""

    component: str        # 完整组件名 pkg/.receiver.BootReceiver
    enabled: bool = True  # 是否处于启用状态（默认启用）

    @property
    def short_name(self) -> str:
        """去掉包名前缀后的组件短名，如 .receiver.BootReceiver。"""
        pkg = self.component.split("/", 1)[0]
        comp = self.component.split("/", 1)[1] if "/" in self.component else ""
        if comp.startswith(pkg):
            return comp[len(pkg):]
        return comp


@dataclass
class BootAutoStartInfo:
    """一个应用的开机自启信息（用于诊断面板）。"""

    package: str = ""
    receivers: List[BootReceiverInfo] = field(default_factory=list)
    is_meta_system: bool = False   # 是否 Meta 系统组件（仅诊断，不提供禁用）
    description: str = ""          # 中文用途描述

    @property
    def has_boot_start(self) -> bool:
        return bool(self.receivers)


# ---------------------------------------------------------------- 服务主体

class SystemService:
    """系统级诊断与救援操作。"""

    def __init__(self, adb: AdbService):
        self.adb = adb

    # ------------------------------------------------------------------ WiFi

    def scan_wifi(self) -> List[WifiScanEntry]:
        """触发扫描并解析结果。"""
        try:
            self.adb.shell("cmd wifi start-scan", timeout=8)
        except AdbError:
            pass
        import time
        time.sleep(3)
        try:
            out = self.adb.shell("cmd wifi list-scan-results", timeout=10)
        except AdbError:
            return []

        entries: List[WifiScanEntry] = []
        lines = out.splitlines()
        # 跳过表头
        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 5:
                continue
            # 格式: BSSID  Frequency  RSSI  Age  SSID  [Flags]
            bssid = parts[0]
            try:
                freq = int(parts[1])
            except ValueError:
                freq = 0
            try:
                # RSSI 形如 -44(0:-46/1:-48)，取括号前的主数值
                rssi = int(float(parts[2].split("(")[0]))
            except ValueError:
                rssi = 0
            # SSID 可能含空格，从索引 4 起拼接到第一个 Flags 前
            rest = line.split(maxsplit=4)
            ssid = rest[4] if len(rest) > 4 else ""
            # 分离 SSID 与 Flags：SSID 是引号包裹或纯文本，Flags 以 [ 开头
            flags_idx = ssid.find("[")
            flags = ""
            if flags_idx >= 0:
                flags = ssid[flags_idx:]
                ssid = ssid[:flags_idx].strip()
            security = self._parse_security(flags)
            # 跳过空 SSID 的隐藏网络
            if not ssid:
                continue
            entries.append(WifiScanEntry(
                ssid=ssid, bssid=bssid, frequency_mhz=freq,
                rssi=rssi, security=security))
        return entries

    @staticmethod
    def _parse_security(flags: str) -> str:
        """从 Flags 推断加密类型。"""
        if "WPA3" in flags:
            return "WPA3"
        if "WPA2" in flags or "RSN" in flags:
            return "WPA2"
        if "WPA" in flags:
            return "WPA"
        if "WEP" in flags:
            return "WEP"
        return "开放" if not flags else "未知"

    def get_current_ssid(self) -> str:
        """读取当前连接的网络名。"""
        try:
            out = self.adb.shell("cmd wifi status", timeout=8)
        except AdbError:
            return ""
        m = re.search(r'Wifi is connected to "([^"]+)"', out)
        return m.group(1) if m else ""

    def connect_wifi(self, ssid: str, password: str, security: str = "wpa2") -> Tuple[bool, str]:
        """连接指定 WiFi 网络。

        security: wpa2 / wpa / open（cmd wifi connect-network 只支持 wpa2/wpa/open）。
        Quest 实测 `cmd wifi connect-network "SSID" wpa2 "密码"` 可用。
        """
        sec = security.lower()
        if "wpa3" in sec:
            sec = "wpa2"  # 命令层暂不支持 wpa3，回退 wpa2 尝试
        try:
            if sec == "open":
                self.adb.shell(f'cmd wifi connect-network "{ssid}" open', timeout=20)
            else:
                self.adb.shell(
                    f'cmd wifi connect-network "{ssid}" {sec} "{password}"', timeout=20)
            import time
            time.sleep(5)
            # 回读当前连接确认
            cur = self.get_current_ssid()
            if cur == ssid:
                return True, f"已连接 {ssid} ✅"
            return False, f"命令已执行，但当前连接 {cur or '（未连接）'}，可能密码错误"
        except AdbError as exc:
            return False, f"连接失败: {exc}"

    # ------------------------------------------------------------------ 屏幕电源

    def get_power_state(self) -> PowerState:
        """读取屏幕电源状态。"""
        state = PowerState()
        try:
            out = self.adb.shell("dumpsys power | grep -iE 'mWakefulness=|mProximity'", timeout=8)
            m = re.search(r"mWakefulness=(\w+)", out)
            if m:
                state.wakefulness = m.group(1)
            m = re.search(r"mProximityPositive=(\w+)", out)
            if m:
                state.proximity_positive = m.group(1) == "true"
        except AdbError:
            pass
        try:
            out = self.adb.shell("settings get global stay_on_while_plugged_in", timeout=8)
            state.stay_on = out.strip() not in ("", "0", "null")
        except AdbError:
            pass
        try:
            out = self.adb.shell("settings get global screen_off_timeout", timeout=8)
            if out.strip() not in ("", "null"):
                state.screen_timeout_ms = int(out.strip())
        except (AdbError, ValueError):
            pass
        return state

    def wake_screen(self) -> bool:
        """强制唤醒屏幕（KEYCODE_WAKEUP）。"""
        try:
            self.adb.shell("input keyevent KEYCODE_WAKEUP", timeout=8)
            return True
        except AdbError:
            return False

    def set_stay_on(self, enabled: bool) -> bool:
        """设置插电时屏幕常亮。enabled=True 保持常亮（7=充电+USB），False 恢复默认。"""
        try:
            if enabled:
                self.adb.shell("svc power stayon true", timeout=8)
                self.adb.shell("settings put global stay_on_while_plugged_in 7", timeout=8)
            else:
                self.adb.shell("svc power stayon false", timeout=8)
                self.adb.shell("settings put global stay_on_while_plugged_in 0", timeout=8)
            return True
        except AdbError:
            return False

    # ------------------------------------------------------------------ 前台诊断

    def get_foreground(self) -> ForegroundInfo:
        """解析当前前台 Activity 与可见窗口。"""
        info = ForegroundInfo()
        try:
            out = self.adb.shell("dumpsys activity activities", timeout=12)
            # 收集所有 topResumedActivity
            resumed = re.findall(r"topResumedActivity=ActivityRecord\S+ u0 (\S+)", out)
            info.resumed_activities = list(dict.fromkeys(resumed))  # 去重保序
        except AdbError:
            pass
        try:
            out = self.adb.shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp' | head -4", timeout=8)
            # mCurrentFocus=Window{... u0 <pkg>/<act>}，取 u0 后面的部分
            m = re.search(r"mCurrentFocus=Window\{\S+ u0 (\S+)}", out)
            if m:
                info.focused_window = m.group(1)
            m = re.search(r"mFocusedApp=ActivityRecord\S+ u0 (\S+)", out)
            if m:
                info.focused_app = m.group(1)
        except AdbError:
            pass
        try:
            out = self.adb.shell(
                "dumpsys window windows | grep -E 'Window #' ", timeout=10)
            for line in out.splitlines():
                # Window #N Window{... u0 <pkg>/<act>}:
                m = re.search(r"u0 ([^/{}]+)", line)
                if m:
                    pkg = m.group(1)
                    if pkg not in info.visible_windows:
                        info.visible_windows.append(pkg)
        except AdbError:
            pass
        return info

    def get_foreground_app_detail(self, package: str) -> ForegroundAppDetail:
        """查询前台应用的详情：包名 + 是否开机自启。"""
        detail = ForegroundAppDetail(package=package)
        if not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+", package):
            return detail
        try:
            out = self.adb.shell(f"dumpsys package {package}", timeout=15)
            # 仅在接收器表内识别，多个目标时不擅自选择。
            receivers = self._boot_components(package, out)
            detail.boot_auto_start = bool(receivers) or "BOOT_AUTO_START" in out
            if len(receivers) == 1:
                detail.boot_receiver = receivers[0]
            # 提取 Activity 入口（MAIN 或 BOOT_AUTO_START 的 cmp）
            m2 = re.search(r"cmp=([\w./]+)", out)
            if m2:
                detail.activity = m2.group(1)
        except AdbError:
            pass
        return detail

    # ------------------------------------------------------------------ 应用救援

    def force_stop_app(self, package: str) -> bool:
        """强制停止应用（释放前台）。"""
        try:
            self.adb.shell(f"am force-stop {package}", timeout=12)
            return True
        except AdbError:
            return False

    def disable_boot_auto_start(self, package: str) -> bool:
        """仅禁用明确识别到的唯一开机接收器，不猜测组件名。"""
        detail = self.get_foreground_app_detail(package)
        if not detail.boot_receiver or not detail.boot_receiver.startswith(package + "/"):
            return False
        return self.disable_boot_receiver(detail.boot_receiver)[0]

    def go_home(self) -> bool:
        """返回 VR Home（vrshell 主界面）。"""
        try:
            self.adb.shell("am start -n com.oculus.vrshell/.HomeActivity", timeout=12)
            return True
        except AdbError:
            return False

    def disable_package(self, package: str) -> bool:
        """彻底禁用整个应用包（pm disable-user --user 0）。

        比「禁用开机自启」更彻底：禁用包内所有组件（含 Activity/服务/VR 会话/开机接收器），
        系统重启后不再加载该应用的任何会话与画面。用于根治第三方应用霸占 VR 渲染层、
        「退不出」且常规 force-stop 无效的场景。可逆：用 enable_package() 恢复，不删数据。
        """
        try:
            out = self.adb.shell(f"pm disable-user --user 0 {package}", timeout=15)
            # 成功时输出 "Package <pkg> new state: disabled-user"
            return "new state: disabled" in out.lower()
        except AdbError:
            return False

    def enable_package(self, package: str) -> bool:
        """重新启用被 disable_package 禁用的应用包（pm enable）。"""
        try:
            out = self.adb.shell(f"pm enable {package}", timeout=15)
            # 成功时输出 "Package <pkg> new state: enabled"
            return "new state: enabled" in out.lower()
        except AdbError:
            return False

    def get_package_enabled(self, package: str) -> Optional[bool]:
        """查询应用包是否被启用。True=启用，False=被禁用，None=查询失败。

        通过 pm 的包状态判断；enabled=0 默认启用、3=disabled-user、2=disabled。
        """
        try:
            out = self.adb.shell(f"dumpsys package {package}", timeout=15)
            m = re.search(r"User 0:.*enabled=(\d+)", out)
            if m:
                code = int(m.group(1))
                return code in (0, 1)  # 0=默认启用, 1=显式启用
            return None
        except AdbError:
            return None

    # ------------------------------------------------------------------ 开机自启诊断

    # 开机自启广播的 Action：这些广播会触发应用在开机时被系统拉起
    _BOOT_ACTIONS = (
        "android.intent.action.BOOT_COMPLETED",
        "android.intent.action.LOCKED_BOOT_COMPLETED",
        "android.intent.action.QUICKBOOT_POWERON",
        "com.htc.intent.action.QUICKBOOT_POWERON",
    )
    # 开机自启接收器常见命名（用于无法从 broadcast 精确判断时兜底提示）
    _BOOT_RECEIVER_HINTS = ("BootReceiver", "BootBroadcastReceiver",
                            "LocationSDKServiceBootReceiver", ".Boot")

    def list_boot_auto_start(self,
                             include_meta_system: bool = False) -> List[BootAutoStartInfo]:
        """枚举所有带「开机自启接收器」的应用。

        原理：dumpsys package 的 Receiver Resolver Table 里，凡是注册了
        BOOT_COMPLETED / LOCKED_BOOT_COMPLETED / QUICKBOOT_POWERON 广播的
        组件，都会在开机时被系统拉起。逐一解析每个包的 receiver 表，
        过滤掉 androidx.work 等框架自动生成的调度器（它们不是真正的前台自启）。
        include_meta_system=True 时同时返回 Meta 系统组件（仅诊断、不提供禁用）。
        """
        out = self.adb.shell("pm list packages", timeout=40)
        pkgs = [ln.strip().replace("package:", "")
                for ln in out.splitlines() if ln.strip()]
        results: List[BootAutoStartInfo] = []
        for pkg in pkgs:
            # 默认跳过 Meta 系统组件与 Android 系统组件（防止误禁用系统能力）
            # 注意包名可能是裸 android（系统核心包），也一并跳过
            if not include_meta_system and (
                    pkg.startswith("com.oculus.") or pkg.startswith("com.meta.")
                    or pkg.startswith("com.android") or pkg.startswith("android")):
                continue
            recs = self._parse_boot_receivers(pkg)
            if not recs:
                continue
            is_sys = (pkg.startswith("com.oculus.") or pkg.startswith("com.meta."))
            results.append(BootAutoStartInfo(
                package=pkg,
                receivers=recs,
                is_meta_system=is_sys,
                description=describe_app(pkg),
            ))
        results.sort(key=lambda a: a.package)
        return results

    def _parse_boot_receivers(self, package: str) -> List[BootReceiverInfo]:
        """解析单个包的开机自启接收器组件列表。

        遍历 Receiver Resolver Table 段：命中开机 Action 的组件即为开机自启
        接收器。过滤：
        - androidx / android 框架调度器（work.impl 等），它们是后台任务调度，
          不会在开机时弹出前台画面；
        - 组件名未含 Boot 提示词的组件若同时匹配多个 Action 也保留。
        返回 (组件名, 是否启用) 列表，按组件名排序。
        """
        try:
            out = self.adb.shell(f"dumpsys package {package}", timeout=15)
        except AdbError:
            return []
        recs = self._boot_components(package, out)
        # 查询每个组件的启用状态（pm 的 component 状态）
        ordered: List[BootReceiverInfo] = []
        for comp in sorted(recs):
            enabled = self.get_component_enabled(comp)
            ordered.append(BootReceiverInfo(component=comp, enabled=enabled))
        return ordered

    def get_component_enabled(self, component: str) -> bool:
        """查询组件（如 pkg/.receiver.BootReceiver）是否启用。默认视为启用。

        dumpsys package 中每个组件有 enabled 字段；查询失败时按启用处理，
        避免误判导致「已禁用还重复禁用」。
        """
        pkg = component.split("/", 1)[0]
        comp = component.split("/", 1)[1] if "/" in component else component
        try:
            out = self.adb.shell(f"dumpsys package {pkg}", timeout=15)
        except AdbError:
            return True
        # 定位组件行：<pkg>/<comp> 状态信息块中的 enabled=N
        for i, line in enumerate(out.splitlines()):
            if re.search(rf"{re.escape(comp)}\s*(?:=| )", line) and "enabled=" in line:
                m = re.search(r"enabled=(\d+)", line)
                if m:
                    return int(m.group(1)) in (0, 1)  # 0=默认启用,1=显式启用
        # 组件行可能不带 enabled，回退到包级状态
        return True

    @classmethod
    def _boot_components(cls, package: str, out: str) -> List[str]:
        """只匹配当前广播标题下的接收器，避免跨组件误判。"""
        receivers = set()
        in_table = False
        boot_action = False
        for line in out.splitlines():
            key = line.strip()
            if key == "Receiver Resolver Table:":
                in_table = True
                continue
            if not in_table:
                continue
            if line and not line[0].isspace():
                break
            if key.endswith(":"):
                action = key[:-1]
                boot_action = action in cls._BOOT_ACTIONS or action.split(".")[-1] == "BOOT_AUTO_START"
            elif boot_action:
                match = re.search(rf"(?<!\S){re.escape(package)}/([\w.]+)\s+filter\b", line)
                if match and not match[1].startswith("androidx.") and ".work." not in match[1]:
                    receivers.add(f"{package}/{match[1]}")
        return sorted(receivers)

    def disable_boot_receiver(self, component: str) -> Tuple[bool, str]:
        """组件受保护时明确失败，绝不改为操作整个应用。"""
        return self._set_boot_receiver(component, False)

    def enable_boot_receiver(self, component: str) -> Tuple[bool, str]:
        """恢复指定组件，不改变包的启用状态。"""
        return self._set_boot_receiver(component, True)

    def _set_boot_receiver(self, component: str, enable: bool) -> Tuple[bool, str]:
        """拒绝裸包名，避免组件操作被 pm 解读为整包操作。"""
        if not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+/\.?[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*", component):
            return False, "需要完整的开机接收器组件名"
        action = "enable" if enable else "disable-user"
        state = "enabled" if enable else "disabled"
        try:
            result = self.adb.run(["shell", "pm", action, "--user", "0", component], timeout=15)
        except AdbError as exc:
            return False, str(exc)
        out = (result.stdout or "") + (result.stderr or "")
        if "SecurityException" in out or "cannot change" in out:
            return False, "系统拒绝修改接收器，未操作整个应用"
        if result.ok and f"new state: {state}" in out.lower():
            return True, f"已{'启用' if enable else '禁用'}开机接收器 {self._boot_short(component)}"
        return False, out.strip()[:160] or "未确认接收器状态变化"

    @staticmethod
    def _boot_short(component: str) -> str:
        """把完整组件名缩成 '包名/…/BootReceiver' 的短形式用于展示。"""
        pkg, _, comp = component.partition("/")
        return f"{pkg}/{comp.split('.')[-1] if comp else comp}"

    def get_quest_assistant_status(self) -> dict:
        """读取 Quest 助手（原生语音助手守护进程）的运行状态。

        Quest 3 的「助手」由 /system_ext 的 voiceassistantserver 原生进程承载，
        由系统 init 在开机时拉起（class late_start），受 SELinux 保护，adb shell
        无法直接关闭（非 root）。面板据此提示用户去头显设置里关闭。
        返回 dict：{running, package_enabled, daemon_name}。
        """
        status = {"running": False, "package_enabled": True, "daemon_name": "voiceassistantserver"}
        try:
            svc = self.adb.shell(
                "getprop init.svc.voiceassistantserver", timeout=10).strip()
            status["running"] = svc.lower() == "running"
        except AdbError:
            pass
        # 附带 assistant 包启用状态（供面板展示）
        state = self.get_package_enabled("com.oculus.assistant")
        if state is not None:
            status["package_enabled"] = state
        return status

    # ------------------------------------------------------------------ 控制器

    def get_controller_info(self) -> ControllerInfo:
        """检测控制器与输入设备。"""
        info = ControllerInfo()
        try:
            out = self.adb.shell("dumpsys input", timeout=10)
            info.controllers = len(re.findall(r"INPUT_DEVICE_CLASS_VR_PERIPHERAL", out))
            info.has_input_device = bool(re.search(r"Touch_Controller|VR_PERIPHERAL", out))
            if "Touch_Controller" in out:
                info.hand_tracking_hint = "检测到 Touch 控制器"
        except AdbError:
            pass
        try:
            out = self.adb.shell("dumpsys bluetooth_manager", timeout=10)
            # 只取"已配对"相关的设备名：过滤 A2DP codec 配置名（DualDev_*/SingleDev_*）
            # 这类名字是蓝牙音频 sink 配置，不是真实设备，直接排除。
            codec_noise = re.compile(
                r"DualDev_|SingleDev_|CurrentPlaybackState|Sink_|Src_|AAC|aptX")
            for m in re.finditer(r"(?:^\s*[nN]ame:\s*)(\S.*)", out, re.M):
                dev = m.group(1).strip()
                if not dev or codec_noise.search(dev):
                    continue
                if dev not in info.bonded_devices:
                    info.bonded_devices.append(dev)
        except AdbError:
            pass
        return info

    # ------------------------------------------------------------------ 截屏

    def capture_screenshot(self, local_path: str) -> Optional[str]:
        """截屏并拉取到本地 PC。

        用 exec-out 直接获取二进制 PNG，避免文本解码损坏。
        返回保存的本地路径；失败返回 None。

        注意：Quest 3 在 VR 渲染模式下，标准 screencap 只能输出
        0 字节（VR 画面走专用合成器，不走 Android Surface）。
        因此这里对空数据返回 None，由 UI 提示用户该限制。
        """
        try:
            data = self.adb.run_bytes(["exec-out", "screencap", "-p"], timeout=30)
        except AdbError:
            return None
        if not data:
            return None
        # 空 PNG（VR 模式常见）：长度过小视为失败
        if len(data) < 1000:
            return None
        try:
            os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
            with open(local_path, "wb") as f:
                f.write(data)
            return local_path
        except OSError:
            return None

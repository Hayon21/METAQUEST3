"""ADB 工具箱服务层 —— 常用 adb 命令的一键封装。

把排障时频繁手敲的 adb 命令固化为可调用的方法：
- 设备重启 / 重启系统 UI（vrshell 异常时恢复到 VR Home）
- 无线 ADB 连接（USB 转 Wi-Fi，先 tcpip 再 connect）
- 日志与电池统计重置
- 内存 / 显示 / 网络信息读取（供仪表盘与工具箱展示）
- 自由 shell 命令执行（完整回显 stdout/stderr/返回码）

底层统一复用 AdbService.run（顶层 adb 命令）与 AdbService.shell（shell 命令），
与工程其它服务层风格一致。
"""

from __future__ import annotations

import re
from typing import Dict, Optional

from core.adb_service import AdbError, AdbResult, AdbService


# 常用按键映射：中文 label → Android keycode
# （HOME=3, BACK=4, POWER=26, VOLUME_UP=24, VOLUME_DOWN=25, MENU=82）
KEY_EVENTS: dict = {
    "HOME": 3,
    "返回": 4,
    "电源": 26,
    "音量+": 24,
    "音量-": 25,
    "菜单": 82,
}


class AdbToolsService:
    """常用 adb 命令封装。"""

    def __init__(self, adb: AdbService):
        self.adb = adb

    # ------------------------------------------------------------------ 设备控制

    def restart_device(self) -> bool:
        """重启整个头显（adb reboot）。"""
        try:
            # ADB 非零退出码也代表重启请求失败。
            return self.adb.run(["reboot"], timeout=20).ok
        except AdbError:
            return False

    def restart_system_ui(self) -> bool:
        """重启系统 UI：强制停止 vrshell，系统会自动重新拉起。

        场景：VR 桌面卡死、虚拟阁退不出、画面冻结。比整机重启快。
        """
        try:
            self.adb.shell("am force-stop com.oculus.vrshell", timeout=15)
            return True
        except AdbError:
            return False

    def enable_wireless_adb(self, port: int = 5555) -> tuple[bool, str]:
        """把 USB 连接转为无线 ADB（Wi-Fi ADB）。

        流程：读取 wlan0 IP → adb tcpip <port> → adb connect ip:port。
        要求当前是 USB 连接；成功后即可拔线。
        返回 (是否成功, 提示信息或 ip:port)。
        """
        ip = self._get_wlan_ip()
        if not ip:
            return False, "无法读取头显 Wi-Fi IP，请确认已连接网络"
        try:
            result = self.adb.run(["tcpip", str(port)], timeout=15)
            if not result.ok:
                return False, result.stderr or "切换无线调试失败"
        except AdbError as exc:
            return False, f"tcpip 失败: {exc}"
        addr = f"{ip}:{port}"
        try:
            # TCP 服务重启存在延迟，按实际在线状态确认。
            import time
            ok = False
            for delay in (0.5, 1, 2):
                time.sleep(delay)
                result = self.adb.run(["connect", addr], timeout=10)
                ok = result.ok and any(d.serial == addr and d.state == "device"
                                       for d in self.adb.list_devices())
                if ok:
                    break
        except AdbError as exc:
            return False, f"connect 失败: {exc}"
        return ok, addr if ok else f"无线连接未就绪，请检查 {addr}"

    def disconnect_wireless(self) -> bool:
        """断开无线 ADB 连接。"""
        try:
            # 仅断开明确选定的无线设备，避免影响其他调试窗口。
            targets = [d.serial for d in self.adb.list_devices()
                       if (":" in d.serial or "_adb-tls-connect" in d.serial)
                       and (not self.adb.serial or self.adb.serial == d.serial)]
            if len(targets) != 1:
                return False
            return self.adb.run(["disconnect", targets[0]], timeout=15).ok
        except AdbError:
            return False

    def clear_logcat(self) -> bool:
        """清空 logcat 日志缓冲（logcat -c）。"""
        try:
            self.adb.shell("logcat -c", timeout=10)
            return True
        except AdbError:
            return False

    def reset_battery_stats(self) -> bool:
        """重置电池使用统计（dumpsys batterystats --reset）。"""
        try:
            self.adb.shell("dumpsys batterystats --reset", timeout=15)
            return True
        except AdbError:
            return False

    # ------------------------------------------------------------------ 信息读取

    def get_memory_info(self) -> Dict[str, int]:
        """读取运行内存信息（KB 单位），返回 MemTotal/MemFree/MemAvailable。"""
        info: Dict[str, int] = {}
        try:
            out = self.adb.shell("cat /proc/meminfo", timeout=8)
        except AdbError:
            return info
        for key in ("MemTotal", "MemFree", "MemAvailable"):
            m = re.search(rf"^{key}:\s+(\d+)", out, re.M)
            if m:
                info[key] = int(m.group(1))
        return info

    def get_display_info(self) -> Dict[str, str]:
        """读取屏幕分辨率与 DPI。返回 resolution（如 2064x2208）与 density。"""
        info: Dict[str, str] = {}
        try:
            out = self.adb.shell("wm size", timeout=8)
            m = re.search(r"Physical size:\s*(\d+x\d+)", out)
            if m:
                info["resolution"] = m.group(1)
        except AdbError:
            pass
        try:
            out = self.adb.shell("wm density", timeout=8)
            m = re.search(r"Physical density:\s*(\d+)", out)
            if m:
                info["density"] = m.group(1)
        except AdbError:
            pass
        return info

    def get_network_info(self) -> Dict[str, str]:
        """读取网络信息：wlan0 IP、网关、WiFi SSID。"""
        info: Dict[str, str] = {}
        ip = self._get_wlan_ip()
        if ip:
            info["ip"] = ip
        try:
            out = self.adb.shell("ip route", timeout=8)
            m = re.search(r"via\s+([\d.]+)", out)
            if m:
                info["gateway"] = m.group(1)
        except AdbError:
            pass
        return info

    def _get_wlan_ip(self) -> str:
        """读取 wlan0 的 IPv4 地址。"""
        try:
            out = self.adb.shell("ip addr show wlan0", timeout=8)
            m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", out)
            if m:
                return m.group(1)
        except AdbError:
            pass
        return ""

    # ------------------------------------------------------------------ adb 服务

    def restart_adb_server(self) -> tuple[bool, str]:
        """重启 adb 服务（kill-server + start-server）。

        场景：adb 卡死、设备列表为空、设备一直 offline。重启后设备需重新识别。
        """
        try:
            self.adb.run(["kill-server"], timeout=15)
            result = self.adb.run(["start-server"], timeout=15)
            ok = result.returncode == 0
            return ok, ("adb 服务已重启 ✅" if ok else f"启动失败: {result.stderr}")
        except AdbError as exc:
            return False, f"重启 adb 失败: {exc}"

    # ------------------------------------------------------------------ 应用操作

    def dumpsys_app_meminfo(self, package: str) -> str:
        """查看单个应用的内存占用明细（dumpsys meminfo）。"""
        try:
            out = self.adb.shell(f"dumpsys meminfo {package}", timeout=20)
        except AdbError as exc:
            return f"读取失败: {exc}"
        if not out.strip():
            return f"{package} 未运行或无内存信息"
        # 截取关键段：进程内存总量行与占比行
        lines = out.splitlines()
        keep = []
        for ln in lines:
            if "TOTAL" in ln or "Pss" in ln or "Native Heap" in ln or "Dalvik Heap" in ln:
                keep.append(ln.strip())
        if keep:
            return "内存明细：\n" + "\n".join(keep[:12])
        return out[:1200]  # 回退：返回原始输出前部

    def clear_app_data(self, package: str) -> tuple[bool, str]:
        """清除应用数据（pm clear，重置应用但不卸载）。"""
        try:
            out = self.adb.shell(f"pm clear {package}", timeout=30)
        except AdbError as exc:
            return False, f"清除失败: {exc}"
        out = out.strip()
        ok = "Success" in out
        return ok, (out if out else "已清除数据")

    def grant_permission(self, package: str, permission: str) -> tuple[bool, str]:
        """授予应用权限（pm grant）。

        pm grant 成功时通常无输出；失败会返回 Security exception 等报错。
        """
        try:
            result = self.adb.run(["shell", "pm", "grant", package, permission],
                                  timeout=15)
        except AdbError as exc:
            return False, f"授权失败: {exc}"
        err = (result.stderr or "").strip()
        if err and ("Error" in err or "Exception" in err or "exception" in err):
            return False, err
        return True, f"已授予 {permission}"

    def revoke_permission(self, package: str, permission: str) -> tuple[bool, str]:
        """撤销应用权限（pm revoke），成功判据同 grant。"""
        try:
            result = self.adb.run(["shell", "pm", "revoke", package, permission],
                                  timeout=15)
        except AdbError as exc:
            return False, f"撤销失败: {exc}"
        err = (result.stderr or "").strip()
        if err and ("Error" in err or "Exception" in err or "exception" in err):
            return False, err
        return True, f"已撤销 {permission}"

    def list_app_permissions(self, package: str) -> str:
        """列出应用声明的权限及授权状态（dumpsys package 解析）。"""
        try:
            out = self.adb.shell(f"dumpsys package {package}", timeout=15)
        except AdbError as exc:
            return f"读取失败: {exc}"
        # 提取 requested permissions 段到包信息结束
        idx = out.find("requested permissions:")
        if idx < 0:
            return f"{package} 未声明权限（或不是应用包）"
        seg = out[idx:idx + 3000]
        lines = []
        for ln in seg.splitlines()[:40]:
            stripped = ln.strip()
            if not stripped:
                continue
            # 跳过"All requested permissions known to the platform"标题
            if "known to the platform" in stripped:
                continue
            state = ""
            if stripped.startswith("[x]") or "granted=true" in stripped:
                state = "✅ 已授权"
            elif stripped.startswith("[ ]"):
                state = "❌ 未授权"
            lines.append(f"{state}  {stripped.lstrip('[x]').lstrip('[').lstrip(']').strip()}"
                         if state else stripped)
        return "\n".join(lines[:20]) if lines else f"{package} 无权限信息"

    # ------------------------------------------------------------------ 按键模拟

    def send_keyevent(self, keycode: int) -> bool:
        """发送一个按键事件（input keyevent）。"""
        try:
            self.adb.shell(f"input keyevent {keycode}", timeout=10)
            return True
        except AdbError:
            return False

    # ------------------------------------------------------------------ 自由命令

    def run_shell_command(self, cmd: str) -> AdbResult:
        """执行任意 shell 命令，返回完整结果（含 stdout/stderr/返回码）。

        UI 层据此回显命令输出。命令内容由用户自由输入，直接透传。
        """
        try:
            return self.adb.run(["shell", cmd], timeout=30)
        except AdbError as exc:
            return AdbResult(command=f"shell {cmd}", stdout="", stderr=str(exc),
                             returncode=-1, duration_ms=0.0)

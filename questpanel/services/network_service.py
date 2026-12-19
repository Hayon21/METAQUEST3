"""网络服务层 —— 封装 Quest 网络相关的全部 ADB 操作。

对应设计文档的两条线：

【第一条线：修复连通性误判与时间同步】
- 强制门户检测 captive_portal_mode：0=关闭检测（连上路由即视为正常网络），1=恢复默认
- 连通性检测总开关 captive_portal_detection_enabled
- NTP 时间服务器：默认 Google，改为国内源（ntp.aliyun.com / ntp.ntsc.ac.cn）
- 代理配置：HTTP 代理 IP/端口（全局 global.http_proxy）
- 私有 DNS / 自定义 DNS

【第二条线：Wi-Fi 链路诊断】
- 当前 Wi-Fi 信息：SSID、频段、速率、信号强度、网关、IP
- ping 测试：到目标服务器的延迟与丢包
- 开发者模式与 USB 调试状态检测（供开发者适配模块使用）

注意：
- settings put global 写入的是系统数据库，重启后保留（持久化）。
- 代理 http_proxy 的持久性可能受限，UI 需提示用户重启后复查。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from core.adb_service import AdbError, AdbService


# ---------------------------------------------------------------- 数据模型

@dataclass
class NetworkFixStatus:
    """网络环境适配项的当前状态。"""

    captive_portal_mode: int = -1        # 0=已修复, 1=默认, -1=未知
    detection_enabled: int = -1          # 0=已修复, 1=默认, -1=未知
    ntp_server: str = ""                 # 当前 NTP 服务器
    http_proxy: str = ""                 # 当前 HTTP 代理 (host:port 或空)

    @property
    def captive_fixed(self) -> bool:
        return self.captive_portal_mode == 0

    @property
    def detection_fixed(self) -> bool:
        return self.detection_enabled == 0

    @property
    def ntp_adapted(self) -> bool:
        """NTP 是否已适配国内（阿里云或国家授时中心）。"""
        return self.ntp_server in ("ntp.aliyun.com", "ntp.ntsc.ac.cn", "ntp.aliyun.com.cn")


@dataclass
class WifiInfo:
    """当前 Wi-Fi 链路信息。"""

    ssid: str = ""            # 网络名
    connected: bool = False   # 是否已连接 Wi-Fi
    ip: str = ""              # 本机 IP
    gateway: str = ""         # 网关
    link_speed_mbps: int = 0 # 链路速率
    rssi: int = 0             # 信号强度 dBm (越接近0越强)
    band: str = ""            # 频段 (2.4GHz / 5GHz / 6GHz)
    channel: str = ""         # 信道
    frequency_mhz: int = 0    # 频率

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
class PingResult:
    """一次 ping 测试的结果。"""

    target: str = ""
    avg_ms: float = -1.0       # 平均延迟
    loss_pct: float = 100.0    # 丢包率
    samples: List[float] = field(default_factory=list)
    ok: bool = False
    jitter_ms: float = -1.0

    @property
    def summary(self) -> str:
        if not self.ok:
            return f"{self.target}: 无法连通（丢包 {self.loss_pct:.0f}%）"
        variation = f" · 抖动 {self.jitter_ms:.1f} ms" if self.jitter_ms >= 0 else ""
        latency = f"{self.avg_ms:.1f} ms" if self.avg_ms >= 0 else "延迟未知"
        return f"{self.target}  {latency}{variation} · 丢包 {self.loss_pct:.0f}%"


@dataclass
class DevModeStatus:
    """开发者模式与 USB 调试状态。"""

    development_enabled: bool = False   # 开发者选项开关
    adb_ready: bool = False             # adb 设备为 device 状态
    adb_unauthorized: bool = False      # adb 显示 unauthorized
    adb_state: str = "disconnected"     # 原始状态
    serial: str = ""                    # 设备序列号

    @property
    def summary(self) -> Tuple[str, str]:
        """返回 (状态徽章文案, 颜色)。"""
        if not self.development_enabled:
            return ("开发者模式未启用", "#e53935")
        if self.adb_unauthorized:
            return ("USB 调试待授权", "#ff9800")
        if self.adb_ready:
            return ("开发者模式已启用 · USB 调试就绪", "#4caf50")
        return ("开发者模式已启用 · 等待 USB", "#ff9800")


# ---------------------------------------------------------------- 服务主体

class NetworkService:
    """网络配置读写与诊断服务。"""

    # 国内常用 NTP 服务器
    NTP_SERVERS = [
        "ntp.aliyun.com",
        "ntp.ntsc.ac.cn",
        "ntp1.aliyun.com",
    ]

    def __init__(self, adb: AdbService):
        self.adb = adb

    # ------------------------------------------------------------------ 读取

    def get_fix_status(self) -> NetworkFixStatus:
        """读取网络环境适配各项当前值。"""
        status = NetworkFixStatus()
        try:
            v = self.adb.shell("settings get global captive_portal_mode").strip()
            status.captive_portal_mode = int(v) if v not in ("null", "") else -1
        except (AdbError, ValueError):
            pass
        try:
            v = self.adb.shell("settings get global captive_portal_detection_enabled").strip()
            status.detection_enabled = int(v) if v not in ("null", "") else -1
        except (AdbError, ValueError):
            pass
        try:
            status.ntp_server = self.adb.shell("settings get global ntp_server").strip()
            if status.ntp_server == "null":
                status.ntp_server = ""
        except AdbError:
            pass
        try:
            status.http_proxy = self.adb.shell("settings get global http_proxy").strip()
            if status.http_proxy == "null":
                status.http_proxy = ""
        except AdbError:
            pass
        return status

    # ------------------------------------------------------------------ 写入：连通性修复

    def set_captive_portal_mode(self, mode: int) -> bool:
        """设置强制门户检测：0=关闭（修复），1=恢复默认。"""
        try:
            self.adb.shell(f"settings put global captive_portal_mode {mode}")
            # 回读确认
            got = self.adb.shell("settings get global captive_portal_mode").strip()
            return got == str(mode)
        except AdbError:
            return False

    def set_detection_enabled(self, enabled: int) -> bool:
        """设置连通性检测总开关：0=关闭，1=启用。"""
        try:
            self.adb.shell(f"settings put global captive_portal_detection_enabled {enabled}")
            got = self.adb.shell("settings get global captive_portal_detection_enabled").strip()
            return got == str(enabled)
        except AdbError:
            return False

    # ------------------------------------------------------------------ 写入：NTP

    def set_ntp_server(self, server: str) -> bool:
        """替换 NTP 时间服务器。"""
        try:
            self.adb.shell(f"settings put global ntp_server {server}")
            got = self.adb.shell("settings get global ntp_server").strip()
            return got == server
        except AdbError:
            return False

    # ------------------------------------------------------------------ 写入：代理与 DNS

    def set_http_proxy(self, host: str, port: str) -> bool:
        """设置 HTTP 代理（host:port）。传空 host/port 则清除代理。

        注意：Android 的 http_proxy 设置在部分系统重启后可能被覆盖，
        UI 需提示用户重启后复查。
        """
        try:
            if host and port:
                self.adb.shell(f"settings put global http_proxy {host}:{port}")
            else:
                self.adb.shell("settings put global http_proxy :0")
            got = self.adb.shell("settings get global http_proxy").strip()
            return host == "" or (f"{host}:{port}" in got)
        except AdbError:
            return False

    def clear_http_proxy(self) -> bool:
        """清除 HTTP 代理。"""
        try:
            self.adb.shell("settings put global http_proxy :0")
            return True
        except AdbError:
            return False

    def set_private_dns(self, dns: str) -> bool:
        """设置私有 DNS（如 dns.google 或 1.1.1.1）。传空则清除。"""
        try:
            if dns:
                self.adb.shell(f"settings put global private_dns_mode hostname")
                self.adb.shell(f"settings put global private_dns_specifier {dns}")
            else:
                self.adb.shell("settings put global private_dns_mode off")
                self.adb.shell("settings delete global private_dns_specifier")
            return True
        except AdbError:
            return False

    # ------------------------------------------------------------------ Wi-Fi 信息

    def get_wifi_info(self) -> WifiInfo:
        """读取当前 Wi-Fi 链路信息（SSID/频段/速率/信号/信道）。"""
        info = WifiInfo()
        try:
            # 已连接 Wi-Fi 标志
            out = self.adb.shell("dcmd wifi status", timeout=10) \
                if False else self.adb.shell("cmd wifi status", timeout=10)
            if "Wifi is connected" in out or "wifi connected" in out.lower():
                info.connected = True
        except AdbError:
            pass

        # 链路信息：iproute2 输出
        try:
            out = self.adb.shell("ip link show wlan0", timeout=8)
            m = re.search(r"state (\w+)", out)
            if m and m.group(1) == "UP":
                info.connected = True
        except AdbError:
            pass

        # 链路速率 & 频率（iwnl/wpa_cli 或 wlan0 属性）
        try:
            out = self.adb.shell("cat /proc/net/wireless", timeout=8)
            for line in out.splitlines():
                if "wlan0" in line:
                    parts = line.split()
                    # 格式: wlan0: 0.    57.  -45.  -45.  0  0  0  0  0  0
                    if len(parts) >= 4:
                        try:
                            info.rssi = int(float(parts[3]))
                        except ValueError:
                            pass
        except (AdbError, ValueError):
            pass

        # IP 与网关
        try:
            out = self.adb.shell("ip route", timeout=8)
            m = re.search(r"src ([\d.]+)", out)
            if m:
                info.ip = m.group(1)
            m2 = re.search(r"default via ([\d.]+)", out)
            if m2:
                info.gateway = m2.group(1)
        except AdbError:
            pass

        # 频段/信道：尝试从 dcmd 或 wlan 属性
        try:
            out = self.adb.shell("cmd wifi status", timeout=10)
            m = re.search(r"freq: (\d+)", out)
            if m:
                freq = int(m.group(1))
                info.frequency_mhz = freq
                if freq >= 5160 and freq < 6000:
                    info.band = "5GHz"
                elif freq >= 6000:
                    info.band = "6GHz"
                elif freq >= 2400 and freq < 2500:
                    info.band = "2.4GHz"
                # 信道 ≈ (freq-2407)/5 等，粗略
                if info.band:
                    info.channel = str(int((freq - 2407) / 5)) if info.band == "2.4GHz" \
                        else str(int((freq - 5000) / 5))
        except AdbError:
            pass
        return info

    # ------------------------------------------------------------------ ping

    def ping(self, target: str, count: int = 3, timeout: float = 12.0) -> PingResult:
        """执行 ping 测试，解析延迟与丢包。

        目标可为域名（ntp.aliyun.com / 网关 IP 等）。用 shell ping -c。
        """
        result = PingResult(target=target)
        # 只允许主机名、IP 字符和受限的采样次数。
        if not re.fullmatch(r"[a-zA-Z0-9:][a-zA-Z0-9.:-]{0,252}", target) or not 1 <= count <= 50:
            return result
        try:
            out = self.adb.shell(
                f"ping -c {count} -W 2 {target}", timeout=timeout)
        except AdbError:
            return result  # ok=False, loss=100

        # 丢包率: X packets transmitted, Y packets received, Z% packet loss
        m_loss = re.search(r"([\d.]+)% packet loss", out)
        if m_loss:
            result.loss_pct = float(m_loss.group(1))

        # 延迟: min/avg/max/mdev = a/b/c/d ms
        m_rtt = re.search(r"=\s*([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+)\s*ms", out)
        if m_rtt:
            result.avg_ms = float(m_rtt.group(2))
        # 以相邻回包往返时延差的绝对值均值估算抖动，单次回包无法估算。
        result.samples = [float(x) for x in re.findall(r"time=([0-9.]+)\s*ms", out)]
        if len(result.samples) > 1:
            gaps = [abs(a-b) for a,b in zip(result.samples, result.samples[1:])]
            result.jitter_ms = sum(gaps) / len(gaps)
        if not m_rtt and result.samples:
            result.avg_ms = sum(result.samples) / len(result.samples)
        if result.loss_pct < 100.0:
            result.ok = True
        return result

    # ------------------------------------------------------------------ 开发者模式

    def get_dev_mode_status(self) -> DevModeStatus:
        """检测开发者模式与 USB 调试状态。"""
        status = DevModeStatus()
        # 1. 开发者选项开关
        try:
            v = self.adb.shell("settings get global development_settings_enabled").strip()
            status.development_enabled = v == "1"
        except AdbError:
            status.development_enabled = False
        # 2. adb 设备状态
        try:
            devices = self.adb.list_devices()
            if not devices:
                status.adb_state = "disconnected"
            else:
                dev = devices[0]
                status.serial = dev.serial
                status.adb_state = dev.state
                status.adb_ready = dev.state == "device"
                status.adb_unauthorized = dev.state == "unauthorized"
        except AdbError:
            status.adb_state = "disconnected"
        return status

    def restart_adb_server(self) -> bool:
        """重启 adb 服务端（有时能重新唤起授权弹窗）。"""
        try:
            self.adb.run(["kill-server"])
            import time
            time.sleep(1)
            self.adb.run(["start-server"])
            return True
        except AdbError:
            return False

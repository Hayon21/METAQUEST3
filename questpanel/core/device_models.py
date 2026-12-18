"""设备信息数据模型。

定义 Quest 3 头显的状态快照（电量、温度、存储、性能指标等）与
性能统计的数据结构。这些模型贯穿 Dashboard / 性能模块 / 显示模块，
由各服务层填充，由 UI 层展示。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class HardwareSnapshot:
    """设备硬件状态快照（一次性采样）。"""

    model: str = ""                # 型号，如 Quest_3
    android_version: str = ""      # Android 系统版本
    build_incremental: str = ""    # 具体构建号
    battery_level: int = -1        # 电量百分比，-1 表示未知
    battery_status: str = ""       # 充电状态描述（charging/discharging/full）
    storage_total: int = 0         # 存储总字节
    storage_free: int = 0          # 存储剩余字节
    temperature: float = -1.0      # 温度（摄氏度），-1 表示未知
    refresh_rate: float = 0.0      # 当前刷新率
    connected_via: str = ""        # usb / wifi
    serial: str = ""               # 设备序列号
    timestamp: float = 0.0         # 采样时间戳
    raw_properties: Dict[str, str] = field(default_factory=dict)  # 原始属性缓存
    # ---- 仪表盘增强字段（安全默认值，向后兼容）
    ip_address: str = ""           # wlan0 的 IPv4 地址
    wifi_ssid: str = ""            # 当前连接的 WiFi 名称
    memory_total: int = 0          # 运行内存总字节
    memory_free: int = 0           # 运行内存可用字节
    resolution: str = ""           # 屏幕分辨率，如 2064x2208
    density: int = 0               # 屏幕 DPI
    cpu_abi: str = ""              # CPU 架构（ro.product.cpu.abi）
    gpu_renderer: str = ""         # GPU 渲染器（ro.hardware.gpu 等）

    @property
    def battery_percent_str(self) -> str:
        return f"{self.battery_level}%" if self.battery_level >= 0 else "未知"

    @property
    def storage_free_gb(self) -> float:
        return self.storage_free / (1024 ** 3) if self.storage_free else 0.0

    @property
    def storage_total_gb(self) -> float:
        return self.storage_total / (1024 ** 3) if self.storage_total else 0.0

    @property
    def storage_usage_ratio(self) -> float:
        """已用空间占比（0~1）。"""
        if self.storage_total <= 0:
            return 0.0
        used = self.storage_total - self.storage_free
        return max(0.0, min(1.0, used / self.storage_total))

    @property
    def memory_usage_ratio(self) -> float:
        """运行内存已用占比（0~1）。"""
        if self.memory_total <= 0:
            return 0.0
        used = self.memory_total - self.memory_free
        return max(0.0, min(1.0, used / self.memory_total))

    @property
    def memory_used_gb(self) -> float:
        """运行内存已用（GB）。"""
        return (self.memory_total - self.memory_free) / (1024 ** 3) if self.memory_total else 0.0

    @property
    def memory_total_gb(self) -> float:
        """运行内存总量（GB）。"""
        return self.memory_total / (1024 ** 3) if self.memory_total else 0.0


@dataclass
class PerformanceSample:
    """一帧的渲染性能采样。"""

    timestamp: float = 0.0
    frame_time_ms: float = 0.0      # 帧时间（毫秒）
    refresh_hz: float = 0.0         # 采样时刻的刷新率
    gpu_usage: float = 0.0          # GPU 占用（0~1，来自 dumpsys gfxinfo / thermal）
    cpu_usage: float = 0.0          # CPU 占用（0~1）
    asw_active: bool = False        # 是否处于 ASW（异步空间扭曲）状态
    frame_budget_ms: float = 0.0    # 帧预算（目标帧时间）

    @property
    def within_budget(self) -> bool:
        """是否在帧预算内（帧时间 <= 预算）。"""
        if self.frame_budget_ms <= 0 or self.frame_time_ms <= 0:
            return False
        return self.frame_time_ms <= self.frame_budget_ms

    @property
    def budget_headroom_pct(self) -> float:
        """帧预算余量百分比。正数=有余量，负数=超标。"""
        if self.frame_budget_ms <= 0:
            return 0.0
        return (self.frame_budget_ms - self.frame_time_ms) / self.frame_budget_ms * 100.0


@dataclass
class ThermalStatus:
    """热状态汇总。"""

    current_c: float = -1.0        # 当前温度
    threshold_c: float = -1.0      # 节流阈值（如 70°C，Quest 常见阈值）
    throttling: bool = False       # 是否已触发节流
    warning_level: str = "ok"      # ok / warn / critical

    @property
    def ratio(self) -> float:
        """温度相对阈值的比例（0~1.2+），用于可视化进度条。"""
        if self.threshold_c <= 0:
            return 0.0
        return self.current_c / self.threshold_c


@dataclass
class ConnectionInfo:
    """连接诊断信息。"""

    serial: str = ""
    state: str = "disconnected"    # connected / offline / unauthorized / disconnected
    transport: str = ""            # usb / wifi
    adb_path: str = ""             # 定位到的 adb 路径
    error_hint: str = ""           # 连接失败时给用户的提示文案
    signal_strength: Optional[int] = None  # Wi-Fi 信号强度（dBm），仅 Wi-Fi ADB


# 预设档位：稳定 / 性能 / 画质（对应文档"安全模式一键回退"）
@dataclass
class PresetProfile:
    """一个性能/画质预设档位。"""

    name: str                       # 档位名
    description: str                # 说明
    refresh_rate: Optional[int] = None      # 建议刷新率
    texture_size: Optional[str] = None      # 纹理分辨率
    ppd_override: Optional[str] = None      # PPD 覆盖
    fov_tangent: Optional[str] = None       # FOV 切线乘数
    asw_mode: Optional[str] = None          # ASW 模式

    def as_dict(self) -> Dict[str, str]:
        """转为属性写入字典（跳过 None）。"""
        out: Dict[str, str] = {}
        mapping = {
            "refresh_rate": "debug.oculus.refreshRate",
            "texture_size": "debug.oculus.textureSize",
            "ppd_override": "debug.oculus.pixelPerDisplayOverrides",
            "fov_tangent": "debug.oculus.fov_tangent_multiplier",
            "asw_mode": "debug.oculus.asw_mode",
        }
        for field_name, prop_key in mapping.items():
            val = getattr(self, field_name)
            if val is not None:
                out[prop_key] = str(val)
        return out

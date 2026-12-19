"""设备服务层 —— 采集 Quest 3 硬件与系统状态。

通过 AdbService 封装对各系统属性 / dumpsys 的查询，转换为
HardwareSnapshot / PerformanceSample / ThermalStatus 等数据模型。

Quest 3 上电量、温度、刷新率等信息的来源：
- 电量/温度：dumpsys battery 或 /sys/class/power_supply/
- 刷新率：debug.oculus.refreshRate 属性
- 温度：thermals 服务（thermal.dpm）或 /sys/class/thermal/
实际可读性取决于系统版本与权限，这里提供多层回退，读不到时返回安全默认值。
"""

from __future__ import annotations

import re
import time
from typing import Dict, Optional

from core.adb_service import AdbError, AdbService
from core.device_models import (
    ConnectionInfo, HardwareSnapshot, ThermalStatus,
)


class DeviceService:
    """设备状态采集服务。"""

    def __init__(self, adb: AdbService):
        self.adb = adb

    # ------------------------------------------------------------------ 连接

    def get_connection_info(self, devices=None) -> ConnectionInfo:
        """诊断当前 adb 连接状态，返回对用户友好的描述。"""
        info = ConnectionInfo(adb_path="")
        try:
            info.adb_path = self.adb.resolve_adb()
        except AdbError as exc:
            info.state = "disconnected"
            info.error_hint = str(exc)
            return info

        try:
            # 一次枚举同时完成连接诊断和传输方式判断。
            if devices is None:
                devices = self.adb.list_devices()
        except AdbError as exc:
            info.error_hint = str(exc)
            return info
        target = self.adb.serial
        if target:
            devices = [dev for dev in devices if dev.serial == target]
        if not devices:
            info.error_hint = f"未找到设备 {target}" if target else "请连接头显并开启 USB 调试"
        elif len(devices) > 1:
            info.error_hint = "有多个 ADB 连接，请选择目标设备"
        else:
            dev = devices[0]
            info.serial = dev.serial
            info.transport = "wifi" if ":" in dev.serial or "_adb-tls-connect" in dev.serial else "usb"
            if dev.state == "device":
                info.state = "connected"
            else:
                info.error_hint = {
                    "unauthorized": "请在头显内允许 USB 调试",
                    "offline": "设备离线，请重新连接",
                    "sideload": "设备处于侧载模式",
                }.get(dev.state, f"设备状态异常 {dev.state}")
        return info

    def _read_sections(self, commands: Dict[str, str]) -> Dict[str, str]:
        """合并固定的只读指令。独立分段使无权限的字段不影响其他结果。"""
        script = "; ".join(
            f"printf '\\n__QP_{key}__\\n'; ({cmd}) 2>/dev/null"
            for key, cmd in commands.items()
        )
        output = self.adb.shell(script + "; true", timeout=12)
        parts = re.split(r"^__QP_(\w+)__\r?$", output, flags=re.M)
        return dict(zip(parts[1::2], (item.strip() for item in parts[2::2])))

    def get_hardware_snapshot(self) -> HardwareSnapshot:
        """每次快照仅启动一个 adb 进程，温度结果也供仪表盘预警复用。"""
        data = self._read_sections({
            "props": "getprop",
            "battery": "dumpsys battery",
            "thermal": "dumpsys thermalservice",
            "zone": "cat /sys/class/thermal/thermal_zone0/temp",
            "storage": "df -k /storage/emulated",
            "display": "dumpsys display | grep -m 1 renderFrameRate",
            "network": "ip addr show wlan0",
            "wifi": "cmd wifi status",
            "memory": "cat /proc/meminfo",
            "size": "wm size",
            "density": "wm density",
        })
        props = dict(re.findall(r"^\[([^]]+)\]: \[(.*)\]\r?$", data.get("props", ""), re.M))
        snap = HardwareSnapshot(
            model=props.get("ro.product.model", ""),
            android_version=props.get("ro.build.version.release", ""),
            build_incremental=props.get("ro.build.version.incremental", ""),
            serial=props.get("ro.serialno", ""),
            cpu_abi=props.get("ro.product.cpu.abi", ""),
            gpu_renderer=props.get("ro.hardware.gpu") or props.get("ro.gpu.vendor")
                         or props.get("ro.hardware.vulkan", ""),
            temperature=self._temperature(data),
            refresh_rate=self._refresh_rate(data.get("display", ""), props.get("debug.oculus.refreshRate", "")),
        )
        kv = AdbService.parse_key_value(data.get("battery", ""))
        level = kv.get("level", "")
        if level.isdecimal() and 0 <= int(level) <= 100:
            snap.battery_level = int(level)
        snap.battery_status = {"2": "充电中", "3": "放电中", "4": "未充电", "5": "已充满"}.get(kv.get("status"), "")

        for line in data.get("storage", "").splitlines():
            fields = line.split()
            if len(fields) >= 6 and "storage" in fields[-1] and fields[1].isdigit() and fields[3].isdigit():
                snap.storage_total = int(fields[1]) * 1024
                snap.storage_free = int(fields[3]) * 1024
                break

        # 若内存数据不完整，避免把未知可用内存显示为占用 100%。
        mem = dict(re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", data.get("memory", ""), re.M))
        if len(mem) == 2:
            snap.memory_total = int(mem["MemTotal"]) * 1024
            snap.memory_free = int(mem["MemAvailable"]) * 1024
        ip = re.search(r"inet\s+([\d.]+)", data.get("network", ""))
        wifi = re.search(r'Wifi is connected to "([^"]+)"', data.get("wifi", ""))
        size = re.search(r"Physical size:\s*(\d+x\d+)", data.get("size", ""))
        dpi = re.search(r"Physical density:\s*(\d+)", data.get("density", ""))
        snap.ip_address = ip[1] if ip else ""
        snap.wifi_ssid = wifi[1] if wifi else ""
        snap.resolution = size[1] if size else ""
        snap.density = int(dpi[1]) if dpi else 0
        snap.timestamp = time.time()
        self._record(snap.serial, "设备", {"电量 (%)": snap.battery_level if snap.battery_level >= 0 else None,
            "温度 (°C)": snap.temperature if snap.temperature >= 0 else None,
            "可用存储 (GiB)": round(snap.storage_free_gb, 2) if snap.storage_total else None,
            "内存 (%)": round(snap.memory_usage_ratio * 100, 1) if snap.memory_total else None})
        return snap

    def _record(self, serial, kind, values):
        """历史数据库损坏或不可写时，实时采样仍然可用。"""
        import sqlite3
        from services.diagnostics_service import DiagnosticsService
        try:
            DiagnosticsService(self).save(serial, kind, values)
        except (OSError, sqlite3.Error):
            pass

    @staticmethod
    def _temperature(data: Dict[str, str]) -> float:
        """沿用设备可读传感器范围，排除电流、电压等非温度数据。"""
        values = re.findall(r"mValue=(\d+(?:\.\d+)?),\s*mType=(?:3|9),", data.get("thermal", ""))
        temps = [float(v) for v in values if 0 < float(v) < 200]
        if temps:
            return max(temps)
        try:
            zone = float(data.get("zone", ""))
            temp = zone / 1000 if zone > 1000 else zone
            return temp if 0 < temp < 200 else -1
        except ValueError:
            return -1

    @staticmethod
    def _refresh_rate(display: str, fallback: str) -> float:
        """优先使用显示服务读数，缺失时取渲染设置。"""
        match = re.search(r"renderFrameRate[=\s]+(\d+(?:\.\d+)?)", display)
        for value in (match[1] if match else "", fallback):
            try:
                rate = float(value)
                if 0 < rate <= 1000:
                    return rate
            except ValueError:
                continue
        return 0.0

    @staticmethod
    def thermal_status(temperature: float) -> ThermalStatus:
        """阈值只用于高温预警，无法由温度单独判断系统是否已降频。"""
        status = ThermalStatus(current_c=temperature, threshold_c=70.0)
        if temperature < 0:
            status.warning_level = "unknown"
        elif status.ratio >= 1.0:
            status.warning_level = "critical"
        elif status.ratio >= 0.85:
            status.warning_level = "warn"
        return status

    def get_thermal_status(self) -> ThermalStatus:
        """单独请求温度时，复用批量采样的解析逻辑。"""
        try:
            data = self._read_sections({"thermal": "dumpsys thermalservice",
                                        "zone": "cat /sys/class/thermal/thermal_zone0/temp"})
        except AdbError:
            data = {}
        return self.thermal_status(self._temperature(data))

    @staticmethod
    def _cpu_ratio(first: str, second: str) -> Optional[float]:
        """计算 CPU 忙碌时间差，忽略重复计入的 guest 字段。"""
        try:
            a, b = first.split(), second.split()
            if a[0] != "cpu" or b[0] != "cpu" or len(a) != len(b) or len(a) < 6:
                return None
            delta = [int(y) - int(x) for x, y in zip(a[1:9], b[1:9])]
            total = sum(delta)
            if total <= 0 or min(delta) < 0:
                return None
            return 1 - (delta[3] + delta[4]) / total
        except (ValueError, IndexError):
            return None

    @staticmethod
    def _gpu_ratio(raw: str) -> Optional[float]:
        """只接受 KGSL 明确提供的负载值，权限不足时返回未知。"""
        match = re.fullmatch(r"(\d+)\s*%?", raw)
        return int(match[1]) / 100 if match and int(match[1]) <= 100 else None

    def get_performance(self):
        """CPU 差分、GPU、温度和刷新率共用一次 ADB 连接。"""
        data = self._read_sections({
            "cpu1": "head -n 1 /proc/stat",
            "serial": "getprop ro.serialno",
            "clocks": "for f in /sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq; do cat \"$f\" || echo -; done",
            "gpuclock": "cat /sys/class/kgsl/kgsl-3d0/devfreq/cur_freq",
            "power": "cat /sys/class/power_supply/battery/current_now /sys/class/power_supply/battery/voltage_now",
            "gpu": "cat /sys/class/kgsl/kgsl-3d0/gpu_busy_percentage",
            "thermal": "dumpsys thermalservice",
            "zone": "cat /sys/class/thermal/thermal_zone0/temp",
            "display": "dumpsys display | grep -m 1 renderFrameRate",
            "rate": "getprop debug.oculus.refreshRate",
            "cpu2": "sleep 0.3; head -n 1 /proc/stat",
        })
        result = (self._gpu_ratio(data.get("gpu", "")),
                self._cpu_ratio(data.get("cpu1", ""), data.get("cpu2", "")),
                self.thermal_status(self._temperature(data)),
                self._refresh_rate(data.get("display", ""), data.get("rate", "")))
        gpu, cpu, thermal, rate = result
        # 仅当电压、电流同时可读且量级合理时换算瞬时电池侧功率。
        watts = None
        try:
            current, voltage = map(int, data.get("power", "").split())
            if 2000000 <= voltage <= 10000000 and abs(current) <= 20000000:
                watts = round(abs(current * voltage) / 1e12, 3)
        except ValueError:
            pass
        # 内核 CPU 频率以 kHz 返回，KGSL devfreq 频率以 Hz 返回。
        clocks = [str(round(int(x)/1000)) if x.isdigit() and 10000 <= int(x) <= 10000000 else "—"
                  for x in data.get("clocks", "").split()]
        cpu_mhz = " / ".join(clocks) if any(v != "—" for v in clocks) else "—"
        raw = data.get("gpuclock", "")
        gpu_mhz = round(int(raw)/1000000) if raw.isdigit() and 1000000 <= int(raw) <= 5000000000 else None
        self.live_details = (cpu_mhz, gpu_mhz, watts)
        self._record(data.get("serial", ""), "性能", {
            "CPU 各核 (MHz)": cpu_mhz, "GPU (MHz)": gpu_mhz,
            "CPU (%)": round(cpu * 100, 1) if cpu is not None else None,
            "GPU (%)": round(gpu * 100, 1) if gpu is not None else None,
            "电池瞬时功率绝对值 (W)": watts, "参考刷新率 (Hz)": rate or None,
            "温度 (°C)": thermal.current_c if thermal.current_c >= 0 else None})
        return result

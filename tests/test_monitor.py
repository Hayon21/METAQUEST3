"""使用模拟 ADB 确认监控分段解析和连接选择策略。"""

import sys
from pathlib import Path
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "questpanel"))
from core.adb_service import AdbService, DeviceInfo
from services.device_service import DeviceService


class MonitorTests(unittest.TestCase):
    """不连接真实头显的采样测试。"""

    def setUp(self):
        self.adb = AdbService()
        self.adb.resolve_adb = Mock(return_value="mock-adb")
        self.adb.shell = Mock()
        self.device = DeviceService(self.adb)

    def test_single_snapshot(self):
        # 模拟混合的 Android 属性、服务与内核输出，验证各段独立解析。
        self.adb.shell.return_value = """
__QP_props__
[ro.product.model]: [Quest 3]
[ro.product.cpu.abi]: [arm64-v8a]
__QP_battery__
 level: 73
 status: 2
__QP_thermal__
Temperature{mValue=55.18, mType=3, mName=soc-usr, mStatus=0}
__QP_display__
DisplayDeviceInfo renderFrameRate 90.0
__QP_memory__
MemTotal: 8000 kB
MemAvailable: 2000 kB
__QP_storage__
/dev/fuse 4000 3000 1000 75% /storage/emulated
"""
        snap = self.device.get_hardware_snapshot()
        self.adb.shell.assert_called_once()
        self.assertEqual((snap.model, snap.cpu_abi), ("Quest 3", "arm64-v8a"))
        self.assertEqual((snap.battery_level, snap.battery_status), (73, "充电中"))
        self.assertEqual((snap.temperature, snap.refresh_rate), (55.18, 90))
        self.assertEqual((snap.memory_usage_ratio, snap.storage_usage_ratio), (0.75, 0.75))

    def test_missing_and_alerts(self):
        # 无权限不能等同于 0%，高温不能等同于已降频。
        self.adb.shell.return_value = "__QP_zone__\n72000\n__QP_rate__\n120"
        gpu, cpu, thermal, hz = self.device.get_performance()
        self.assertEqual((gpu, cpu, hz), (None, None, 120))
        self.assertEqual(thermal.warning_level, "critical")
        self.assertFalse(thermal.throttling)
        self.assertEqual(self.device._gpu_ratio("0 %"), 0)
        self.assertIsNone(self.device._gpu_ratio("101"))

    def test_cpu_ratio(self):
        # iowait 计入空闲，guest 不应二次计入。
        self.assertAlmostEqual(self.device._cpu_ratio(
            "cpu 1 1 1 1 1 1 1 1 1", "cpu 3 1 1 5 3 2 2 1 9"), 0.4)

    def test_multiple_devices(self):
        self.adb.list_devices = Mock(return_value=[
            DeviceInfo("AA", "offline"), DeviceInfo("192.0.2.1:5555", "device")])
        self.assertEqual(self.device.get_connection_info().state, "disconnected")
        self.adb.list_devices.assert_called_once()
        self.adb.set_serial("192.0.2.1:5555")
        info = self.device.get_connection_info()
        self.assertEqual((info.state, info.transport), ("connected", "wifi"))

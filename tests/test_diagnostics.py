"""模拟诊断，不接触真实头显。"""
import sys
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "questpanel"))
from services.diagnostics_service import DiagnosticsService


class DiagnosticsTests(unittest.TestCase):
    """检查诊断记录脱敏和隔离。"""

    def test_sleep_and_voltage(self):
        # 真实固件会同时给出充电器和电池两种电压，以及零错误标题。
        device = Mock()
        device._read_sections.return_value = dict(serial="fake", awake="mWakefulness=Asleep",
            camera="== Camera error traces (0): ==", battery="  Max charging voltage: 5000000\n  voltage: 4466")
        with TemporaryDirectory() as folder:
            data = DiagnosticsService(device, Path(folder)/"test.sqlite").inspect()[2]
            self.assertEqual(data["头显状态"], "休眠")
            self.assertEqual(data["电压 (mV)"], 4466)
            self.assertEqual(data["相机错误关键词"], "系统记录 0 条")

    def test_private(self):
        device = Mock()
        device._read_sections.return_value = {
            "serial": "privateID", "focus": "mCurrentFocus=Window{u0 test.private/.Main}",
            "input": "Left Touch Controller", "battery": "level: 88\ntemperature: 333"}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite"
            service = DiagnosticsService(device, path)
            serial, package, data = service.inspect()
            self.assertEqual(package, "test.private")
            self.assertEqual(data["电池温度 (°C)"], 33.3)
            self.assertEqual(data["输入设备线索"], "左手柄")
            self.assertEqual(service.history(serial, "诊断")[0][1], data)
            self.assertEqual(service.history("other", "诊断"), [])
            service.profile(serial, package, "均衡")
            self.assertEqual(service.profile(serial, package), "均衡")
            self.assertNotIn(b"private", path.read_bytes())

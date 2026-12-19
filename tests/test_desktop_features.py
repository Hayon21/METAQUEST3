"""工作台参数和用户数据边界回归，使用模拟设备。"""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "questpanel"))
from services.device_service import DeviceService
from services.diagnostics_service import DiagnosticsService
from services.network_service import NetworkService
from services.app_service import AppService


class DesktopFeatures(unittest.TestCase):
    def test_resources(self):
        device = Mock()
        device._read_sections.return_value = {
            "disk": "Videos Size: 4096\nApp Size: 1024\nApp Cache Size: 512\nSystem Size: 8192",
            "rss": "Total RSS by process:\n  1,024K: app.one (pid 123)"}
        disk, rss = DiagnosticsService(device).resources()
        self.assertEqual(sum(disk.values()), 5120)
        self.assertEqual(rss, [("app.one", 1.0)])

    def test_frequency_units(self):
        device = DeviceService(Mock())
        device._read_sections = Mock(return_value={"clocks":"690000 2310000","gpuclock":"285000000",
                                                   "power":"-500000 4200000"})
        device.get_performance()
        self.assertEqual(device.live_details, ("690 / 2310", 285, 2.1))

    def test_ping_variation(self):
        adb = Mock()
        adb.shell.return_value = "time=4 ms\ntime=8 ms\ntime=6 ms\n0% packet loss"
        result = NetworkService(adb).ping("10.0.0.1")
        self.assertEqual((result.avg_ms, result.jitter_ms), (6, 3))
        NetworkService(adb).ping("bad host")
        adb.shell.assert_called_once()

    def test_backup_scope(self):
        adb = Mock()
        adb.shell.return_value = "found"
        service = AppService(adb)
        service.apk_paths = Mock(return_value=["/base.apk"])
        def pull(args, **kwargs):
            if args[1] == "/base.apk":
                Path(args[-1]).write_bytes(b"demo")
            return Mock(ok=True)
        adb.run.side_effect = pull
        with TemporaryDirectory() as path:
            service.backup_apks("demo.app", path, lambda: False)
            self.assertEqual(adb.run.call_count, 1)
            service.backup_apks("demo.app", path, lambda: False, True)
            self.assertEqual(adb.run.call_count, 4)

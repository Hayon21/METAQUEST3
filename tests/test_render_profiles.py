"""离线验证预设边界、部分失败及设备快照。"""

import shlex
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "questpanel"))
from services.render_service import RenderService


class RenderProfileTests(unittest.TestCase):
    """模拟设备属性，绝不调用真实 ADB。"""

    def setUp(self):
        self.device = {"ro.serialno": "demo"}
        self.key = "debug.oculus.refreshRate"
        self.adb = Mock()
        self.adb.getprop.side_effect = lambda key: self.device.get(key, "")
        self.adb.shell.side_effect = self._write
        self.render = RenderService(self.adb)

    def _write(self, command, timeout):
        """模拟 setprop，包括恢复为空字符串的属性。"""
        _, key, value = shlex.split(command)
        self.device[key] = value

    def test_roundtrip(self):
        values = {self.key: "72", "debug.oculus.pixelPerDisplayOverrides": "0"}
        data = self.render.encode_profile("轻负载", values)
        self.assertEqual(self.render.decode_profile(data), ("轻负载", values))
        self.adb.shell.assert_not_called()

    def test_invalid(self):
        for values in [{self.key: "999"}, {"other": "1"}, {"debug.oculus.bitrate": "inf"},
                       {"debug.oculus.bitrate": "501"}, {"debug.oculus.bitrate": "200",
                                                         "debug.oculus.maxBitrate": "100"}]:
            with self.assertRaises(ValueError):
                self.render.apply_values(values)
        self.adb.shell.assert_not_called()

    def test_snapshot(self):
        self.render.apply_values({self.key: "72"})
        self.device["ro.serialno"] = "other"
        with self.assertRaises(ValueError):
            self.render.restore_snapshot()
        self.device["ro.serialno"] = "demo"
        self.render.restore_snapshot()
        self.assertEqual(self.device[self.key], "")
        self.assertFalse(self.render.has_snapshot)

    def test_unverified(self):
        # 回读不一致时停止后续写入，并允许手动恢复。
        self.adb.shell.side_effect = None
        results = self.render.apply_values({self.key: "72", "debug.oculus.textureSize": "1536"})
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].verified)
        self.assertTrue(self.render.has_snapshot)

"""离线验证接收器操作边界、重启结果及日志流退出。"""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "questpanel"))
from services.adb_tools_service import AdbToolsService
from services.log_service import LogStream
from services.system_service import SystemService


class SystemSafetyTests(unittest.TestCase):
    """只使用模拟设备，禁止发出真实命令。"""

    def setUp(self):
        self.adb = Mock()
        self.system = SystemService(self.adb)
        self.adb.shell.return_value = """
Receiver Resolver Table:
    android.intent.action.MAIN:
      abc com.demo/.Other filter 123
    android.intent.action.BOOT_COMPLETED:
      def com.demo/.Boot filter 456
"""

    def test_no_fallback(self):
        # 系统拒绝时，只能尝试指定组件一次。
        self.adb.run.return_value = Mock(ok=False, stderr="SecurityException", stdout="")
        self.assertFalse(self.system.disable_boot_auto_start("com.demo"))
        self.adb.run.assert_called_once_with(
            ["shell", "pm", "disable-user", "--user", "0", "com.demo/.Boot"], timeout=15)
        self.assertFalse(self.system.enable_boot_receiver("com.demo/.Boot")[0])
        self.assertEqual(self.adb.run.call_count, 2)

    def test_ambiguous_receiver(self):
        # 多个候选或只有裸包名时不能修改状态。
        self.adb.shell.return_value += "      abc com.demo/.Boot2 filter 789"
        self.assertFalse(self.system.disable_boot_auto_start("com.demo"))
        self.assertFalse(self.system.disable_boot_receiver("com.demo")[0])
        self.adb.run.assert_not_called()

    def test_restart_error(self):
        # 子进程非零退出也应呈现失败。
        self.adb.run.return_value.ok = False
        self.assertFalse(AdbToolsService(self.adb).restart_device())

    def test_log_reader_error(self):
        # 启动失败必须结束运行状态并留下可见错误。
        stream = LogStream(self.adb, Mock())
        self.adb._build_cmd.return_value = ["mock"]
        with patch("services.log_service.subprocess.Popen", side_effect=OSError("mock")):
            stream.start()
            stream._thread.join(timeout=2)
        self.assertFalse(stream.running)
        self.assertIn("mock", stream.error)

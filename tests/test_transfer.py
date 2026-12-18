"""离线验证传输、异常回收及设备端重命名，不调用真实 adb。"""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "questpanel"))
from core.adb_service import AdbError, AdbService, CommandTimeoutError
from services.app_service import AppService


class TransferTests(unittest.TestCase):
    """使用模拟进程校验超时边界与回调。"""

    def setUp(self):
        self.adb = AdbService()
        self.adb._adb_path = "mock-adb"
        self.adb.shell = Mock(return_value="1")
        self.progress = Mock()
        self.rate = Mock()

    def push(self, process):
        # 杜绝访问设备，只读取当前测试文件的大小。
        with patch("core.adb_service.subprocess.Popen", return_value=process):
            return self.adb.push_with_progress(
                __file__, "/sdcard/test", on_progress=self.progress,
                on_rate=self.rate, timeout=1)

    def test_configured_adb(self):
        """仅构造命令，不启动可执行文件。"""
        with patch.dict(os.environ, {"QUESTPANEL_ADB": sys.executable}):
            self.adb.set_serial("device")
            self.assertEqual(self.adb.serial, "device")
            self.assertEqual(self.adb._build_cmd(["devices"]),
                             [sys.executable, "-s", "device", "devices"])
            with self.assertRaises(AttributeError):
                self.adb.serial = "other"

    def test_timeout(self):
        """无输出时读取管道也必须有时限，超时后回收进程。"""
        process = Mock(returncode=None)
        process.communicate.side_effect = [
            subprocess.TimeoutExpired("mock-adb", 1), (b"", None)]
        with self.assertRaises(CommandTimeoutError):
            self.push(process)
        self.assertLessEqual(process.communicate.call_args_list[0].kwargs["timeout"], 1)
        process.kill.assert_called_once()
        self.assertEqual(process.communicate.call_count, 2)
        self.rate.assert_not_called()
        self.assertNotIn(unittest.mock.call(100), self.progress.call_args_list)

    def test_failure(self):
        """即使 adb 输出中包含 100%，失败也不能报完成。"""
        process = Mock(returncode=1)
        process.communicate.return_value = (b"100% failed", None)
        self.assertFalse(self.push(process).ok)
        self.rate.assert_not_called()
        self.assertNotIn(unittest.mock.call(100), self.progress.call_args_list)

    def test_success(self):
        """成功后只发布一次完成状态，且结束后不再追加较小进度。"""
        process = Mock(returncode=0)
        process.communicate.return_value = (b"done", None)
        self.assertTrue(self.push(process).ok)
        self.progress.assert_called_with(100)
        self.assertEqual(self.progress.call_args_list.count(unittest.mock.call(100)), 1)
        self.rate.assert_called_once()

    def test_rename(self):
        """检查同名拒绝、特殊字符转义、设备错误与结果确认。"""
        service = AppService(self.adb)
        self.adb.shell.return_value = "conflict"
        self.assertFalse(service.rename_remote("/sdcard/x", "a'b")[0])
        cmd = self.adb.shell.call_args.args[0]
        self.assertIn("mv -n ", cmd)
        self.assertIn(self.adb._quote_shell("/storage/emulated/0/a'b"), cmd)
        self.assertIn("[ ! -e ", cmd)
        self.adb.shell.return_value = ""
        self.assertFalse(service.rename_remote("/sdcard/x", "y")[0])
        self.adb.shell.return_value = "renamed"
        self.assertTrue(service.rename_remote("/sdcard/x", "y")[0])
        self.adb.shell.side_effect = AdbError("失败")
        self.assertFalse(service.rename_remote("/sdcard/x", "y")[0])

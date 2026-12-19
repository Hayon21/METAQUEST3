"""离线构造小型 APK 清单及 ZIP，验证冲突、归档和取消逻辑。"""

from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "questpanel"))
from services.app_service import AppService
from services.package_bundle import prepare_bundle


class BundleTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.apk = Path(tmp.name) / "base.apk"
        self.bundle = self.apk.with_suffix(".zip")
        # 生成 UTF-8 字符串池与带 package 属性的根节点。
        pool = b""
        offsets = b""
        for text in (b"manifest", b"package", b"org.demo"):
            offsets += struct.pack("<I", len(pool))
            pool += bytes([len(text)] * 2) + text + b"\0"
        data = struct.pack("<HHIIIIII", 1, 28, 40 + len(pool), 3, 0, 256, 40, 0) + offsets + pool
        data += struct.pack("<HHIIIIIHHHHHH", 258, 16, 56, 0, 0, 0, 0, 20, 20, 1, 0, 0, 0)
        data += struct.pack("<IIIHBBI", 0xffffffff, 1, 2, 8, 0, 3, 2)
        with ZipFile(self.apk, "w") as package:
            package.writestr("AndroidManifest.xml", struct.pack("<HHI", 3, 8, len(data)+8) + data)

    def test_conflict(self):
        """拒绝覆盖时不执行写入命令。"""
        adb = Mock()
        adb.shell.return_value = "package:org.demo"
        with self.assertRaisesRegex(ValueError, "未确认"):
            AppService(adb).install_bundle(self.apk, lambda _: False, lambda: False)
        adb.run.assert_not_called()

    def test_bundle(self):
        """正常包只生成白名单文件，完成时清理临时目录。"""
        with ZipFile(self.bundle, "w") as z:
            z.write(self.apk, "base.apk")
            z.writestr("Android/obb/org.demo/main.1.org.demo.obb", "abc")
        with prepare_bundle(self.bundle) as (pkg, apk, obbs):
            self.assertEqual(pkg, "org.demo")
            self.assertEqual(obbs[0].read_bytes(), b"abc")
        self.assertFalse(apk.exists())

    def test_invalid(self):
        """拒绝越界、错包名、分包混装和取消请求。"""
        for name in ("../bad.obb", "main.1.org.other.obb", "second.apk"):
            with ZipFile(self.bundle, "w") as z:
                z.write(self.apk, "base.apk")
                z.writestr(name, "x")
            with self.assertRaises(ValueError), prepare_bundle(self.bundle):
                self.fail("不应进入安装阶段")
        with self.assertRaises(InterruptedError), prepare_bundle(self.bundle, lambda: True):
            self.fail("已取消")

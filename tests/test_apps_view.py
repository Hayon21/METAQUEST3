"""离线检查拖放安装、媒体快捷入口及筛选结果导出。"""

import csv
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "questpanel"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtWidgets import QApplication, QMessageBox, QFileDialog, QPushButton
    from PySide6.QtCore import QMimeData, QUrl, Qt, QEvent
    from views.apps_view import AppsView
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    raise unittest.SkipTest("当前环境未安装 PySide6") from exc
from services.app_service import AppInfo, AppService


class AppsViewTests(unittest.TestCase):
    """测试时阻止真实线程池启动设备任务。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        ctx = Mock()
        ctx.apps = AppService(Mock())
        with patch.object(AppsView, "_refresh_apps"):
            self.view = AppsView(ctx)
        self.view._pool = Mock()
        self.addCleanup(self.dispose)

    def dispose(self):
        # 离屏测试没有 app.exec()，需在回收 Python 对象前处理 Qt 延迟销毁。
        self.view.close()
        self.view.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_drop(self):
        """混合格式拒绝，取消不安装，确认后仅提交一次。"""
        with TemporaryDirectory() as folder:
            apk = Path(folder) / "测试.APK"
            apk.touch()
            event = Mock()
            event.possibleActions.return_value = Qt.CopyAction
            mime = QMimeData()
            event.mimeData.return_value = mime
            url = QUrl.fromLocalFile(str(apk))
            mime.setUrls([url, QUrl("https://example.org/b.apk")])
            self.view.dropEvent(event)
            event.ignore.assert_called_once()
            mime.setUrls([url])
            with patch.object(QMessageBox, "exec", return_value=QMessageBox.Cancel):
                self.view.dropEvent(event)
            self.view._pool.start.assert_not_called()
            with patch.object(QMessageBox, "exec", return_value=QMessageBox.Ok):
                self.view.dropEvent(event)
                self.view.dropEvent(event)
            self.view._pool.start.assert_called_once()
            task = self.view._pool.start.call_args.args[0]
            self.assertEqual([Path(p) for p in task._args[1]], [apk])

    def test_export(self):
        """仅导出匹配的行并保护公式前缀。"""
        self.view._on_apps_loaded([AppInfo("org.first"), AppInfo("org.second", "=中文,名称")])
        self.view.filter_edit.setText("中文")
        self.view.app_list.setCurrentRow(0)
        self.assertEqual(self.view._selected_pkg(), "org.second")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "清单.csv"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                self.view._export_apps()
            with path.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.reader(stream))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1][:2], ["org.second", "'=中文,名称"])

    def test_shortcuts(self):
        """确认按钮回调分别绑定到对应的目录。"""
        for button in self.view.findChildren(QPushButton):
            if button.text() in ("截图", "录像"):
                button.click()
                expected = "Movies" if button.text() == "录像" else "Pictures"
                self.assertEqual(self.view._device_dir, "/storage/emulated/0/" + expected)
        self.assertEqual(self.view._pool.start.call_count, 2)

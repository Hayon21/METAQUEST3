"""模拟两眼颜色不同的画面，验证预览及停止后的隐私清理。"""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "questpanel"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtGui import QPixmap, QColor, QPainter
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    from views.main_window import MainWindow
    from views.mirror_view import MirrorView
except ModuleNotFoundError as exc:
    if exc.name == "PySide6":
        raise unittest.SkipTest("需要 Qt 运行环境") from exc
    raise


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_crop_and_stop(self):
        # 仅内存生成测试图，不访问设备或文件。
        view = MirrorView(Mock())
        view.frame = QPixmap(100, 20)
        view.frame.fill(QColor("red"))
        painter = QPainter(view.frame)
        painter.fillRect(50, 0, 50, 20, QColor("blue"))
        painter.end()
        for index, color in [(1, "red"), (2, "blue")]:
            view.crop.setCurrentIndex(index)
            self.assertEqual(view._image().width(), 50)
            self.assertEqual(view._image().toImage().pixelColor(0, 0), QColor(color))
        view.timer.start()
        view.shutdown()
        self.assertFalse(view.timer.isActive())
        self.assertTrue(view.frame.isNull())
        self.assertFalse(view.save.isEnabled())
        view.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_shortcut(self):
        # 不启动实际轮询，验证仪表盘到投屏页的信号连接。
        with patch.object(MainWindow, "_start_connection_timer"):
            win = MainWindow()
            win._conn_timer = Mock()
            win._pages[0].shortcut.emit("mirror")
            self.assertIsInstance(win.stack.currentWidget().widget(), MirrorView)
            win.close()
            # 先释放视图和全局外观信号连接，再退出测试进程。
            win.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

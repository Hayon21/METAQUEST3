"""QuestPanel 应用入口。

启动 PySide6 应用，创建主窗口并运行事件循环。

用法：
    python main.py
"""

from __future__ import annotations

import sys

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication

from views.main_window import MainWindow


def main() -> int:
    """应用主函数。"""
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    # 退出前保留信号源，等待正在执行的任务结束。
    app.aboutToQuit.connect(lambda: QThreadPool.globalInstance().waitForDone())
    app.setApplicationName("QuestPanel")
    app.setOrganizationName("QuestPanel")

    win = MainWindow()
    if "--self-check" in sys.argv:
        # 自检只构造窗口，不显示或修改设备。
        win.close()
        QThreadPool.globalInstance().waitForDone()
        print("QuestPanel OK", win.stack.count())
        return 0
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

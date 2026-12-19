"""QuestPanel 应用入口。

启动 PySide6 应用，创建主窗口并运行事件循环。

用法：
    python main.py
"""

from __future__ import annotations

import sys
import logging
import os
from pathlib import Path
from logging.handlers import RotatingFileHandler

from PySide6.QtCore import QThreadPool, QEvent
from PySide6.QtWidgets import QApplication

from views.main_window import MainWindow


def main() -> int:
    """应用主函数。"""
    # 仅记录异常类型及源码位置，避免在日志中保存设备输出、配对码或文件名参数。
    log_root = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "QuestPanel"
    try:
        log_root.mkdir(exist_ok=True, parents=True)
        handler = RotatingFileHandler(log_root / "errors.log", maxBytes=512000, backupCount=3,
                                      encoding="utf-8", delay=True)
        logging.basicConfig(handlers=[handler], format="%(asctime)s %(message)s")
        def report(kind, value, tb):
            import traceback
            frames = [(Path(frame.filename).name, frame.lineno) for frame in traceback.extract_tb(tb)]
            logging.error("%s %s", kind.__name__, frames)
            if sys.stderr:
                sys.__excepthook__(kind, value, tb)
        sys.excepthook = report
    except OSError:
        pass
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
        status = 0
    else:
        win.show()
        status = app.exec()
    # 主窗口持有后台服务、定时器及 Qt 全局信号。在解释器销毁绑定前先释放控件。
    win.deleteLater()
    app.sendPostedEvents(None, QEvent.DeferredDelete)
    return status


if __name__ == "__main__":
    sys.exit(main())

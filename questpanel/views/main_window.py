"""主窗口 —— QuestPanel 外壳。

布局：左侧导航（设备仪表盘 / 显示渲染 / 性能策略 / 应用文件 / 日志诊断），
右侧内容区切换对应页面。顶部为连接状态栏，展示设备连接状态与 adb 路径。

通过 AppContext 把各服务层实例注入 UI，便于测试与解耦。
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Optional

from PySide6.QtGui import QPalette, QColor
from PySide6.QtCore import Qt, QProcess, QTimer, QThreadPool, QObject, Signal, Slot
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QFrame, QScrollArea, QLabel, QListWidget, QListWidgetItem, QMainWindow,
    QInputDialog, QPushButton, QMessageBox, QStackedWidget, QVBoxLayout, QWidget,
)

from core.adb_service import AdbService
from core.device_models import ConnectionInfo
from services.device_service import DeviceService
from services.render_service import RenderService
from services.app_service import AppService
from services.log_service import LogService, PerfettoService
from services.network_service import NetworkService
from services.system_service import SystemService
from services.adb_tools_service import AdbToolsService

from pathlib import Path
from views.mirror_view import MirrorView
from views.dashboard_view import DashboardView
from views.render_view import RenderView
from views.performance_view import PerformanceView
from views.apps_view import AppsView
from views.logs_view import LogsView
from views.network_view import NetworkView
from views.system_view import SystemView
from views.adb_tools_view import AdbToolsView
from services.task_service import TaskService
from views.media_view import MediaView
from views.diagnostics_view import DiagnosticsView
from views.workspace_view import PreferencesView, TaskView


class AppContext:
    """共享服务容器：把 adb 及各大服务统一持有，注入各页面。"""

    def __init__(self):
        # 单个窗口始终使用同一目标，避免尚未完成的操作被转向其他设备。
        parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
        parser.add_argument("--serial")
        args, _ = parser.parse_known_args()
        self.adb = AdbService(serial=args.serial or os.environ.get("ANDROID_SERIAL"))
        self.device = DeviceService(self.adb)
        self.render = RenderService(self.adb)
        self.apps = AppService(self.adb)
        self.logs = LogService(self.adb)
        self.perfetto = PerfettoService(self.adb)
        self.network = NetworkService(self.adb)
        self.system = SystemService(self.adb)
        self.tools = AdbToolsService(self.adb)
        self.tasks = TaskService()


class _ConnectionSignals(QObject):
    """连接探测结果通过信号回到主线程。"""

    ready = Signal(object)


class MainWindow(QMainWindow):
    """应用主窗口。"""

    NAV_ITEMS = [
        ("设备仪表盘", DashboardView),
        ("投屏与采集", MirrorView),
        ("网络与开发者", NetworkView),
        ("显示与渲染", RenderView),
        ("性能与功耗", PerformanceView),
        ("应用与文件", AppsView),
        ("日志与诊断", LogsView),
        ("系统状态与救援", SystemView),
        ("ADB 工具箱", AdbToolsView),
        ("影音库与共享", MediaView),
        ("诊断与历史", DiagnosticsView),
        ("任务中心", TaskView),
        ("设置与更新", PreferencesView),
    ]

    def __init__(self, ctx: Optional[AppContext] = None):
        super().__init__()
        self.ctx = ctx or AppContext()
        self.setWindowTitle("QuestPanel — Quest 3 配置面板")
        self.resize(1260, 820)
        # 样式以源码位置为基准，兼容从其他工作目录启动。
        # 原生滚动视口和弹窗使用调色板，避免浅色背景与浅色字叠加。
        palette = self.palette()
        for role, color in [(QPalette.Window, "#0b1120"), (QPalette.WindowText, "#e6edf7"),
                            (QPalette.Base, "#101b2c"), (QPalette.Text, "#e6edf7"),
                            (QPalette.Button, "#20334d"), (QPalette.ButtonText, "#e6edf7"),
                            (QPalette.Highlight, "#205858"), (QPalette.HighlightedText, "#ffffff")]:
            palette.setColor(role, QColor(color))
        QApplication.setPalette(palette)
        self.setStyleSheet((Path(__file__).parents[1] / "resources/console.qss").read_text(encoding="utf-8"))
        self._night = palette
        self._base_style = self.styleSheet()
        self._build_ui()
        self.settings_page = self._pages[-1]
        self.settings_page.changed.connect(self._preferences)
        self.ctx.tasks.completed.connect(self._notice)
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(self.toast.hide)
        self._preferences()
        QApplication.styleHints().colorSchemeChanged.connect(self._preferences)
        self._start_connection_timer()

    # ------------------------------------------------------------------ UI 构建

    def _build_ui(self) -> None:
        """搭建主界面骨架。"""
        central = QWidget()
        central.setObjectName("base")
        root = QHBoxLayout(central)
        root.setSpacing(0)
        root.setContentsMargins(0, 0, 0, 0)

        # 左侧导航
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(196)
        column = QVBoxLayout(rail)
        column.setContentsMargins(14, 24, 14, 20)
        brand = QLabel("  QuestPanel")
        brand.setObjectName("brand")
        column.addWidget(brand)
        caption = self.caption = QLabel("    HORIZON   /   工作台")
        caption.setObjectName("muted")
        column.addWidget(caption)
        column.addSpacing(10)
        for name, _cls in self.NAV_ITEMS:
            item = QListWidgetItem(f"{self.nav.count()+1:02}    {name}")
            self.nav.addItem(item)
        self.nav.currentRowChanged.connect(self._on_nav_changed)
        column.addWidget(self.nav, 1)
        hint = QLabel("   USB    /    Wi-Fi ADB")
        hint.setObjectName("muted")
        column.addWidget(hint)
        root.addWidget(rail)

        # 右侧内容区（垂直：状态栏 + 页面栈）
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)

        self.status_bar_widget = self._build_status_bar()
        right.addWidget(self.status_bar_widget)

        self.stack = QStackedWidget()
        self._pages: list = []
        for name, cls in self.NAV_ITEMS:
            page = cls(self.ctx)
            self._pages.append(page)
            # 小屏仍可通过滚动访问完整表单。
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            page.setAutoFillBackground(False)
            self.stack.addWidget(scroll)
        right.addWidget(self.stack, stretch=1)

        root.addLayout(right, stretch=1)
        self.setCentralWidget(central)
        self.nav.setCurrentRow(0)
        self._pages[0].shortcut.connect(self._open_shortcut)

    def _preferences(self, *_):
        """主题、导航与快捷方式的变化即时生效。"""
        store = self.settings_page.store
        light = store.value("theme") == "浅色" or (
            store.value("theme") == "跟随系统" and QApplication.styleHints().colorScheme() == Qt.ColorScheme.Light)
        palette = QPalette(self._night)
        if light:
            for role, color in [(QPalette.Window, "#edf3fb"), (QPalette.Base, "#ffffff"),
                                (QPalette.WindowText, "#182a40"), (QPalette.Text, "#182a40"),
                                (QPalette.Button, "#d9e6f5"), (QPalette.ButtonText, "#132339")]:
                palette.setColor(role, QColor(color))
        QApplication.setPalette(palette)
        self.setStyleSheet(self._base_style + ("""
            QMainWindow, QWidget#base, QScrollArea, QStackedWidget {background:#edf3fb;}
            QGroupBox,QTableWidget,QListWidget,QPlainTextEdit,QTextEdit,QLineEdit,QComboBox,QSpinBox {
                background:white;color:#182a40;border-color:#bccce0;}
            QLabel,QGroupBox,QCheckBox,QRadioButton {color:#233e5d;}
            QFrame#rail QLabel,QWidget#top QLabel,QFrame#PanelCard QLabel {color:#dbe8ff;}
            QPushButton {color:#142e47;background:#dae9f8;border-color:#b4c9df;}
            QPushButton:hover {background:#bceae3;}
            QPushButton:disabled {color:#7c8899;background:#e0e7ed;}
            QTabBar::tab {background:#d6e5f6;color:#254765;}
            QTabBar::tab:selected {color:#125d54;}
            """ if light else ""))
        english = store.value("language","").startswith("English")
        labels = ["Overview","Mirror","Network","Rendering","Performance","Apps & files",
                  "Logs","Recovery","ADB tools","Media","Diagnostics","Tasks","Settings"]
        for i, (name, _) in enumerate(self.NAV_ITEMS):
            self.nav.item(i).setText(f"{i+1:02}   {labels[i] if english else name}")
        self.device_btn.setText("Devices" if english else "选择设备")
        self.jobs_btn.setText("Tasks" if english else "任务中心")
        self.caption.setText("    HORIZON   /   DESKTOP" if english else "    HORIZON   /   工作台")
        self._english = english
        self.setWindowTitle("QuestPanel — Quest 3 Desktop" if english else "QuestPanel — Quest 3 配置面板")
        row = getattr(self._pages[0], "action_row", None)
        if row is not None:
            # 使用原文作为布局键，切换语言不改变顺序和用户偏好。
            names = {"安装 APK":"Install APK","投屏预览":"Preview","文件管理":"Files",
                     "画质预设":"Profiles","无线连接":"Wireless"}
            buttons = {}
            for i in range(row.count()):
                widget = row.itemAt(i).widget()
                key = widget.property("shortcutName") or widget.text()
                widget.setProperty("shortcutName", key)
                widget.setText(names.get(key,key) if english else key)
                buttons[key] = widget
            order = store.value("order",list(buttons),list)
            for name in order:
                if name in buttons:
                    btn = buttons[name]
                    row.removeWidget(btn)
                    row.addWidget(btn,1)
                    btn.setVisible(name not in store.value("hidden",[],list))

    @Slot(str, bool)
    def _notice(self, name, ok):
        if self.settings_page.notify.isChecked():
            self.toast.setText(("完成  " if ok else "未完成  ") + name[:22])
            self.toast.show()
            self._notice_timer.start(5500)

    def _open_shortcut(self, target):
        # 通过页面类型定位，调整导航顺序时不需要重排快捷入口。
        page_type = {"mirror": MirrorView, "apps": AppsView, "install": AppsView,
                     "network": NetworkView, "render": RenderView}[target]
        index = next(i for i, page in enumerate(self._pages) if isinstance(page, page_type))
        self.nav.setCurrentRow(index)
        if target == "install":
            self._pages[index].install_btn.click()

    def _build_status_bar(self) -> QWidget:
        """顶部连接状态栏。"""
        bar = QWidget()
        bar.setObjectName("top")
        bar.setFixedHeight(56)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(10, 6, 10, 6)
        self.conn_dot = QLabel("●")
        self.conn_dot.setStyleSheet("color: #fc997c; font-size: 16px;")
        self.conn_label = QLabel("未连接")
        self.conn_serial = QLabel("")
        self.conn_serial.setStyleSheet("color: #a7bbd5;")
        self.adb_path_label = QLabel("")
        self.adb_path_label.setStyleSheet("color: #999; font-size: 11px;")
        lay.addWidget(self.conn_dot)
        lay.addWidget(self.conn_label)
        lay.addWidget(self.conn_serial)
        lay.addStretch(1)
        self.toast = QLabel()
        self.toast.setTextFormat(Qt.PlainText)
        self.toast.hide()
        lay.addWidget(self.toast)
        self.adb_path_label.setMaximumWidth(240)
        lay.addWidget(self.adb_path_label)
        self._targets = []
        self.device_btn = QPushButton("选择设备")
        self.jobs_btn = QPushButton("任务中心")
        self.jobs_btn.clicked.connect(lambda: self.nav.setCurrentRow(len(self._pages)-2))
        lay.addWidget(self.jobs_btn)
        self.device_btn.setEnabled(False)
        self.device_btn.clicked.connect(self._select_device)
        lay.addWidget(self.device_btn)
        return bar

    # ------------------------------------------------------------------ 导航

    def _on_nav_changed(self, row: int) -> None:
        """切换页面，并通知页面可见（用于刷新数据）。"""
        if 0 <= row < len(self._pages):
            self.stack.setCurrentIndex(row)
            self._pages[row].on_shown()

    # ------------------------------------------------------------------ 连接监控

    def _select_device(self) -> None:
        """独立进程绑定序列号，原窗口已有的监控和任务保持原目标。"""
        targets = list(self._targets)
        labels = [f"{dev.model or 'Android'}  ·  {dev.serial}" for dev in targets]
        if not labels:
            return
        choice, ok = QInputDialog.getItem(
            self, "选择设备", "在新窗口中打开指定设备，当前窗口保持不变", labels, 0, False)
        if not ok:
            return
        serial = targets[labels.index(choice)].serial
        args = [] if getattr(sys, "frozen", False) else [os.path.abspath(sys.argv[0])]
        result = QProcess.startDetached(sys.executable, args + [f"--serial={serial}"])
        # PySide6 不同版本可能同时返回进程号。
        started = result[0] if isinstance(result, tuple) else result
        if not started:
            QMessageBox.warning(self, "启动失败", "无法打开设备窗口，请检查运行环境。")

    def _start_connection_timer(self) -> None:
        """周期性刷新连接状态（每 3 秒）。"""
        self._conn_busy = False
        self._conn_signals = _ConnectionSignals()
        self._conn_signals.ready.connect(self._show_connection)
        self._conn_timer = QTimer(self)
        self._conn_timer.timeout.connect(self._refresh_connection)
        self._conn_timer.start(3000)
        self._refresh_connection()

    def _refresh_connection(self) -> None:
        """更新顶部连接状态栏。"""
        if self._conn_busy:
            return
        self._conn_busy = True
        device, signals = self.ctx.device, self._conn_signals

        def probe():
            # 探测任务只访问服务对象，不跨线程读写界面。
            try:
                targets = device.adb.list_devices()
                info = device.get_connection_info(targets)
            except Exception as exc:
                targets = []
                info = ConnectionInfo(error_hint=str(exc))
            signals.ready.emit((info, targets))

        QThreadPool.globalInstance().start(probe)

    @Slot(object)
    def _show_connection(self, result) -> None:
        """断开时降低探测频率，避免长时间占用工作线程。"""
        self._conn_busy = False
        if not self._conn_timer.isActive():
            return
        info, targets = result
        self._targets = [dev for dev in targets if dev.state == "device"]
        # 自检、未授权或离线 USB 状态下不发起额外连接。
        if "--self-check" not in sys.argv and not any(d.state == "unauthorized" for d in targets):
            self._pages[2].wireless.reconnect(self._targets)
        self.device_btn.setEnabled(bool(self._targets))
        interval = 3000 if info.state == "connected" else 6000
        if self._conn_timer.interval() != interval:
            self._conn_timer.setInterval(interval)
        if info.state == "connected":
            self.conn_dot.setStyleSheet("color: #39dfbc; font-size: 16px;")
            self.conn_label.setText("Connected" if self._english else "已连接")
            self.conn_serial.setText(f"{info.serial} · {info.transport}")
            self.adb_path_label.setText(f"adb: {os.path.basename(info.adb_path)}")
            self.adb_path_label.setToolTip(info.adb_path)
        else:
            self.conn_dot.setStyleSheet("color: #fc997c; font-size: 16px;")
            self.conn_label.setText("Offline" if self._english else "未连接")
            self.conn_serial.setText(info.error_hint)
            self.adb_path_label.setText("")

    # ------------------------------------------------------------------ 关闭

    def closeEvent(self, event) -> None:
        """关闭时停止后台流（logcat 等）。"""
        self._conn_timer.stop()
        for page in self._pages:
            stop = getattr(page, "shutdown", None)
            if callable(stop):
                try:
                    stop()
                except Exception:
                    pass
        super().closeEvent(event)

"""头显概览。每五秒采样一次，页面隐藏时暂停。"""

from __future__ import annotations

import time
from html import escape
from PySide6.QtCore import QObject, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget,
)

from core.device_models import HardwareSnapshot


class _SampleSignals(QObject):
    """采样失败时也发信号，保证下一轮可以继续。"""

    ready = Signal(object)


class PanelCard(QFrame):
    """深色信息卡，样式仅作用于外框，避免嵌套控件重复绘制描边。"""

    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("PanelCard")
        self.setStyleSheet("""
            QFrame#PanelCard { background: #131f32; border: 1px solid #263850; border-radius: 14px; }
            QFrame#PanelCard QLabel { background: transparent; border: none; }
        """)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(18, 16, 18, 16)
        self.body.setSpacing(10)
        self.caption = QLabel(title)
        self.caption.setStyleSheet("color: #a8bbd3; font-size: 14px; font-weight: 600;")
        self.body.addWidget(self.caption)


class Sparkline(QWidget):
    """最近 30 个样本的相对变化，空值处断开。"""
    def __init__(self, color):
        super().__init__()
        self.vals = []
        self.color = color
        self.setFixedHeight(19)
        self.setToolTip("最近 30 次采样 · 纵轴根据数据调整")

    def paintEvent(self, event):
        from PySide6.QtGui import QPainter, QColor, QPen
        values = [v for v in self.vals if v is not None]
        if not values:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(self.color), 1.6))
        low, high = min(values), max(values)
        previous = None
        for idx, val in enumerate(self.vals):
            if val is None:
                previous = None
                continue
            x = int(idx * (self.width() - 2) / max(1, len(self.vals) - 1))
            y = 9 if high == low else 16 - round((val - low) * 13 / (high - low))
            if previous:
                painter.drawLine(*previous, x, y)
            previous = (x, y)
        painter.end()


class HeadsetIcon(QWidget):
    """绘制简化的头显轮廓和三个前置传感器开孔。"""
    def __init__(self):
        super().__init__()
        self.setFixedSize(78, 40)

    def paintEvent(self, event):
        from PySide6.QtGui import QPainter, QColor, QPen
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor("#39dfbc"), 2))
        painter.setBrush(QColor("#173645"))
        painter.drawRoundedRect(2, 9, 73, 20, 5, 5)
        painter.drawRoundedRect(8, 3, 61, 33, 13, 13)
        painter.setBrush(QColor("#0b1120"))
        for x in (20, 36, 52):
            painter.drawRoundedRect(x, 11, 5, 17, 2, 2)
        painter.end()


class MetricCard(PanelCard):
    """同尺寸重点指标卡。空读数不显示虚假的零值。"""

    def __init__(self, title, accent):
        super().__init__(title)
        self.accent = accent
        self.value = QLabel("—")
        self.detail = QLabel("等待读取")
        self.detail.setStyleSheet("color: #a8bbd3; font-size: 12px;")
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(5)
        self.bar.setRange(0, 100)
        self.body.addWidget(self.value)
        self.trend = Sparkline(accent)
        self.body.addWidget(self.trend)
        self.body.addWidget(self.bar)
        self.body.addWidget(self.detail)
        self.update_metric(None, "", "")

    def update_metric(self, ratio, value, detail, warning=False):
        """不同颜色分别标识指标类别，高负载时统一显示琥珀色。"""
        color = "#ffc16b" if warning else self.accent
        self.trend.vals = (self.trend.vals + [ratio])[-30:]
        self.trend.update()
        self.value.setStyleSheet(f"font-size: 26px; font-weight: 600; color: {color};")
        self.bar.setStyleSheet(
            "QProgressBar { background: #273a51; border: none; border-radius: 2px; }"
            f"QProgressBar::chunk {{ background: {color}; border-radius: 2px; }}")
        self.value.setText(value if ratio is not None else "—")
        self.detail.setText(detail if ratio is not None else "暂无读数")
        if ratio is None:
            self.bar.reset()
        else:
            self.bar.setValue(min(100, max(0, round(ratio * 100))))


class DashboardView(QWidget):
    """仪表盘页面。"""

    shortcut = Signal(str)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self._pool = QThreadPool.globalInstance()
        self._busy = False
        self._signals = _SampleSignals()
        self._signals.ready.connect(self._on_sampled)
        self._build_ui()
        self._start_timer()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(16)
        header = QHBoxLayout()
        title = QLabel("设备概览")
        header.addWidget(HeadsetIcon())
        title.setStyleSheet("font-size: 23px; font-weight: 600;")
        header.addWidget(title)
        header.addStretch()
        self.conn_label = QLabel("正在读取头显数据…")
        self.conn_label.setStyleSheet("color: #a8bbd3;")
        header.addWidget(self.conn_label)
        refresh = QPushButton("立即刷新")
        refresh.clicked.connect(self._sample)
        header.addWidget(refresh)
        layout.addLayout(header)

        # 首行突出电量、高温预警、内存和剩余空间。
        metrics = QHBoxLayout()
        metrics.setSpacing(12)
        self.battery = MetricCard("电池电量", "#39dfbc")
        self.temperature = MetricCard("参考温度", "#ffb37b")
        self.memory = MetricCard("内存占用", "#85baff")
        self.storage = MetricCard("存储占用", "#bea5ff")
        for card in (self.battery, self.temperature, self.memory, self.storage):
            metrics.addWidget(card, 1)
        layout.addLayout(metrics)

        # 单行数据支持选择复制，长构建号与网络名不撑宽主窗口。
        self.values = {}
        grid = QGridLayout()
        grid.setSpacing(12)
        for i, (section, fields) in enumerate((
                ("系统信息", ("设备型号", "Android 版本", "系统构建号")),
                ("显示参数", ("物理分辨率", "参考刷新率", "每帧预算")),
                ("无线网络", ("无线网络名称", "IPv4 地址")),
                ("处理器", ("CPU 架构", "GPU 标识")))):
            card = PanelCard(section)
            card.caption.setStyleSheet("color: #e6edf7; font-size: 16px; font-weight: 600;")
            for key in fields:
                row = QHBoxLayout()
                label = QLabel(key)
                label.setStyleSheet("color: #94aac5;")
                row.addWidget(label)
                value = QLabel("—")
                value.setTextFormat(Qt.PlainText)
                value.setTextInteractionFlags(Qt.TextSelectableByMouse)
                value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                value.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                value.setStyleSheet("color: #e6edf7; font-weight: 500;")
                row.addWidget(value, 1)
                self.values[key] = value
                card.body.addLayout(row)
            grid.addWidget(card, i // 2, i % 2)
            grid.setColumnStretch(i % 2, 1)
        layout.addLayout(grid)
        self.hint = QLabel("连接头显并允许 USB 调试后，设备信息会自动更新。")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color: #a8bbd3;")
        layout.addWidget(self.hint)
        # 快捷按钮只导航或打开文件选择器，不会自动执行安装。
        actions = PanelCard("快捷操作")
        row = QHBoxLayout()
        self.action_row = row
        for key, text in [("install", "安装 APK"), ("mirror", "投屏预览"), ("apps", "文件管理"),
                          ("render", "画质预设"), ("network", "无线连接")]:
            button = QPushButton(text)
            if key == "install":
                button.setObjectName("primary")
            button.clicked.connect(lambda _, k=key: self.shortcut.emit(k))
            row.addWidget(button, 1)
        actions.body.addLayout(row)
        layout.addWidget(actions)
        layout.addStretch()

    def _start_timer(self) -> None:
        """仅在页面显示期间触发采样。"""
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self._sample)

    def _sample(self) -> None:
        """上一轮耗时超出周期时跳过，不在全局线程池排队。"""
        if self._busy or not self.isVisible():
            return
        self._busy = True
        device, signals = self.ctx.device, self._signals

        def collect():
            # 在线程池内完成所有 ADB 调用。
            try:
                result = device.get_hardware_snapshot()
            except Exception:
                result = None
            signals.ready.emit(result)

        self._pool.start(collect)

    @Slot(object)
    def _on_sampled(self, result) -> None:
        """只在主线程刷新当前可见的页面。"""
        self._busy = False
        if not self._timer.isActive():
            return
        if result is None:
            self.conn_label.setText("未能读取设备数据，请检查连接和授权")
            result = HardwareSnapshot()
        else:
            self.conn_label.setText(time.strftime("上次采样 %H:%M:%S", time.localtime(result.timestamp)))
        self.hint.setText(
            "每 5 秒自动刷新。温度为传感器参考值，每帧预算按刷新率计算。"
            if result.timestamp else "请连接头显，在头显内允许 USB 调试。使用无线连接时，请先在网络页面配对。")
        self._on_hardware(result)
        if result.storage_total:
            self.hint.setText(f"存储分布　已用 {result.storage_total_gb - result.storage_free_gb:.1f} GiB"
                              f"　可用 {result.storage_free_gb:.1f} GiB　·　指标趋势显示最近 30 次采样")

    def _on_hardware(self, snap: HardwareSnapshot) -> None:
        """分别处理缺失字段，避免把读数缺失误报为零或设备未连接。"""
        power = snap.battery_level
        self.battery.update_metric(power / 100 if power >= 0 else None, f"{power}%",
                                   snap.battery_status or "状态未知", 0 <= power < 20)
        thermal = self.ctx.device.thermal_status(snap.temperature)
        warning = thermal.warning_level in ("warn", "critical")
        self.temperature.update_metric(
            thermal.ratio if thermal.current_c >= 0 else None, f"{thermal.current_c:.1f} °C",
            f"预警参考 {thermal.threshold_c:g} °C", warning)
        self.memory.update_metric(
            snap.memory_usage_ratio if snap.memory_total else None,
            f"{snap.memory_usage_ratio:.0%}",
            f"{snap.memory_used_gb:.1f} / {snap.memory_total_gb:.1f} GiB",
            snap.memory_usage_ratio >= .9)
        self.storage.update_metric(
            snap.storage_usage_ratio if snap.storage_total else None,
            f"{snap.storage_usage_ratio:.0%}", f"可用 {snap.storage_free_gb:.1f} GiB",
            snap.storage_usage_ratio >= .9)
        self.storage.setToolTip(f"总容量 {snap.storage_total_gb:.1f} GiB" if snap.storage_total else "")
        hz = snap.refresh_rate
        for key, data in {
            "设备型号": snap.model, "Android 版本": snap.android_version,
            "系统构建号": snap.build_incremental,
            "物理分辨率": snap.resolution + (f" · {snap.density} dpi" if snap.density else ""),
            "参考刷新率": f"{hz:g} Hz" if hz else "",
            "每帧预算": f"{1000 / hz:.2f} ms" if hz else "",
            "无线网络名称": snap.wifi_ssid, "IPv4 地址": snap.ip_address,
            "CPU 架构": snap.cpu_abi, "GPU 标识": snap.gpu_renderer,
        }.items():
            self.values[key].setText(data or "—")
            self.values[key].setToolTip(f"<pre>{escape(data)}</pre>" if data else "")

    def on_shown(self) -> None:
        """由 Qt 显示事件统一启动，避免导航切换时重复派发。"""

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._timer.start()
        self._sample()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def shutdown(self) -> None:
        """停止定时采样。"""
        self._timer.stop()

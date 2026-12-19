"""性能与功耗策略页面（Performance & Power）。

关键功能（对应设计文档"稳定性"思路）：
- 帧预算监控：根据参考刷新率计算预算
- 温度预警：温度接近阈值时提醒，建议降刷新率/分辨率
- 安全模式一键回退：稳定/性能/画质档位 + 一键恢复默认
"""

from __future__ import annotations


import csv
import time
from collections import deque
from datetime import datetime

from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtCore import Qt, QPointF, QObject, QThreadPool, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QVBoxLayout, QWidget,
)



from views.dashboard_view import PanelCard


# ---------------------------------------------------------------- 后台采样

class _SampleSignals(QObject):
    """采样失败时也发信号，保证下一轮可以继续。"""

    ready = Signal(object)


class HistoryChart(QWidget):
    """最近两分钟 CPU/GPU 负载。缺失数据和长时间暂停形成断点。"""

    COLORS = ("#39dfbc", "#85baff")

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(142)
        self.history = deque(maxlen=1800)
        self.setAccessibleName("近两分钟 CPU 和 GPU 占用率")

    def paintEvent(self, event):
        # 以采样完成的单调时间定位，避免定时器抖动扭曲横轴。
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            left, top = 48, 12
            width, height = self.width() - 60, self.height() - 44
            for percent in (0, 25, 50, 75, 100):
                y = top + round(height * (1 - percent / 100))
                painter.setPen(QColor("#324560"))
                painter.drawLine(left, y, left + width, y)
                painter.setPen(QColor("#9aafc8"))
                painter.drawText(0, y + 5, f"{percent}%")
            for index, caption in enumerate(("2 分钟前", "90 秒前", "60 秒前", "30 秒前", "最新")):
                x = left + round(width * index / 4)
                painter.drawText(x - 33, top + height + 5, 66, 24, Qt.AlignCenter, caption)
            latest = self.history[-1][0] if self.history else 0
            has_points = False
            for column, color in enumerate(self.COLORS, start=2):
                prev = None
                painter.setPen(QPen(QColor(color), 2.2))
                for row in reversed(self.history):
                    age = latest - row[0]
                    if age > 120:
                        break
                    value = row[column]
                    if value is None:
                        prev = None
                        continue
                    point = QPointF(left + width * (1 - age / 120), top + height * (1 - value / 100))
                    if prev is not None and age - prev[0] < 5:
                        painter.drawLine(prev[1], point)
                    else:
                        painter.drawEllipse(point, 2.4, 2.4)
                    has_points = True
                    prev = (age, point)
            if not has_points:
                painter.setPen(QColor("#c3d3e7"))
                painter.drawText(left, top, width, height, Qt.AlignCenter,
                                 "暂无负载数据，请检查设备连接和读取权限")
        finally:
            painter.end()


class PerformanceView(QWidget):
    """性能与功耗策略页面。"""

    write_done = Signal(object)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.write_done.connect(self._show_results)
        self._pool = QThreadPool.globalInstance()
        self._busy = False
        self._signals = _SampleSignals()
        self._signals.ready.connect(self._on_sampled)
        self._build_ui()
        self._start_timer()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("性能与功耗")
        title.setStyleSheet("font-size: 23px; font-weight: 600; color: #e6edf7;")
        header.addWidget(title)
        header.addStretch()
        self.sample_count = QLabel("等待采样")
        self.sample_count.setStyleSheet("color: #a8bbd3;")
        header.addWidget(self.sample_count)
        self.export_btn = QPushButton("导出 CSV")
        self.export_btn.setEnabled(False)
        self.export_btn.clicked.connect(self._export_csv)
        header.addWidget(self.export_btn)
        lay.addLayout(header)

        # 折线颜色与实时读数一一对应，避免依赖额外的图表运行库。
        trend = PanelCard("资源占用  ·  近 2 分钟")
        readings = QHBoxLayout()
        self.load_labels = []
        for name, color in zip(("CPU", "GPU"), HistoryChart.COLORS):
            label = QLabel(f"●  {name}   —")
            label.setStyleSheet(f"color: {color}; font-size: 16px; font-weight: 600;")
            self.load_labels.append(label)
            readings.addWidget(label)
        readings.addStretch()
        self.budget_hint = QLabel("等待刷新率")
        self.budget_hint.setStyleSheet("color: #c4d4e8;")
        readings.addWidget(self.budget_hint)
        trend.body.addLayout(readings)
        self.chart = HistoryChart()
        trend.body.addWidget(self.chart, 1)
        hint = QLabel("每 2 秒采样，离开本页自动暂停。导出最近 1,800 条记录，无法读取的指标留空。")
        hint.setStyleSheet("color: #a8bbd3; font-size: 12px;")
        hint.setWordWrap(True)
        trend.body.addWidget(hint)
        lay.addWidget(trend, 1)

        temp_card = PanelCard("温度监测")
        self.thermal_label = QLabel("正在读取温度…")
        temp_card.body.addWidget(self.thermal_label)
        self.details = QLabel("等待读取频率与功耗")
        self.details.setWordWrap(True)
        temp_card.body.addWidget(self.details)
        lay.addWidget(temp_card)

        safe_card = PanelCard("性能预设")
        sv = safe_card.body

        profile_row = QHBoxLayout()
        profile_row.addWidget(QLabel("预设档位："))
        self.profile_combo = QComboBox()
        for p in self.ctx.render.get_preset_profiles():
            self.profile_combo.addItem(f"{p.name} — {p.description}")
        profile_row.addWidget(self.profile_combo, stretch=1)
        self.apply_preset_btn = QPushButton("应用档位")
        self.apply_preset_btn.clicked.connect(self._apply_preset)
        profile_row.addWidget(self.apply_preset_btn)
        sv.addLayout(profile_row)

        reset_row = QHBoxLayout()
        self.reset_btn = QPushButton("应用内置参考值")
        self.reset_btn.clicked.connect(self._reset_defaults)
        reset_row.addWidget(self.reset_btn)
        reset_row.addStretch(1)
        sv.addLayout(reset_row)
        lay.addWidget(safe_card)

        # 状态
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)
        self.status_label.setMaximumHeight(44)
        self.status_label.setTextFormat(Qt.PlainText)

    def _export_csv(self):
        """导出对话框打开时的快照，避免后台采样改变本次导出范围。"""
        rows = list(self.chart.history)
        path, _ = QFileDialog.getSaveFileName(
            self, "保存性能记录", time.strftime("quest-performance-%Y%m%d-%H%M%S.csv"),
            "CSV 文件 (*.csv)")
        if not path:
            return
        try:
            # 写入 BOM 供 Windows Excel 识别中文列名。
            with open(path, "w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.writer(stream)
                writer.writerow(["采样时间（含时区）", "CPU (%)", "GPU (%)", "温度 (°C)", "刷新率 (Hz)"])
                writer.writerows(row[1:] for row in rows)
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        self.status_label.setText(f"已导出 {len(rows)} 条记录")

    # ------------------------------------------------------------------ 采样

    def _start_timer(self) -> None:
        """仅在页面显示期间触发采样。"""
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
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
                result = device.get_performance()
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
            self.details.setText("暂无频率与功耗数据")
            result = (None, None, self.ctx.device.thermal_status(-1), 0)
        else:
            # 设备固件可能隐藏部分 sysfs 节点，避免把缺失数据误报为零。
            clocks, graphics, watts = getattr(self.ctx.device, "live_details", ("—", None, None))
            self.details.setText(f"CPU 各核  {clocks} MHz    ·    GPU  {graphics or '—'} MHz    ·    电池侧功率  {watts if watts is not None else '—'} W")
        gpu, cpu, thermal, hz = result
        loads = [None if ratio is None else round(100 * ratio, 2) for ratio in (cpu, gpu)]
        for label, name, value in zip(self.load_labels, ("CPU", "GPU"), loads):
            text = "暂无读数" if value is None else f"{value:.0f}%"
            label.setText(f"●  {name}   {text}")
        # 保留缺失的时间点形成图表断点，但连接前不生成空白导出文件。
        temp = thermal.current_c if thermal.current_c >= 0 else None
        valid = any(x is not None for x in (*loads, temp, hz or None))
        history = self.chart.history
        if valid or history:
            history.append((time.monotonic(), datetime.now().astimezone().isoformat(timespec="seconds"),
                            *loads, temp, hz or None))
        self.sample_count.setText(f"已记录 {len(history)} 条" if valid else "未读取到数据")
        self.export_btn.setEnabled(bool(history))
        self.chart.update()
        self._update_thermal(thermal)
        self._update_frame_budget(hz)

    def _update_thermal(self, thermal) -> None:
        """预警只反映温度，不假设设备已经降频。"""
        if thermal.current_c < 0:
            self.thermal_label.setStyleSheet("color: #a8bbd3;")
            self.thermal_label.setText("暂无温度读数")
            return
        color = "#39dfbc"
        txt = "正常"
        if thermal.warning_level == "warn":
            color = "#ff9800"
            txt = "偏高，接近预警值"
        elif thermal.warning_level == "critical":
            color = "#e53935"
            txt = "⚠️ 超过温度参考值，建议降低刷新率或分辨率"
        self.thermal_label.setText(
            f"{thermal.current_c:.1f}°C / 阈值 {thermal.threshold_c:.0f}°C · {txt}")
        self.thermal_label.setStyleSheet(f"color: {color};")

    def _update_frame_budget(self, hz: float) -> None:
        """显示理论预算，避免把推算值标成实测耗时。"""
        if hz <= 0:
            self.budget_hint.setText("目标预算未知，未读取到刷新率")
            return
        self.budget_hint.setText(f"每帧预算 {1000 / hz:.2f} ms（参考刷新率 {hz:g} Hz）")

    # ------------------------------------------------------------------ 安全模式

    def _apply_preset(self) -> None:
        """应用选中的预设档位。"""
        profiles = self.ctx.render.get_preset_profiles()
        idx = self.profile_combo.currentIndex()
        if not (0 <= idx < len(profiles)):
            return
        profile = profiles[idx]
        ret = QMessageBox.question(
            self, "应用预设",
            f"确定应用「{profile.name}」？\n\n{profile.description}")
        if ret != QMessageBox.Yes:
            return
        service = self.ctx.render
        self._write_async(lambda: service.apply_preset(profile))

    def _reset_defaults(self) -> None:
        """一键恢复默认（带确认）。"""
        ret = QMessageBox.question(
            self, "应用参考值", "这会写入工具内置的参考值，可能与出厂值不同。继续吗？")
        if ret != QMessageBox.Yes:
            return
        self._write_async(self.ctx.render.reset_all_to_default)

    def _write_async(self, operation):
        """批量读写与回读在后台执行，结果统一送回主线程。"""
        self.reset_btn.setEnabled(False)
        self.apply_preset_btn.setEnabled(False)
        done = self.write_done

        def run():
            try:
                messages = [f"{r.key}: {r.error or r.message}" for r in operation()]
            except Exception as exc:
                messages = [str(exc)]
            done.emit(messages)
        self._pool.start(run)

    @Slot(object)
    def _show_results(self, messages):
        self.reset_btn.setEnabled(True)
        self.apply_preset_btn.setEnabled(True)
        box = QMessageBox(self)
        box.setWindowTitle("渲染参数结果")
        box.setTextFormat(Qt.PlainText)
        box.setText("\n".join(messages) or "没有可应用的参数")
        box.exec()

    # ------------------------------------------------------------------ 生命周期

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

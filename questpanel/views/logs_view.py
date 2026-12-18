"""日志与诊断页面（Logs & Diagnostics）。

功能：
- 实时日志过滤：按标签/级别查看 logcat，定位崩溃与系统错误
- 性能追踪：Perfetto 追踪（高级功能，默认折叠隐藏）

日志流后台读取，UI 只接收与过滤后的行，避免大量刷新卡顿。
"""

from __future__ import annotations

from collections import deque

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QPushButton, QVBoxLayout, QWidget,
)

from services.log_service import LogStream


class LogsView(QWidget):
    """日志与诊断页面。"""

    LEVELS = ["全部", "E (错误)", "W (警告)", "I (信息)", "D (调试)", "V (冗长)"]
    LEVEL_CHARS = {"全部": "", "E (错误)": "E", "W (警告)": "W",
                   "I (信息)": "I", "D (调试)": "D", "V (冗长)": "V"}

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self._stream: LogStream | None = None
        # 每个流使用独立的有界队列，旧流的尾部数据不会污染下次连接。
        self._pending = deque(maxlen=2000)
        self._buffer = deque(maxlen=1000)
        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(100)
        self._flush_timer.timeout.connect(self._flush_logs)
        self._build_ui()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)

        title = QLabel("日志与诊断")
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        lay.addWidget(title)

        # ---- 控制栏
        ctl = QHBoxLayout()
        self.start_btn = QPushButton("开始实时日志")
        self.start_btn.clicked.connect(self._toggle_stream)
        ctl.addWidget(self.start_btn)

        ctl.addWidget(QLabel("标签:"))
        self.tag_edit = QLineEdit()
        self.tag_edit.setPlaceholderText("如 Oculus / ActivityManager")
        self.tag_edit.setMaximumWidth(160)
        self.tag_edit.textChanged.connect(self._reapply_filters)
        ctl.addWidget(self.tag_edit)

        ctl.addWidget(QLabel("级别:"))
        self.level_combo = QComboBox()
        self.level_combo.addItems(self.LEVELS)
        self.level_combo.currentTextChanged.connect(self._reapply_filters)
        ctl.addWidget(self.level_combo)

        self.clear_btn = QPushButton("清空")
        self.clear_btn.clicked.connect(self._clear_logs)
        ctl.addWidget(self.clear_btn)
        ctl.addStretch(1)
        lay.addLayout(ctl)

        # ---- 日志列表（用 QListWidget，手动限制条数防卡顿）
        self.log_list = QListWidget()
        self.log_list.setWordWrap(True)
        lay.addWidget(self.log_list, stretch=1)

        # ---- 性能追踪（高级，默认折叠）
        self.trace_check = QCheckBox("高级：启用 Perfetto 性能追踪（影响设备性能，谨慎使用）")
        lay.addWidget(self.trace_check)

        trace_row = QHBoxLayout()
        self.trace_btn = QPushButton("启动追踪 15s")
        self.trace_btn.clicked.connect(self._start_trace)
        self.trace_pull_btn = QPushButton("导出追踪文件")
        self.trace_pull_btn.clicked.connect(self._pull_trace)
        # 高级选项必须明确开启才能发起追踪。
        self.trace_btn.setEnabled(False)
        self.trace_check.toggled.connect(self.trace_btn.setEnabled)
        trace_row.addWidget(self.trace_btn)
        trace_row.addWidget(self.trace_pull_btn)
        trace_row.addStretch(1)
        lay.addLayout(trace_row)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)

    # ------------------------------------------------------------------ 日志流

    def _toggle_stream(self) -> None:
        """开始/停止 logcat 流。"""
        if self._stream is None:
            self._pending = deque(maxlen=2000)
            try:
                self._stream = self.ctx.logs.open_stream(self._pending.append)
            except Exception as exc:
                self.status_label.setText(f"无法启动日志流：{exc}")
                return
            self._flush_timer.start()
            self.start_btn.setText("停止实时日志")
            self.status_label.setText("正在读取 logcat…")
        else:
            self._stop_stream()
            self.start_btn.setText("开始实时日志")
            self.status_label.setText("日志已停止")

    def _stop_stream(self) -> None:
        self._flush_timer.stop()
        if self._stream:
            self._stream.stop()
            self._stream = None

    def _flush_logs(self) -> None:
        """由主线程批量取出新行，限制单次处理量，避免逐行滚动。"""
        lines = [self._pending.popleft() for _ in range(min(500, len(self._pending)))]
        if lines:
            self._buffer.extend(lines)
            self._show_lines(lines)
        if self._stream and not self._stream.running and not self._pending:
            error = self._stream.error
            self._stop_stream()
            self.start_btn.setText("开始实时日志")
            self.status_label.setText(error or "日志流已结束，请检查设备连接")

    def _show_lines(self, lines) -> None:
        """读取一次过滤条件并批量添加匹配项。"""
        tag = self.tag_edit.text().strip().lower()
        level = self.LEVEL_CHARS.get(self.level_combo.currentText(), "")
        shown = []
        for line in lines:
            if level or tag:
                parsed = self.ctx.logs.parse_log_line(line)
                if level and parsed["level"] != level:
                    continue
                if tag and tag not in parsed["tag"].lower():
                    continue
            shown.append(line)
        if shown:
            self.log_list.addItems(shown)
            excess = self.log_list.count() - 1000
            if excess > 0:
                self.log_list.model().removeRows(0, excess)
            self.log_list.scrollToBottom()

    def _reapply_filters(self) -> None:
        """基于最新的原始日志重新过滤。"""
        self.log_list.clear()
        self._show_lines(self._buffer)

    def _clear_logs(self) -> None:
        self._pending.clear()
        self._buffer.clear()
        self.log_list.clear()

    # ------------------------------------------------------------------ 性能追踪

    def _start_trace(self) -> None:
        """启动 Perfetto 追踪。"""
        ok = self.ctx.perfetto.start_trace(duration_s=15)
        self.status_label.setText("已提交 15 秒追踪请求，完成后请导出验证" if ok
                                  else "追踪启动失败（设备可能不支持 perfetto）")

    def _pull_trace(self) -> None:
        """导出追踪文件到本地。"""
        import os
        local_dir = os.path.join(os.path.expanduser("~"), "Desktop")
        path = self.ctx.perfetto.pull_trace(local_dir)
        self.status_label.setText(f"追踪文件已导出: {path}" if path else "未找到追踪文件")

    # ------------------------------------------------------------------ 生命周期

    def on_shown(self) -> None:
        pass

    def shutdown(self) -> None:
        self._stop_stream()

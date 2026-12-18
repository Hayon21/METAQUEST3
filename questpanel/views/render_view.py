"""显示与渲染调校页面（Display & Rendering）。

集中管理画质相关参数：
- 基础设置：刷新率、渲染分辨率
- 高级渲染：纹理分辨率、PPD Override、FOV 切线
- ASW 模式
- 编码设置：比特率

每个参数展示其作用/风险说明；写入前做校验，写入后提示持久性
支持仅应用勾选参数，以及按设备恢复上次快照。
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict

from PySide6.QtCore import Qt, Slot, Signal, QSettings, QThreadPool
from PySide6.QtWidgets import (
    QCheckBox, QFileDialog, QComboBox, QFormLayout, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from hashlib import sha256
from core.quest_properties import QUEST_PROPERTIES, QuestProperty


class RenderView(QWidget):
    """显示渲染调校页面。"""

    finished = Signal(str, object)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self._widgets: Dict[str, QWidget] = {}  # key -> 输入控件
        self._checks = {}
        self._settings = QSettings("QuestPanel", "RenderProfiles")
        self._loaded = False
        self.finished.connect(self._done)
        self._build_ui()
        for key in self._settings.allKeys():
            try:
                name, _ = self.ctx.render.decode_profile(self._settings.value(key))
                self.profiles.addItem(name)
            except (ValueError, TypeError, RecursionError):
                continue
        self.profiles.setCurrentIndex(-1)

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)

        title = QLabel("显示与渲染调校")
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        outer.addWidget(title)

        hint = QLabel("仅写入勾选项。⚠⚠ 参数可能导致过热或画面异常。重启后请重新核对属性。")
        hint.setWordWrap(True)
        outer.addWidget(hint)

        # 本地预设与设备写入分离，载入或导入只会改变表单。
        row = QHBoxLayout()
        self.profiles = QComboBox()
        self.profiles.setEditable(True)
        self.profiles.setInsertPolicy(QComboBox.NoInsert)
        self.profiles.lineEdit().setPlaceholderText("输入或选择预设名")
        row.addWidget(self.profiles, 1)
        for label, action in [("保存", "save"), ("载入", "load"), ("删除", "delete"),
                              ("导入 JSON", "import"), ("导出 JSON", "export")]:
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, a=action: self._profile(a))
            row.addWidget(button)
        outer.addLayout(row)

        # 滚动区域
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        self._form = QFormLayout(body)
        self._form.setVerticalSpacing(10)
        self._form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        # 为每个定义属性创建输入控件 + 说明
        for prop in QUEST_PROPERTIES:
            self._add_prop_row(self._form, prop)

        # 操作按钮
        btn_row = QHBoxLayout()
        self.apply_btn = QPushButton("应用所选更改")
        self.apply_btn.clicked.connect(self._apply_selected)
        self.reset_btn = QPushButton("恢复上次快照")
        self.reset_btn.clicked.connect(self._restore)
        self.refresh_btn = QPushButton("刷新当前值")
        self.refresh_btn.clicked.connect(self._load_current)
        btn_row.addWidget(self.apply_btn)
        btn_row.addWidget(self.reset_btn)
        btn_row.addWidget(self.refresh_btn)
        btn_row.addStretch(1)
        self._form.addRow("", btn_row)

        scroll.setWidget(body)
        outer.addWidget(scroll, stretch=1)

        # 状态标签
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        outer.addWidget(self.status_label)

    def _add_prop_row(self, form: QFormLayout, prop: QuestProperty) -> None:
        """为单个属性创建输入行（含风险标注与说明）。"""
        # 标签：名称 + 风险
        risk_tag = {"low": "", "medium": " ⚠", "high": " ⚠⚠"}.get(prop.risk, "")
        name_lbl = QCheckBox(f"{prop.label}{risk_tag}")
        self._checks[prop.key] = name_lbl
        name_lbl.setToolTip(prop.description)

        # 输入控件：枚举用下拉框，数值用步进框
        if prop.options:
            combo = QComboBox()
            combo.addItems(prop.options)
            # 尝试定位默认值
            idx = combo.findText(prop.default_value)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            widget: QWidget = combo
        elif prop.min_value is not None or prop.max_value is not None:
            spin = QSpinBox()
            if prop.min_value is not None:
                spin.setMinimum(int(prop.min_value))
            if prop.max_value is not None:
                spin.setMaximum(int(prop.max_value))
            if prop.step:
                spin.setSingleStep(int(prop.step))
            spin.setValue(int(float(prop.default_value or 0)))
            widget = spin
        else:
            combo = QComboBox()
            combo.setEditable(True)
            combo.addItem(prop.default_value or "")
            widget = combo

        self._widgets[prop.key] = widget
        # 手动编辑自动选中该项，程序回填时屏蔽编辑信号。
        signal = widget.currentIndexChanged if prop.options else widget.valueChanged
        signal.connect(lambda _, box=name_lbl: box.setChecked(True))
        form.addRow(name_lbl, widget)

        # 说明（小字）
        desc = QLabel(prop.description)
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #888; font-size: 11px;")
        form.addRow("", desc)

    # ------------------------------------------------------------------ 数据

    def _values(self):
        """只收集用户明确选择的参数。"""
        values = {}
        for key, widget in self._widgets.items():
            if self._checks[key].isChecked():
                values[key] = widget.currentText() if isinstance(widget, QComboBox) else str(widget.value())
        self.ctx.render.validate_values(values)
        return values

    def _fill(self, values, select=False):
        """不支持的设备值以提示标记，不把控件参考值误当作实测值。"""
        for key, widget in self._widgets.items():
            self._checks[key].setChecked(select and key in values)
            if key not in values:
                continue
            value = values[key]
            try:
                self.ctx.render.validate_values({key: value})
            except ValueError:
                widget.setToolTip("未读取到支持的值，当前仅作参考")
                value = self.ctx.render.get_prop_definition(key).default_value
            else:
                widget.setToolTip("")
            widget.blockSignals(True)
            if isinstance(widget, QComboBox):
                widget.setCurrentText(value)
            else:
                widget.setValue(int(value))
            widget.blockSignals(False)

    def _profile(self, action):
        """按名称的摘要存储，名称中的斜线不会成为设置路径。"""
        name = self.profiles.currentText().strip()
        key = sha256(name.encode("utf8")).hexdigest()
        service = self.ctx.render
        try:
            if action in ("save", "export"):
                data = service.encode_profile(name, self._values())
                if action == "export":
                    path, _ = QFileDialog.getSaveFileName(self, "导出预设", "preset.json", "JSON (*.json)")
                    if not path:
                        return
                    Path(path).write_text(data, encoding="utf8")
                    self.status_label.setText("已导出预设")
                    return
                if self._settings.contains(key) and not self._confirm(f"覆盖预设「{name}」？"):
                    return
                self._settings.setValue(key, data)
                if self.profiles.findText(name) < 0:
                    self.profiles.addItem(name)
                self.profiles.setCurrentText(name)
                self.status_label.setText("已保存到本机")
            elif action == "delete":
                if not self._settings.contains(key):
                    raise ValueError("请选择已保存的预设")
                if self._confirm(f"删除本地预设「{name}」？"):
                    self._settings.remove(key)
                    self.profiles.removeItem(self.profiles.findText(name))
                    self.status_label.setText("已删除本地预设")
            else:
                if action == "import":
                    path, _ = QFileDialog.getOpenFileName(self, "导入预设", "", "JSON (*.json)")
                    if not path:
                        return
                    with open(path, "rb") as file:
                        data = file.read(16385)
                else:
                    data = self._settings.value(key)
                    if not data:
                        raise ValueError("请选择已保存的预设")
                name, values = service.decode_profile(data)
                self.profiles.setCurrentText(name)
                self._fill(values, True)
                self.status_label.setText("已载入表单，尚未写入设备。导入后可点击保存。")
            self._settings.sync()
            if self._settings.status() != QSettings.NoError:
                raise OSError("本地预设存储异常")
        except (ValueError, OSError, TypeError, RecursionError) as exc:
            self.status_label.setText(f"预设操作失败：{exc}")

    def _confirm(self, message):
        return QMessageBox.question(self, "确认操作", message, QMessageBox.Yes | QMessageBox.No,
                                    QMessageBox.No) == QMessageBox.Yes

    def _load_current(self):
        """仅在首次显示或用户手动刷新时读取，保留未提交的编辑。"""
        if any(box.isChecked() for box in self._checks.values()):
            if not self._confirm("刷新将替换尚未提交的编辑。确认继续？"):
                return
        self._dispatch("read", self.ctx.render.get_current_values)

    def _apply_selected(self):
        try:
            values = self._values()
        except ValueError as exc:
            self.status_label.setText(str(exc))
            return
        lines = [f"{p.label}  {values[p.key]} {p.unit}" for p in QUEST_PROPERTIES if p.key in values]
        if self._confirm("仅修改以下参数，写入将替换上次快照。高负载可能导致黑屏或发热。\n\n" + "\n".join(lines)):
            service = self.ctx.render
            self._dispatch("apply", lambda: service.apply_values(values))

    def _restore(self):
        if self._confirm("恢复本次运行中最近一次渲染写入前的属性值？包含性能页的预设操作。"):
            self._dispatch("restore", self.ctx.render.restore_snapshot)

    def _dispatch(self, action, job):
        """后台执行 ADB，完成信号返回 Qt 主线程。"""
        self.setEnabled(False)
        self.status_label.setText("正在访问设备…")
        signal = self.finished

        def run():
            try:
                result = job()
            except Exception as exc:
                result = exc
            signal.emit(action, result)

        QThreadPool.globalInstance().start(run)

    @Slot(str, object)
    def _done(self, action, result):
        self.setEnabled(True)
        self.reset_btn.setEnabled(self.ctx.render.has_snapshot)
        if isinstance(result, Exception):
            self.status_label.setText(f"操作失败：{result}")
        elif action == "read":
            self._fill(result)
            count = sum(bool(v) for v in result.values())
            self.status_label.setText(f"读取到 {count} 项非空属性。未设置、读取失败或不支持的值仅显示参考值。")
        else:
            # 部分失败时保留勾选项供重试。
            messages = [f"{r.key}: {r.error or r.message}" for r in result]
            if all(r.verified for r in result):
                self._fill({r.key: r.value for r in result})
            else:
                messages.append("已停止后续写入，可尝试恢复上次快照。")
            self.status_label.setText("\n".join(messages) or "设备值已相同，无需修改")

    def on_shown(self):
        self.reset_btn.setEnabled(self.ctx.render.has_snapshot)
        if not self._loaded:
            self._loaded = True
            self._load_current()

    def shutdown(self):
        pass

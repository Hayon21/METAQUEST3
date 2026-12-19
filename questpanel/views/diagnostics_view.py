"""只读诊断、脱敏历史和手动关联应用档位。"""
import json
from pathlib import Path
from PySide6.QtCore import QThreadPool, Signal, Slot, Qt
from PySide6.QtWidgets import (QWidget, QComboBox, QLabel, QPlainTextEdit, QPushButton,
                               QVBoxLayout, QHBoxLayout, QFileDialog, QMessageBox)
from services.diagnostics_service import DiagnosticsService
from PySide6.QtGui import QColor, QPainter, QPen


class StorageRing(QWidget):
    """按系统已分类字节绘制环图，不重复统计缓存或设备标称容量。"""
    def __init__(self):
        super().__init__()
        self.sizes = {}
        self.setMinimumHeight(144)
        self.hide()

    def paintEvent(self, event):
        total = sum(self.sizes.values())
        if not total:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        start = 90*16
        colors = ["#4db6ff","#ac99fc","#39dfbc","#f7a85d","#f78394","#58c5ed","#8193ac"]
        for i,(label,size) in enumerate(self.sizes.items()):
            span = round(5760*size/total)
            painter.setPen(QPen(QColor(colors[i]), 15))
            painter.drawArc(15, 15, 110, 110, start, -span)
            start -= span
            painter.setPen(QColor(colors[i]))
            painter.drawText(170+200*(i//4), 26+29*(i%4), f"●  {label}   {size/2**30:.2f} GiB")
        painter.setPen(self.palette().windowText().color())
        painter.drawText(15,15,110,110,Qt.AlignCenter, f"已分类\n{total/2**30:.1f} GiB")
        painter.end()


class DiagnosticsView(QWidget):
    """按需采样，不自动写入设备。"""
    ready = Signal(object)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.svc = DiagnosticsService(ctx.device)
        self.ready.connect(self.done)
        self.rows = []
        self.serial = self.app = ""
        layout = QVBoxLayout(self)
        title = QLabel("透视排查与设备历史")
        title.setStyleSheet("font-size:22px;font-weight:600;")
        layout.addWidget(title)
        guide = QLabel("摘下头显确认周边安全。右手柄 Meta 键 → 导航器顶部状态栏 → 查看周围环境。"
                       "菜单打不开时，若已开启双击透视，可双击头显侧面。仍无效时可在系统救援页尝试返回主页。"
                       "<br><a href='https://www.meta.com/en-gb/help/quest/617966963105359/'>Meta 透视设置</a>　"
                       "<a href='https://www.meta.com/help/quest/172903867975450/'>系统版本说明</a>　"
                       "<a href='https://www.meta.com/help/quest/1007645623437217/'>通过手机反馈故障</a>")
        guide.setOpenExternalLinks(True)
        guide.setWordWrap(True)
        layout.addWidget(guide)
        # 仅请求打开系统面板，不能从返回码推断透视是否恢复。
        shortcuts = QHBoxLayout()
        resource = QPushButton("存储分类与内存排行")
        resource.clicked.connect(lambda: self.run(self.svc.resources))
        shortcuts.addWidget(resource)
        for caption, action in [("打开头显系统设置", "settings"), ("打开故障反馈", "bug_report")]:
            button = QPushButton(caption)
            button.clicked.connect(lambda _, a=action: self.open_panel(a))
            shortcuts.addWidget(button)
        shortcuts.addStretch()
        layout.addLayout(shortcuts)
        self.kind = QComboBox()
        self.kind.addItems(["诊断", "设备", "性能"])
        self.choice = QComboBox()
        self.profiles = ctx.render.get_preset_profiles()
        self.choice.addItems([p.name for p in self.profiles])
        self.focus = QLabel("先在故障出现时诊断，再于恢复后重复操作并对比。")
        self.focus.setTextFormat(Qt.PlainText)
        self.focus.setWordWrap(True)
        self.buttons = []
        for selector, items in [
                (self.kind, [("只读诊断", self.scan), ("读取历史", self.history),
                             ("对比最近两次", self.compare), ("导出脱敏 JSON", self.export)]),
                (self.choice, [("记住当前应用档位", self.save), ("确认并应用", self.apply)])]:
            row = QHBoxLayout()
            row.addWidget(selector)
            for name, fn in items:
                btn = QPushButton(name)
                btn.clicked.connect(fn)
                row.addWidget(btn)
                self.buttons.append(btn)
            layout.addLayout(row)
            if selector is self.kind:
                layout.addWidget(self.focus)
        self.out = QPlainTextEdit()
        self.ring = StorageRing()
        layout.addWidget(self.ring)
        self.out.setReadOnly(True)
        layout.addWidget(self.out)
        note = QLabel("安卓焦点无法证明透视画面状态。未检出手柄可能是权限限制。"
                      "仅在本机保存历史，导出当前列表不含包名、网络、序列号和原始日志。")
        note.setWordWrap(True)
        layout.addWidget(note)

    def open_panel(self, action):
        """仅用户主动触发，不代替用户提交报告。"""
        if action not in ("settings", "bug_report"):
            return
        adb = self.ctx.adb
        def launch():
            result = adb.run(["shell", "am", "start", "-a", "android.intent.action.VIEW",
                              "-n", "com.oculus.vrshell/.MainActivity", "-d", "systemux://" + action])
            output = (result.stderr + result.stdout).strip()
            if not result.ok or "error" in output.lower() or "exception" in output.lower():
                return "无法打开，请确认系统版本与授权。" + output[:250]
            return "已发送请求，请在头显中检查面板。此操作不会直接切换透视或提交反馈。"
        self.run(launch)

    def run(self, fn):
        """后台操作只使用服务对象与已捕获的参数。"""
        self.ring.hide()
        for button in self.buttons:
            button.setEnabled(False)
        self.out.setPlainText("处理中…")
        ready = self.ready
        def work():
            try:
                value = fn()
            except Exception as err:
                value = str(err)
            ready.emit(value)
        QThreadPool.globalInstance().start(work)

    @Slot(object)
    def done(self, value):
        for button in self.buttons:
            button.setEnabled(True)
        if isinstance(value, str):
            self.out.setPlainText(value)
            return
        if len(value) == 2:
            self.rows = []
            self.ring.sizes, rss = value
            self.ring.setVisible(bool(sum(self.ring.sizes.values())))
            self.ring.update()
            title = "存储取自 Android 缓存统计，可能滞后。进程 RSS 包含共享页，仅本次显示。"
            self.out.setPlainText(title + "\n\n" + ("\n".join(
                f"{i+1:02}     {mb:8.1f} MiB     {name}" for i,(name,mb) in enumerate(rss)) or "未获取到 RSS 数据"))
            return
        self.loaded, self.rows, target = value
        if target:
            self.serial, self.app, name = target
            self.focus.setText(f"安卓焦点　{self.app or '未知'}　保存的档位　{name or '无'}")
            if name:
                self.choice.setCurrentText(name)
        text = [f"{self.loaded}历史共 {len(self.rows)} 条，显示最近 100 条"]
        for stamp, data in self.rows[:100]:
            text.extend(["", stamp])
            text.extend(f"{k}　{v if v is not None else '未知'}" for k, v in data.items())
        self.out.setPlainText("\n".join(text))

    def scan(self):
        self.kind.setCurrentIndex(0)
        self.serial = self.app = ""
        self.focus.setText("读取设备与外设…")
        self.rows = []
        svc = self.svc
        def read():
            serial, app, _ = svc.inspect()
            name = svc.profile(serial, app) if app else ""
            return "诊断", svc.history(serial, "诊断"), (serial, app, name)
        self.run(read)

    def history(self):
        svc, kind = self.svc, self.kind.currentText()
        self.rows = []
        def read():
            serial = svc.device.adb.getprop("ro.serialno").strip()
            return kind, svc.history(serial, kind), None
        self.run(read)

    def compare(self):
        self.ring.hide()
        if len(self.rows) < 2:
            self.out.setPlainText("请先读取至少两条同类型记录。")
            return
        (now, a), (then, b) = self.rows[:2]
        diff = [f"{k}　{b.get(k)} → {v}" for k, v in a.items() if b.get(k) != v]
        self.out.setPlainText(f"{self.loaded}　{then} → {now}\n" + ("\n".join(diff) or "未发现变化"))

    def export(self):
        if not self.rows:
            self.out.setPlainText("请先读取历史或执行诊断。")
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出脱敏记录", "quest-report.json", "JSON (*.json)")
        if path:
            try:
                Path(path).write_text(json.dumps({self.loaded: self.rows}, ensure_ascii=False, indent=2), encoding="utf-8")
                self.out.setPlainText(f"已导出 {len(self.rows)} 条{self.loaded}记录")
            except OSError as err:
                QMessageBox.warning(self, "导出失败", str(err))

    def save(self):
        svc, serial, app, name = self.svc, self.serial, self.app, self.choice.currentText()
        def remember():
            svc.profile(serial, app, name)
            return f"本机已保存 {app} 的 {name} 档位。下次诊断将自动选中。"
        self.run(remember)

    def apply(self):
        svc, serial, app = self.svc, self.serial, self.app
        if not app:
            self.out.setPlainText("请在目标应用打开时执行诊断。")
            return
        profile = self.profiles[self.choice.currentIndex()]
        if QMessageBox.question(self, "确认修改",
                f"为当前焦点 {app} 应用 {profile.name}？参数影响整台设备，退出应用不会自动恢复。"
                "如需回退请在显示与渲染页恢复快照。", QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        render = self.ctx.render
        def write():
            # 执行前重新检查身份和前台应用，防止误调。
            data = svc.device._read_sections({"serial": "getprop ro.serialno",
                                               "focus": "dumpsys window windows | grep mCurrentFocus; dumpsys activity activities | grep -E 'topResumedActivity|mResumedActivity'"})
            if data.get("serial") != serial or svc.foreground(data.get("focus", "")) != app:
                raise ValueError("设备或应用已变化，请重新诊断。")
            return "\n".join(f"{r.key}　{r.error or r.message}" for r in render.apply_preset(profile)) or "没有参数变化"
        self.run(write)

    def on_shown(self):
        """仅在用户点击时读取诊断数据。"""

"""任务控制、布局偏好和发布版本检查。"""
import json
import re
from urllib.request import urlopen
from PySide6.QtCore import Qt, Signal, Slot, QSettings, QThreadPool, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QLabel, QWidget, QVBoxLayout, QHBoxLayout, QComboBox,
    QListWidget, QListWidgetItem, QPushButton, QLineEdit, QAbstractItemView,
    QGroupBox, QTableWidget, QTableWidgetItem, QHeaderView, QCheckBox)

VERSION = "3.1.0"


class TaskView(QWidget):
    """按任务编号定位操作，表格排序变化时保持选中。"""
    def __init__(self, ctx):
        super().__init__()
        self.jobs = ctx.tasks
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 22)
        self.title = QLabel()
        self.title.setObjectName("headline")
        layout.addWidget(self.title)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["开始时间", "任务", "状态", "进度", "详情"])
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.setColumnWidth(1, 245)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self.selection)
        layout.addWidget(self.table)
        self.note = QLabel()
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        row = QHBoxLayout()
        self.buttons = {}
        for action, text in [("pause", "暂停"), ("cancel", "取消任务"), ("retry", "重试")]:
            button = QPushButton(text)
            button.clicked.connect(lambda _, a=action: self.act(a))
            self.buttons[action] = button
            row.addWidget(button)
        row.addStretch()
        clear = QPushButton("清除已结束记录")
        clear.clicked.connect(self.jobs.clear)
        row.addWidget(clear)
        layout.addLayout(row)
        self.jobs.changed.connect(self.refresh)
        self.refresh()

    def act(self, action):
        try:
            self.jobs.control(self.key(), action)
        except Exception as exc:
            self.note.setText(str(exc))

    def key(self):
        item = self.table.item(self.table.currentRow(), 0)
        return item.data(Qt.UserRole) if item else None

    def selection(self):
        job = dict(self.jobs.rows()).get(self.key())
        for action, btn in self.buttons.items():
            btn.setEnabled(bool(job and getattr(job, action) and (action != "retry" or job.state == "未完成")))
        self.buttons["pause"].setText("继续" if job and job.state == "已暂停" else "暂停")
        self.note.setText(job.detail if job else "安装或推送后可在这里查看进度。可用操作取决于任务类型。")

    @Slot()
    def refresh(self):
        if not self.isVisible():
            return
        rows = self.jobs.rows()
        chosen = self.key()
        self.title.setText(f"任务中心    /    {len(rows)} 条记录")
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for i, (k, job) in enumerate(rows):
            for j, value in enumerate([job.started, job.label, job.state, f"{job.percent}%", job.detail]):
                item = QTableWidgetItem(value)
                item.setData(Qt.UserRole, k)
                item.setToolTip(value)
                self.table.setItem(i, j, item)
            if chosen == k or (chosen is None and i == 0):
                self.table.selectRow(i)
        self.table.blockSignals(False)
        self.selection()

    def on_shown(self):
        self.refresh()


class PreferencesView(QWidget):
    """所有偏好保存在本机，版本检查只访问手动指定的 GitHub 仓库。"""
    changed = Signal()
    checked = Signal(str, str)

    def __init__(self, ctx):
        super().__init__()
        self.store = QSettings("QuestPanel", "Desktop")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 16, 22, 22)
        title = QLabel("设置   /   QuestPanel " + VERSION)
        title.setObjectName("headline")
        layout.addWidget(title)
        box = QGroupBox("外观与通知")
        row = QHBoxLayout(box)
        self.theme = QComboBox()
        self.theme.addItems(["夜间深蓝", "浅色", "跟随系统"])
        self.theme.setCurrentText(self.store.value("theme", "夜间深蓝"))
        self.language = QComboBox()
        self.language.addItems(["简体中文", "English · Navigation"])
        self.language.setCurrentText(self.store.value("language", "简体中文"))
        self.notify = QCheckBox("任务完成通知")
        self.notify.setChecked(self.store.value("notify", True, bool))
        for widget in (self.theme, self.language, self.notify):
            row.addWidget(widget)
        row.addStretch()
        layout.addWidget(box)
        self.shortcuts = QListWidget()
        self.shortcuts.setDragDropMode(QAbstractItemView.InternalMove)
        self.shortcuts.setDefaultDropAction(Qt.MoveAction)
        layout.addWidget(QLabel("首页快捷操作   /   拖动调整顺序，取消勾选即可隐藏"))
        layout.addWidget(self.shortcuts)
        keys = ["安装 APK", "投屏预览", "文件管理", "画质预设", "无线连接"]
        order = self.store.value("order", keys, list)
        for key in dict.fromkeys(order+keys):
            if key in keys:
                item = QListWidgetItem(key)
                item.setCheckState(Qt.Unchecked if key in self.store.value("hidden", [], list) else Qt.Checked)
                self.shortcuts.addItem(item)
        box = QGroupBox("GitHub Releases")
        body = QVBoxLayout(box)
        row = QHBoxLayout()
        self.repo = QLineEdit(self.store.value("repo", ""))
        self.repo.setPlaceholderText("公开仓库 owner/repository")
        row.addWidget(self.repo)
        self.check = QPushButton("检查更新")
        self.check.clicked.connect(self.lookup)
        row.addWidget(self.check)
        self.open = QPushButton("打开发行页")
        self.open.setEnabled(False)
        self.open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.link)))
        row.addWidget(self.open)
        body.addLayout(row)
        self.result = QLabel("从 GitHub 查询发行版本，手动选择是否下载。")
        self.result.setTextFormat(Qt.PlainText)
        body.addWidget(self.result)
        layout.addWidget(box)
        self.checked.connect(self.report)
        save = QPushButton("保存并应用")
        save.setObjectName("primary")
        save.clicked.connect(self.save)
        layout.addWidget(save)

    def save(self):
        items = [self.shortcuts.item(i) for i in range(self.shortcuts.count())]
        for key, value in [("theme", self.theme.currentText()), ("language", self.language.currentText()),
                           ("notify", self.notify.isChecked()), ("repo", self.repo.text().strip()),
                           ("order", [i.text() for i in items]),
                           ("hidden", [i.text() for i in items if i.checkState() == Qt.Unchecked])]:
            self.store.setValue(key, value)
        self.changed.emit()

    def lookup(self):
        repo = self.repo.text().strip()
        if not re.fullmatch(r"[\w-]+/[\w.-]+", repo, re.ASCII) or repo.split("/")[1] in (".",".."):
            self.result.setText("请先填写有效的 GitHub 仓库名称")
            return
        self.check.setEnabled(False)
        self.open.setEnabled(False)
        self.result.setText("正在检查…")
        signal = self.checked

        def check():
            try:
                with urlopen(f"https://api.github.com/repos/{repo}/releases/latest", timeout=10) as response:
                    tag = json.loads(response.read(1024*1024))["tag_name"]
                match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", tag)
                status = "最新发行" if not match else ("可更新" if tuple(map(int, match.groups())) >
                          tuple(map(int, VERSION.split("."))) else "当前版本已是最新")
                signal.emit(f"{status} · {tag}", f"https://github.com/{repo}/releases/latest")
            except Exception as exc:
                signal.emit(f"检查失败，请确认网络及公开发行记录。{exc}", "")
        QThreadPool.globalInstance().start(check)

    @Slot(str, str)
    def report(self, msg, link):
        self.link = link
        self.result.setText(msg)
        self.check.setEnabled(True)
        self.open.setEnabled(bool(link))

    def on_shown(self):
        pass

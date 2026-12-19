"""VR 影音库、局域网分享和断点传输。"""
import threading
import re
from pathlib import Path
from PySide6.QtCore import Qt, QSettings, QUrl, QThreadPool, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QLineEdit,
    QFileDialog, QComboBox, QListWidget, QListWidgetItem, QMessageBox, QApplication, QCheckBox,
)
from services.media_service import MediaShare, local_addresses, upload
from services.thumbnail_service import thumbnail
from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon, QPixmap


class MediaView(QWidget):
    """只记忆本机文件路径，不自动开启网络服务。"""

    done = Signal(str)
    image_ready = Signal(str, object)
    formats = ".mp4 .mkv .webm .mov .m4v .avi .mp3 .flac .m4a .wav .ogg .aac".split()

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.server = None
        self.cancel = None
        self.settings = QSettings("QuestPanel", "Media")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        title = QLabel("VR 影音库")
        title.setObjectName("headline")
        layout.addWidget(title)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索文件名、180、360、SBS 或 TB")
        self.search.textChanged.connect(self._filter)
        row.addWidget(self.search)
        for text, slot in [("添加影音", self._choose), ("移出库", self._remove),
                           ("本机播放", self._play), ("推送到头显", self._push)]:
            button = QPushButton(text)
            button.clicked.connect(slot)
            row.addWidget(button)
        layout.addLayout(row)
        self.listing = QListWidget()
        self.listing.setIconSize(QSize(128,72))
        self.image_ready.connect(self._thumbnail)
        self.pending_covers = []
        self.listing.setSelectionMode(QListWidget.ExtendedSelection)
        self.listing.itemDoubleClicked.connect(self._play)
        layout.addWidget(self.listing, 1)
        self.subtitles = QCheckBox("推送时同时选择同名字幕（SRT / ASS / VTT），发送前核对列表")
        layout.addWidget(self.subtitles)
        layout.addWidget(QLabel("按 Ctrl 多选。推送到 Movies，可在任务中心暂停、取消或重试。中断后再次推送同一文件即可续传。"))
        self.status = QLabel("移出库不会删除本地文件。")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.done.connect(self._finished)
        row = QHBoxLayout()
        self.address = QComboBox()
        self.address.addItems(local_addresses())
        row.addWidget(self.address)
        self.toggle = QPushButton("共享选中影音")
        self.toggle.clicked.connect(self._share)
        row.addWidget(self.toggle)
        self.link = QLineEdit()
        self.link.setReadOnly(True)
        self.link.setPlaceholderText("共享已关闭")
        row.addWidget(self.link, 1)
        copy = QPushButton("复制链接")
        copy.clicked.connect(lambda: self.link.text() and QApplication.clipboard().setText(self.link.text()))
        row.addWidget(copy)
        layout.addLayout(row)
        tip = QLabel("在同一局域网的头显浏览器中打开链接。HTTP 未加密，持链接者可访问分享时选中的文件。切换页面不会停止共享。")
        tip.setWordWrap(True)
        layout.addWidget(tip)
        self._add(self.settings.value("library", [], type=list))

    def _add(self, files):
        """只接受支持的媒体后缀，不自动扫描其他文件。"""
        existing = set(self._paths())
        for name in files:
            path = Path(name)
            if path in existing or path.suffix.lower() not in self.formats:
                continue
            existing.add(path)
            # 仅根据文件名推断格式，不对没有标记的片源猜测。
            tags = re.findall(r"(?i)(?<![a-z0-9])(180|360|SBS|HSBS|LR|TB|OU|3D)(?![a-z0-9])", path.stem)
            item = QListWidgetItem((" · ".join(t.upper() for t in tags) + "    " if tags else "") + path.name)
            item.setData(Qt.UserRole, str(path))
            item.setToolTip(str(path))
            item.setSizeHint(QSize(280,78))
            self.listing.addItem(item)
            self.pending_covers.append(path)
        self._filter()
        if self.isVisible():
            self._covers()

    def _covers(self):
        """按需串行提取，避免启动时为整个库同时打开解码器。"""
        paths, self.pending_covers = self.pending_covers, []
        if not paths:
            return
        signal = self.image_ready
        def run():
            for path in paths:
                try:
                    image = thumbnail(path)
                    if not image.isNull():
                        signal.emit(str(path), image)
                except (OSError, RuntimeError, ValueError):
                    continue
        QThreadPool.globalInstance().start(run)

    def _thumbnail(self, path, image):
        for i in range(self.listing.count()):
            item = self.listing.item(i)
            if item.data(Qt.UserRole) == path:
                item.setIcon(QIcon(QPixmap.fromImage(image)))
                break

    def _paths(self, selected=False):
        items = self.listing.selectedItems() if selected else [
            self.listing.item(i) for i in range(self.listing.count())]
        return [Path(item.data(Qt.UserRole)) for item in items if not selected or not item.isHidden()]

    def _filter(self):
        for i in range(self.listing.count()):
            item = self.listing.item(i)
            item.setHidden(self.search.text().casefold() not in item.text().casefold())

    def _choose(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "添加影音", "",
                                                "影音 (" + " ".join("*" + s for s in self.formats) + ")")
        self._add(paths)
        self.settings.setValue("library", list(map(str, self._paths())))

    def _remove(self):
        if self.server:
            self.status.setText("请先停止共享再移出文件。")
            return
        for item in self.listing.selectedItems():
            if not item.isHidden():
                self.listing.takeItem(self.listing.row(item))
        self.settings.setValue("library", list(map(str, self._paths())))

    def _play(self):
        files = self._paths(True)
        if not files or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(files[0]))):
            self.status.setText("请选中可播放的本地文件并检查系统播放器。")

    def _share(self):
        """需要用户主动选择网络接口及文件。"""
        if self.server:
            self.server.close()
            self.server = None
            self.toggle.setText("共享选中影音")
            self.link.clear()
            self.address.setEnabled(True)
            return
        files = self._paths(True)
        if not files or not self.address.currentText():
            self.status.setText("请连接局域网并选择要分享的文件。")
            return
        if QMessageBox.question(self, "仅在可信网络开启",
                                f"共享选中的 {len(files)} 个文件？持链接者可播放或下载。由你手动停止或关闭应用。",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            self.server = MediaShare(files, self.address.currentText())
        except OSError as exc:
            self.status.setText(str(exc))
            return
        self.link.setText(self.server.url)
        self.address.setEnabled(False)
        self.toggle.setText(f"停止共享（{len(files)}）")

    def _push(self):
        files = self._paths(True)
        if not files:
            self.status.setText("请先选择影音。")
            return
        if self.subtitles.isChecked():
            extra = [p.with_suffix(ext) for p in files for ext in (".srt",".ass",".vtt")
                     if p.with_suffix(ext).is_file()]
            if extra:
                question = "同时推送以下字幕？\n" + "\n".join(p.name for p in extra)
                answer = QMessageBox.question(self, "匹配字幕", question, QMessageBox.Yes | QMessageBox.No |
                                        QMessageBox.Cancel, QMessageBox.No)
                if answer == QMessageBox.Cancel:
                    return
                # 只有明确选择一起发送时才包含额外文件。
                if answer == QMessageBox.Yes:
                    files.extend(dict.fromkeys(extra))
        self._queue(files)

    def _queue(self, files):
        """批量串行推送，避免向相同临时文件并发追加。"""
        if self.cancel:
            self.status.setText("已有影音传输，请等待结束。")
            return
        stop, ready = threading.Event(), threading.Event()
        ready.set()

        def cancel():
            stop.set()
            ready.set()

        def check():
            ready.wait()
            if stop.is_set():
                raise InterruptedError("已取消，保留断点")

        self.cancel = cancel
        tasks, adb, signal = self.ctx.tasks, self.ctx.adb, self.done
        remaining = files.copy()
        task = tasks.begin(f"影音推送 · {files[0].name} 等 {len(files)} 项", cancel=cancel,
                           pause=lambda paused: ready.clear() if paused else ready.set(),
                           retry=lambda: self._queue(remaining.copy()))
        self.status.setText("正在推送，请在任务中心查看进度。")

        def run():
            try:
                for i, path in enumerate(files):
                    check()
                    def report(percent, detail):
                        tasks.update(task, (100 * i + percent) // len(files), f"{path.name} · {detail}")
                    upload(adb, path, check, report)
                    remaining.pop(0)
                message = f"已校验并推送 {len(files)} 个文件至 Movies"
                ok = True
            except Exception as exc:
                message, ok = str(exc), False
            signal.emit(message)
            tasks.finish(task, ok, message)

        QThreadPool.globalInstance().start(run)

    def _finished(self, message):
        self.cancel = None
        self.status.setText(message)

    def on_shown(self):
        self._covers()

    def shutdown(self):
        if self.server:
            self._share()
        if self.cancel:
            self.cancel()

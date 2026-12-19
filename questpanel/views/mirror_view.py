"""内置低频预览无需额外组件。高清模式由本机 scrcpy 提供。"""
from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, Qt, QSettings, QUrl
from PySide6.QtGui import QPixmap, QDesktopServices
from PySide6.QtWidgets import (
    QWidget, QLabel, QHBoxLayout, QVBoxLayout, QPushButton, QFileDialog,
    QComboBox, QSizePolicy, QCheckBox,
)


class MirrorView(QWidget):
    """在当前窗口绑定的目标上预览、裁切、保存画面。"""

    def __init__(self, ctx):
        super().__init__()
        self.adb = ctx.adb
        self.settings = QSettings("QuestPanel", "Mirror")
        self.frame = QPixmap()
        self.preview = QProcess(self)
        self.preview.finished.connect(self._received)
        self.preview.errorOccurred.connect(self._error)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._grab)
        self.limit = QTimer(self)
        self.limit.setSingleShot(True)
        self.limit.timeout.connect(self._timeout)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 22)
        layout.setSpacing(14)
        title = QLabel("投屏与采集")
        title.setObjectName("headline")
        layout.addWidget(title)
        tip = QLabel("使用 USB 或无线 ADB 连接。内置预览按间隔截取画面，无音频。受保护的内容可能显示黑屏。")
        tip.setWordWrap(True)
        tip.setObjectName("muted")
        layout.addWidget(tip)
        row = QHBoxLayout()
        self.toggle = QPushButton("开始预览")
        self.toggle.setObjectName("primary")
        self.toggle.clicked.connect(self._toggle)
        self.interval = QComboBox()
        self.interval.addItems(["每 1 秒", "每 2 秒", "每 5 秒"])
        self.interval.currentIndexChanged.connect(self._interval)
        self._interval()
        self.crop = QComboBox()
        self.crop.addItems(["完整画面", "仅左半屏", "仅右半屏"])
        self.crop.currentIndexChanged.connect(self._paint)
        self.save = QPushButton("保存当前画面")
        self.save.setEnabled(False)
        self.save.clicked.connect(self._save)
        for item in [self.toggle, self.interval, self.crop, self.save]:
            row.addWidget(item)
        row.addStretch()
        layout.addLayout(row)

        # 高清录制由独立窗口负责，关闭投屏窗口让封装器写完文件尾。
        quality = QHBoxLayout()
        self.fps = QComboBox()
        self.fps.addItems(["30 fps", "60 fps", "90 fps"])
        self.bitrate = QComboBox()
        self.bitrate.addItems(["8 Mbps", "16 Mbps", "32 Mbps", "48 Mbps"])
        self.bitrate.setCurrentIndex(1)
        record = QPushButton("高清投屏并录制")
        record.clicked.connect(lambda: self._launch(True))
        self.full = QCheckBox("全屏")
        self.floating = QCheckBox("置顶")
        for item in [self.fps, self.bitrate, self.full, self.floating, record, QLabel("关闭独立窗口以保存")]:
            quality.addWidget(item)
        quality.addStretch()
        layout.addLayout(quality)
        self.canvas = QLabel("等待预览   /   画面仅在本机显示")
        self.canvas.setMinimumSize(360, 210)
        self.canvas.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.canvas.setAlignment(Qt.AlignCenter)
        self.canvas.setStyleSheet("background:#070e19; border:1px solid #223650; border-radius:14px; color:#91a6c2;")
        layout.addWidget(self.canvas, 1)
        self.status = QLabel("预览会在切换页面时停止。保存时使用所选裁切范围。")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        hd = QPushButton("独立投屏  ·  scrcpy")
        hd.clicked.connect(self._launch)
        self.resolution = QComboBox()
        self.resolution.addItems(["1280 px", "1920 px", "2560 px", "3840 px"])
        self.resolution.setCurrentIndex(1)
        self.sound = QCheckBox("转发声音")
        setup = QPushButton("选择 scrcpy.exe")
        setup.clicked.connect(self._choose)
        help_btn = QPushButton("官方下载 ↗")
        help_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://github.com/Genymobile/scrcpy/releases")))
        for item in [hd, self.resolution, self.sound, setup, help_btn]:
            row.addWidget(item)
        row.addStretch()
        layout.addLayout(row)

    def _interval(self):
        self.timer.setInterval((1000, 2000, 5000)[self.interval.currentIndex()])

    def _toggle(self):
        if self.timer.isActive():
            self.shutdown()
            return
        self.timer.start()
        self.toggle.setText("停止预览")
        self.status.setText("正在读取设备画面…")
        self._grab()

    def _grab(self):
        # 未完成时跳过本次，不让截屏进程积压。多设备未选择时由 ADB 拒绝。
        if self.preview.state() != QProcess.NotRunning:
            return
        try:
            cmd = self.adb._build_cmd(["exec-out", "screencap", "-p"])
            self.limit.start(10000)
            self.preview.start(cmd[0], cmd[1:])
        except Exception as exc:
            self.shutdown()
            self.status.setText(str(exc))

    def _timeout(self):
        self.shutdown()
        self.status.setText("画面读取超时，请检查 USB 或无线连接。")

    def _error(self, error):
        if error == QProcess.FailedToStart:
            self.shutdown()
            self.status.setText(self.preview.errorString())

    def _received(self, code, _state):
        self.limit.stop()
        data = self.preview.readAllStandardOutput()
        err = bytes(self.preview.readAllStandardError()).decode("utf8", "replace")
        if not self.timer.isActive():
            return
        if not code and not data and not err:
            # 头显休眠时 screencap 常返回空数据，保留定时器以便唤醒后恢复。
            self.frame = QPixmap()
            self.save.setEnabled(False)
            self.canvas.setText("等待头显画面")
            self.status.setText("设备返回空画面，请唤醒并佩戴头显。预览将自动重试。")
            return
        if code or not self.frame.loadFromData(data, "PNG"):
            self.shutdown()
            self.status.setText(err.strip()[:250] or "未获得有效画面，请确认已连接、授权并唤醒头显。")
            return
        self.save.setEnabled(True)
        self._paint()
        self.status.setText(f"{self.frame.width()} × {self.frame.height()}    /    最近更新  {datetime.now():%H:%M:%S}")

    def _image(self):
        # 双目画面只按中线裁切，避免写死不同固件的输出分辨率。
        index = self.crop.currentIndex()
        w = self.frame.width() // 2
        return self.frame.copy((index - 1) * w, 0, w, self.frame.height()) if index else self.frame

    def _paint(self):
        if not self.frame.isNull():
            self.canvas.setPixmap(self._image().scaled(self.canvas.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._paint()

    def _save(self):
        # 打开对话框前锁定用户点击时的画面。
        image = self._image()
        path, _ = QFileDialog.getSaveFileName(self, "保存画面", f"quest-{datetime.now():%Y%m%d-%H%M%S}.png", "PNG (*.png)")
        if path:
            self.status.setText("已保存 " + path if image.save(path, "PNG") else "保存失败")

    def _choose(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择官方 scrcpy", "", "scrcpy (scrcpy.exe)")
        if path:
            self.settings.setValue("executable", path)
            self.status.setText("已选择 " + path)

    def _launch(self, record=False):
        # 优先使用用户选择的程序，再查找项目自带的官方 Windows 发行版。
        root = Path(__file__).resolve().parents[2] / "runtime" / "scrcpy"
        bundled = next(root.glob("scrcpy-win64-*/scrcpy.exe"), None)
        path = self.settings.value("executable", "") or (str(bundled) if bundled else shutil.which("scrcpy.exe"))
        if not path or not Path(path).is_file():
            self.status.setText("高清投屏需要 scrcpy 2.0 或更新版。下载并解压 Windows 版后，选择 scrcpy.exe。")
            return
        args = ["--no-control", "--max-size", self.resolution.currentText().split()[0]]
        if self.full.isChecked():
            args.append("--fullscreen")
        if self.floating.isChecked():
            args.append("--always-on-top")
        if self.crop.currentIndex():
            # 使用当前会话实际返回的双眼画面尺寸，未采到图像时不猜分辨率。
            if self.frame.isNull():
                self.status.setText("请先开启预览，获取双眼画面尺寸后再裁切投屏。")
                return
            width = self.frame.width() // 2
            offset = (self.crop.currentIndex() - 1) * width
            args.append(f"--crop={width}:{self.frame.height()}:{offset}:0")
        if self.adb.serial:
            args.extend(["--serial", self.adb.serial])
        args.extend(["--max-fps", self.fps.currentText().split()[0],
                     "--video-bit-rate", self.bitrate.currentText().split()[0] + "M"])
        if not self.sound.isChecked():
            args.append("--no-audio")
        if record:
            target, _ = QFileDialog.getSaveFileName(
                self, "保存高清录制", f"quest-{datetime.now():%Y%m%d-%H%M%S}.mp4",
                "MP4 (*.mp4);;Matroska (*.mkv)")
            if not target:
                return
            if Path(target).suffix.lower() not in (".mp4", ".mkv") or Path(target).exists():
                self.status.setText("请使用尚不存在的 MP4 或 MKV 文件名，避免覆盖已有录制。")
                return
            args.append("--record=" + target)
        # 复用当前 ADB，独立窗口关闭时由 scrcpy 自行释放设备端资源。
        proc = QProcess()
        env = QProcessEnvironment.systemEnvironment()
        try:
            env.insert("ADB", self.adb.resolve_adb())
        except Exception as exc:
            self.status.setText(str(exc))
            return
        proc.setProcessEnvironment(env)
        proc.setProgram(path)
        proc.setArguments(args)
        proc.setWorkingDirectory(str(Path(path).parent))
        result = proc.startDetached()
        started = result[0] if isinstance(result, tuple) else result
        if started:
            self.shutdown()
        self.status.setText("已启动独立进程，请在投屏窗口检查连接。" if started else proc.errorString())
        if record and started:
            self.status.setText("已请求录制，关闭投屏窗口后请核对文件 " + target)

    def on_shown(self):
        # 仅在用户主动开始时读取画面。
        pass

    def hideEvent(self, event):
        self.shutdown()
        super().hideEvent(event)

    def shutdown(self):
        self.timer.stop()
        self.limit.stop()
        if self.preview.state() != QProcess.NotRunning:
            self.preview.kill()
        self.frame = QPixmap()
        self.save.setEnabled(False)
        self.toggle.setText("开始预览")
        self.canvas.setText("等待预览   /   画面仅在本机显示")
        self.status.setText("内置预览已停止")

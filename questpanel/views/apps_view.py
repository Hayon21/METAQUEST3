"""应用与文件管理页面（Apps & Files）。

功能：
- 应用列表：查看已安装应用（含未知来源），启动/停止/卸载
- 文件传输：简化的推/拉文件
- 截图与录屏：一键捕获头显画面

操作都走后台线程，避免阻塞 UI。高风险操作（卸载）带二次确认。
"""

from __future__ import annotations

import os
from threading import Event
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QComboBox
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import QObject, QPoint, QRunnable, QSaveFile, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QMenu, QMessageBox, QProgressBar, QPushButton, QSplitter, QVBoxLayout, QWidget,
)

from core.adb_service import AdbService
from services.app_service import AppInfo


# ---------------------------------------------------------------- 后台任务

class _AppSignals(QObject):
    """应用/文件操作信号。"""

    apps_loaded = Signal(object)      # List[AppInfo]
    op_result = Signal(str, bool)     # (消息, 是否成功)
    push_result = Signal(str, bool)   # 推送独立结束信号，避免其他任务收起进度条
    install_result = Signal(str, bool)  # 安装结束后刷新包列表
    conflict = Signal(object)
    detail = Signal(str, str)
    push_progress = Signal(int, str)  # (进度百分比, 文件名) 文件推送实时进度
    push_rate = Signal(float, str)    # (速率MB/s, 文件名) 推送完成后的实际速率
    dir_listed = Signal(object, str)  # (目录条目列表, 当前设备路径) 设备目录浏览
    dev_op_result = Signal(str, bool) # (消息, 是否成功) 设备端删除/复制/移动


class _ListAppsTask(QRunnable):
    """后台拉取应用列表。"""

    def __init__(self, app_service, signal: _AppSignals):
        super().__init__()
        self._service = app_service
        self._signal = signal
        self.setAutoDelete(True)

    def run(self) -> None:
        """后台拉取应用列表；窗口关闭后信号源可能已失效，安全忽略。"""
        try:
            apps = self._service.list_apps(include_system=True)
            self._emit_safe(apps)
        except Exception:
            self._emit_safe([])

    def _emit_safe(self, apps) -> None:
        """安全发射信号：信号源若已被回收（窗口关闭），静默忽略。"""
        try:
            self._signal.apps_loaded.emit(apps)
        except RuntimeError:
            pass  # 窗口已关闭，信号源被回收


class _DeviceDirTask(QRunnable):
    """后台拉取设备目录列表（区分目录/文件）。"""

    def __init__(self, app_service, signal: _AppSignals, remote_path: str):
        super().__init__()
        self._service = app_service
        self._signal = signal
        self._remote_path = remote_path
        self.setAutoDelete(True)

    def run(self) -> None:
        """后台列目录并回传；窗口关闭后安全忽略。"""
        try:
            entries = self._service.list_remote_dir_parsed(self._remote_path)
        except Exception:
            entries = []
        try:
            self._signal.dir_listed.emit(entries, self._remote_path)
        except RuntimeError:
            pass  # 窗口已关闭，信号源被回收


class _DevOpTask(QRunnable):
    """后台执行设备端文件操作（删除/复制/移动）。"""

    def __init__(self, app_service, signal: _AppSignals, action: str, args):
        super().__init__()
        self._service = app_service
        self._signal = signal
        self._action = action
        self._args = args
        self.setAutoDelete(True)

    def run(self) -> None:
        """执行设备端操作并回传结果；窗口关闭后安全忽略。"""
        result, msg = False, ""
        try:
            if self._action == "delete":
                result, msg = self._service.delete_remote(self._args[0])
            elif self._action == "copy":
                result, msg = self._service.copy_remote(self._args[0], self._args[1])
            elif self._action == "move":
                result, msg = self._service.move_remote(self._args[0], self._args[1])
            elif self._action == "rename":
                result, msg = self._service.rename_remote(self._args[0], self._args[1])
        except Exception as exc:
            msg = f"操作失败: {exc}"
        try:
            self._signal.dev_op_result.emit(msg, result)
        except RuntimeError:
            pass  # 窗口已关闭，信号源被回收


class _OpTask(QRunnable):
    """后台执行单个操作（启动/停止/卸载/推/拉/截图）。"""

    def __init__(self, signal: _AppSignals, action: str, args):
        super().__init__()
        self._signal = signal
        self._action = action
        self._args = args
        self.setAutoDelete(True)

    def run(self) -> None:
        result, msg = False, ""
        try:
            service = self._args[0]
            if self._action == "launch":
                pkg = self._args[1]
                result = service.launch_by_monkey(pkg) or service.launch_app(pkg)
                msg = f"启动 {pkg}" if result else f"启动 {pkg} 失败"
            elif self._action == "stop":
                pkg = self._args[1]
                result = service.stop_app(pkg)
                msg = f"已停止 {pkg}" if result else f"停止 {pkg} 失败"
            elif self._action == "uninstall":
                pkg = self._args[1]
                result = service.uninstall_app(pkg)
                msg = f"已卸载 {pkg}" if result else f"卸载 {pkg} 失败"
            elif self._action == "push":
                local, remote = self._args[1], self._args[2]
                result = service.push_file(local, remote)
                msg = f"已推送 {os.path.basename(local)}" if result else "推送失败"
            elif self._action == "push_any":
                # 文件/目录统一走 push_any_file（流式进度 + 空间预检）
                local, remote = self._args[1], self._args[2]
                name = os.path.basename(local.rstrip("/\\")) or "folder"

                def _on_start() -> None:
                    try:
                        self._signal.push_progress.emit(0, name)
                    except RuntimeError:
                        pass  # 窗口已关闭

                def _on_progress(pct: int) -> None:
                    try:
                        self._signal.push_progress.emit(pct, name)
                    except RuntimeError:
                        pass  # 窗口已关闭

                def _on_rate(mbps: float) -> None:
                    try:
                        self._signal.push_rate.emit(mbps, name)
                    except RuntimeError:
                        pass  # 窗口已关闭

                result, msg = service.push_any_file(
                    local, remote, on_progress=_on_progress,
                    on_start=_on_start, on_rate=_on_rate)
            elif self._action == "install":
                results = service.install_apks(self._args[1])
                if not results:
                    result, msg = False, "目录下没有 .apk 文件"
                else:
                    lines = []
                    for fname, ok, detail in results:
                        lines.append(f"{'✅' if ok else '❌'} {fname} — {detail}")
                    ok_count = sum(1 for _n, ok, _d in results if ok)
                    result = ok_count == len(results)
                    msg = f"安装完成：{ok_count}/{len(results)} 成功\n" + "\n".join(lines)
            elif self._action == "pull":
                remote, local = self._args[1], self._args[2]
                result = service.pull_file(remote, local)
                msg = f"已拉取到 {local}" if result else "拉取失败"
            elif self._action == "screenshot":
                remote = self._args[1]
                path = service.capture_screenshot(remote)
                result = bool(path)
                msg = f"截图已保存: {path}" if result else "截图失败"
            elif self._action == "record":
                # 调用真正的录屏接口，避免写入扩展名为 mp4 的截图。
                path = service.screenrecord(duration_s=15, remote_path=self._args[1])
                result = bool(path)
                msg = f"录屏已保存: {path}" if result else "录屏失败"
        except Exception as exc:
            msg = f"操作失败: {exc}"
        try:
            if self._action in ("push", "push_any"):
                self._signal.push_result.emit(msg, result)
            elif self._action == "install":
                self._signal.install_result.emit(msg, result)
            else:
                self._signal.op_result.emit(msg, result)
        except RuntimeError:
            pass  # 窗口已关闭，信号源被回收


class PackageJob(QRunnable):
    """按清单顺序安装，失败项留给任务中心重试。"""

    def __init__(self, view, paths, backup=None, include_files=False):
        super().__init__()
        self._args = (view.ctx.apps, paths)
        self.backup = backup
        self.include_files = include_files
        self.signals = view._signals
        self.cancel = Event()
        self.pending = paths.copy()
        self.tasks = getattr(view.ctx, "tasks", None)
        if self.tasks:
            self.key = self.tasks.begin("备份 APK" if backup else "安装应用", self.cancel.set,
                lambda: view._backup(backup, paths[0], include_files) if backup else view._confirm_install(self.pending.copy()))

    def confirm(self, detail):
        """后台等待主线程确认，超时和取消均拒绝。"""
        request = [detail, Event(), False]
        self.signals.conflict.emit(request)
        for _ in range(600):
            if self.cancel.is_set():
                return False
            if request[1].wait(0.2):
                return request[2]
        return False

    def run(self):
        service, paths = self._args
        lines = []
        for i, path in enumerate(paths):
            if self.cancel.is_set():
                lines.append("已取消后续操作")
                break
            if self.tasks:
                self.tasks.update(self.key, 100 * i / len(paths), os.path.basename(path))
            try:
                if self.backup:
                    output = service.backup_apks(path, self.backup, self.cancel.is_set, self.include_files)
                else:
                    output = service.install_bundle(path, self.confirm, self.cancel.is_set)
                self.pending.remove(path)
                lines.append("完成 " + output)
            except Exception as exc:
                lines.append(f"{os.path.basename(path)}：{exc}")
        ok = not self.pending
        msg = "\n".join(lines)
        if self.tasks:
            self.tasks.finish(self.key, ok, msg)
        if self.backup:
            self.signals.op_result.emit(msg, ok)
        else:
            self.signals.install_result.emit(f"安装完成 {len(paths)-len(self.pending)}/{len(paths)}\n{msg}", ok)


class PackageDetail(QRunnable):
    """仅查询选中的应用，避免逐个扫描全机。"""
    def __init__(self, view, package):
        super().__init__()
        self.service, self.signals, self.package = view.ctx.apps, view._signals, package

    def run(self):
        try:
            text = self.service.package_detail(self.package)
        except Exception as exc:
            text = str(exc)
        self.signals.detail.emit(self.package, text)


class AppsView(QWidget):
    """应用与文件管理页面。"""

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self._pool = QThreadPool.globalInstance()
        self._signals = _AppSignals()
        self._signals.apps_loaded.connect(self._on_apps_loaded)
        self._signals.op_result.connect(self._on_op_result)
        self._signals.push_result.connect(self._on_push_result)
        self._signals.install_result.connect(self._on_install_result)
        self._signals.conflict.connect(self._conflict)
        self._signals.detail.connect(self._detail)
        self.settings = QSettings("QuestPanel", "Applications")
        self.favorites = set(self.settings.value("favorites", [], type=list))
        self._signals.push_progress.connect(self._on_push_progress)
        self._signals.push_rate.connect(self._on_push_rate)
        self._signals.dir_listed.connect(self._on_dir_listed)
        self._signals.dev_op_result.connect(self._on_dev_op_result)
        self._apps: List[AppInfo] = []
        self._visible_apps: List[AppInfo] = []
        self.setAcceptDrops(True)
        self._push_size_bytes: int = 0  # 当前文件推送的字节数（进度槽显示用）
        self._device_dir: str = "/storage/emulated/0"  # 设备目录浏览器当前路径
        self._build_ui()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)

        title = QLabel("应用与文件管理")
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        lay.addWidget(title)

        splitter = QSplitter(Qt.Horizontal)
        lay.addWidget(splitter, stretch=1)

        # ---- 左：应用列表
        left = QWidget()
        lv = QVBoxLayout(left)
        toolbar = QHBoxLayout()
        self.filter_edit = QLineEdit()
        # 拖入 APK 时交给页面处理，避免文件路径被输入框吞掉。
        self.filter_edit.setAcceptDrops(False)
        self.filter_edit.setPlaceholderText("筛选应用…")
        self.filter_edit.textChanged.connect(self._filter_apps)
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(self._refresh_apps)
        self.export_btn = QPushButton("导出 CSV")
        self.export_btn.setToolTip("导出当前筛选结果")
        self.export_btn.setEnabled(False)
        self.export_btn.clicked.connect(self._export_apps)
        toolbar.addWidget(self.filter_edit)
        toolbar.addWidget(self.refresh_btn)
        toolbar.addWidget(self.export_btn)
        lv.addLayout(toolbar)
        # 收藏保存在当前用户的本机配置。
        tools = QHBoxLayout()
        self.app_kind = QComboBox()
        self.app_kind.addItems(["全部应用", "第三方", "系统应用", "我的收藏"])
        self.app_kind.currentIndexChanged.connect(self._filter_apps)
        tools.addWidget(self.app_kind, 1)
        for caption, action in (("☆ 收藏", self._favorite), ("备份", lambda: self._backup()),
                                ("封面", self._cover)):
            btn = QPushButton(caption)
            btn.clicked.connect(action)
            tools.addWidget(btn)
        lv.addLayout(tools)

        self.app_list = QListWidget()
        from PySide6.QtCore import QSize
        self.app_list.setIconSize(QSize(68, 46))
        self.app_list.setStyleSheet("QListWidget::item {padding:7px;border-radius:6px;}")
        self.app_list.setSpacing(3)
        self.app_list.setUniformItemSizes(True)
        self.app_list.currentRowChanged.connect(self._on_app_selected)
        lv.addWidget(self.app_list)

        # 操作按钮
        op_row = QHBoxLayout()
        self.launch_btn = QPushButton("启动")
        self.launch_btn.clicked.connect(lambda: self._run_app_op("launch"))
        self.stop_btn = QPushButton("停止")
        self.stop_btn.clicked.connect(lambda: self._run_app_op("stop"))
        self.uninstall_btn = QPushButton("卸载")
        self.uninstall_btn.clicked.connect(lambda: self._run_app_op("uninstall"))
        op_row.addWidget(self.launch_btn)
        op_row.addWidget(self.stop_btn)
        op_row.addWidget(self.uninstall_btn)
        op_row.addStretch(1)
        lv.addLayout(op_row)
        splitter.addWidget(left)

        # ---- 右：文件管理
        right = QWidget()
        rv = QVBoxLayout(right)
        fhead = QLabel("文件传输")
        fhead.setStyleSheet("font-weight: bold;")
        rv.addWidget(fhead)

        row1 = QHBoxLayout()
        self.local_path = QLineEdit()
        self.local_path.setAcceptDrops(False)
        self.local_path.setPlaceholderText("本地文件 / 目录路径…")
        self.browse_btn = QPushButton("选文件")
        self.browse_btn.clicked.connect(self._browse_local)
        self.browse_dir_btn = QPushButton("选目录")
        self.browse_dir_btn.clicked.connect(self._browse_dir)
        row1.addWidget(self.local_path, stretch=1)
        row1.addWidget(self.browse_btn)
        row1.addWidget(self.browse_dir_btn)
        rv.addLayout(row1)

        # 设备目录浏览器：进入哪个文件夹，该文件夹就是推送目标目录
        shortcuts = QHBoxLayout()
        shortcuts.addWidget(QLabel("推送目标"), 1)
        # 路径与下方截图和录屏操作的输出目录一致。
        for caption, folder in (("下载", "Download"), ("截图", "Pictures"), ("录像", "Movies")):
            button = QPushButton(caption)
            path = f"/storage/emulated/0/{folder}"
            button.setToolTip(f"打开 {path}")
            button.clicked.connect(lambda checked=False, p=path: self._load_device_dir(p))
            shortcuts.addWidget(button)
        rv.addLayout(shortcuts)
        dev_nav = QHBoxLayout()
        self.dev_up_btn = QPushButton("⬆ 上级")
        self.dev_up_btn.clicked.connect(self._dev_go_up)
        self.dev_path_label = QLabel("/storage/emulated/0")
        self.dev_path_label.setWordWrap(True)
        self.dev_path_label.setMinimumWidth(0)
        dev_nav.addWidget(self.dev_up_btn)
        dev_nav.addWidget(self.dev_path_label, stretch=1)
        rv.addLayout(dev_nav)
        self.dev_list = QListWidget()
        self.dev_list.itemClicked.connect(self._dev_item_clicked)
        # 支持多选 + 右键菜单（删除/复制/移动）
        self.dev_list.setSelectionMode(QListWidget.ExtendedSelection)
        self.dev_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.dev_list.customContextMenuRequested.connect(self._dev_context_menu)
        self.dev_list.setMaximumHeight(180)
        rv.addWidget(self.dev_list)

        row2 = QHBoxLayout()
        self.push_btn = QPushButton("推送到头显")
        self.push_btn.clicked.connect(lambda: self._run_file_op("push_any"))
        self.pull_btn = QPushButton("从头显拉取")
        self.pull_btn.clicked.connect(lambda: self._run_file_op("pull"))
        row2.addWidget(self.push_btn)
        row2.addWidget(self.pull_btn)
        row2.addStretch(1)
        rv.addLayout(row2)

        # 统一推送进度（文件/目录均实时回进度）
        self.push_bar = QProgressBar()
        self.push_bar.setRange(0, 100)
        self.push_bar.setValue(0)
        self.push_bar.setVisible(False)
        rv.addWidget(self.push_bar)
        self.push_label = QLabel("")
        self.push_label.setWordWrap(True)
        self.push_label.setVisible(False)
        rv.addWidget(self.push_label)

        # ---- APK 安装区
        apk_head = QLabel("拖入 APK 或 ZIP（单 APK + OBB），确认后安装")
        apk_head.setWordWrap(True)
        rv.addWidget(apk_head)
        apk_row = QHBoxLayout()
        self.install_btn = QPushButton("📦 安装 APK")
        self.install_btn.clicked.connect(self._install_apk)
        self.install_dir_btn = QPushButton("📦 批量安装目录")
        self.install_dir_btn.clicked.connect(self._install_apk_dir)
        apk_row.addWidget(self.install_btn)
        apk_row.addWidget(self.install_dir_btn)
        apk_row.addStretch(1)
        rv.addLayout(apk_row)

        # 截图录屏
        cap_row = QHBoxLayout()
        self.shot_btn = QPushButton("📸 截图")
        self.shot_btn.clicked.connect(self._capture_screenshot)
        self.record_btn = QPushButton("🎬 录屏 15s")
        self.record_btn.clicked.connect(self._record_screen)
        cap_row.addWidget(self.shot_btn)
        cap_row.addWidget(self.record_btn)
        rv.addLayout(cap_row)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        rv.addWidget(self.status_label)
        rv.addStretch(1)
        splitter.addWidget(right)

        splitter.setSizes([500, 400])

    # ------------------------------------------------------------------ 应用列表

    def _refresh_apps(self) -> None:
        """后台刷新应用列表。"""
        self._pool.start(_ListAppsTask(self.ctx.apps, self._signals))

    @Slot(object)
    def _on_apps_loaded(self, apps: List[AppInfo]) -> None:
        """应用列表加载完成。"""
        self._apps = apps
        self._filter_apps()

    def _filter_apps(self) -> None:
        """按筛选词过滤并刷新列表（筛选同时匹配包名/名称/中文用途）。"""
        kw = self.filter_edit.text().strip().lower()
        self.app_list.clear()
        self._visible_apps.clear()
        for app in self._apps:
            kind = self.app_kind.currentIndex()
            if ((kind == 1 and app.is_system) or (kind == 2 and not app.is_system)
                    or (kind == 3 and app.package not in self.favorites)):
                continue
            if kw and kw not in app.package.lower() and kw not in app.label.lower() \
                   and kw not in app.description.lower():
                continue
            suffix = "  [系统]" if app.is_system else ""
            self._visible_apps.append(app)
            desc = app.description or "用途未收录"
            star = "★ " if app.package in self.favorites else ""
            code = f"  ·  构建 {app.version}" if app.version else ""
            self.app_list.addItem(f"{star}{app.display_name}{suffix}\n{desc}{code}")
            self.app_list.item(self.app_list.count() - 1).setToolTip(app.package)
            # 自选游戏封面只保存本机路径，不向第三方查询安装清单。
            cover = self.settings.value("covers/" + app.package, "")
            if cover and os.path.isfile(cover):
                from PySide6.QtGui import QIcon
                self.app_list.item(self.app_list.count() - 1).setIcon(QIcon(cover))
        self.export_btn.setEnabled(bool(self._visible_apps))

    def _export_apps(self) -> None:
        """保存筛选快照，写入失败时保留已有文件。"""
        apps = self._visible_apps.copy()
        path, _ = QFileDialog.getSaveFileName(self, "导出当前应用列表", "quest-apps.csv",
                                              "CSV 文件 (*.csv)")
        if not path:
            return
        output = QSaveFile(path)
        data = self.ctx.apps.apps_csv(apps)
        if (not output.open(QSaveFile.WriteOnly) or output.write(data) != len(data)
                or not output.commit()):
            QMessageBox.warning(self, "导出失败", output.errorString())
            return
        self.status_label.setText(f"已导出 {len(apps)} 个应用到 {path}")

    def _on_app_selected(self, row: int) -> None:
        """选中应用时在状态栏展示完整用途描述。"""
        if 0 <= row < len(self._visible_apps):
            app = self._visible_apps[row]
            self._pool.start(PackageDetail(self, app.package))
            self.status_label.setText(
                f"已选中: {app.package}\n用途: {app.description or '（未收录）'}")

    @Slot(str, str)
    def _detail(self, package, text):
        """避免迟到的详情覆盖其他应用。"""
        if package == self._selected_pkg():
            self.status_label.setText(text)

    def _favorite(self):
        """切换收藏并立即同步筛选。"""
        package = self._selected_pkg()
        if package:
            self.favorites.symmetric_difference_update([package])
            self.settings.setValue("favorites", sorted(self.favorites))
            self._filter_apps()

    def _cover(self):
        """为当前应用指定本机封面。"""
        pkg = self._selected_pkg()
        if not pkg:
            self.status_label.setText("请先选择应用")
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择封面", "", "封面 (*.jpg *.jpeg *.png *.webp)")
        if path:
            self.settings.setValue("covers/" + pkg, path)
            self._filter_apps()

    def _backup(self, folder=None, package=None, include_files=None):
        """可选备份设备允许读取的应用共享目录。"""
        package = package or self._selected_pkg()
        if not package:
            self.status_label.setText("请先选择应用")
            return
        if include_files is None:
            answer = QMessageBox.question(self, "备份范围",
                "同时复制可读取的 Android/obb 和 Android/data 目录？可能包含个人存档，占用较大空间。选择否仅复制 APK 和分包。",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.No)
            if answer == QMessageBox.Cancel:
                return
            include_files = answer == QMessageBox.Yes
        folder = folder or QFileDialog.getExistingDirectory(self, "选择本地备份目录")
        if folder:
            self._pool.start(PackageJob(self, [package], folder, include_files))

    @Slot(object)
    def _conflict(self, request):
        """冲突时默认跳过，只有明确确认才能覆盖。"""
        request[2] = QMessageBox.question(self, "确认覆盖", "以下项目已存在，是否覆盖？\n" + request[0],
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes
        request[1].set()

    def _selected_pkg(self) -> Optional[str]:
        """获取当前选中应用的包名。"""
        row = self.app_list.currentRow()
        # 操作目标直接取自筛选数据，不依赖展示文本的标点。
        return self._visible_apps[row].package if 0 <= row < len(self._visible_apps) else None

    # ------------------------------------------------------------------ 操作

    def _run_app_op(self, op: str) -> None:
        """启动/停止/卸载当前选中应用。"""
        pkg = self._selected_pkg()
        if not pkg:
            self.status_label.setText("请先在列表中选择应用")
            return
        if op == "uninstall":
            ret = QMessageBox.question(self, "确认卸载",
                                       f"确定卸载 {pkg}？此操作不可轻易撤销。")
            if ret != QMessageBox.Yes:
                return
        self._pool.start(_OpTask(self._signals, op, (self.ctx.apps, pkg)))

    def _run_file_op(self, op: str) -> None:
        """推/拉文件。

        目标目录 = 设备目录浏览器当前所在文件夹（self._device_dir）。
        """
        local = self.local_path.text().strip()
        # 当前所在设备目录即目标目录（真实路径交给服务层归一化）
        remote = self._device_dir
        if op in ("push", "push_any") and not local:
            self.status_label.setText("请选择本地文件或目录")
            return
        if op == "pull":
            # 只拉取选中项，显式选择保存目录，避免误拉整个存储根目录。
            selected = self._dev_selected_remote()
            if len(selected) != 1:
                self.status_label.setText("请在设备列表中选择一个文件或目录")
                return
            folder = QFileDialog.getExistingDirectory(self, "选择拉取保存目录")
            if not folder:
                return
            remote = selected[0]
            if os.path.lexists(os.path.join(folder, remote.rsplit("/", 1)[-1])):
                self.status_label.setText("本地已存在同名项目，请另选目录")
                return
            self._pool.start(_OpTask(self._signals, op, (self.ctx.apps, remote, folder)))
            return
        # 进度条只对应一个推送任务。
        self.push_btn.setEnabled(False)
        # 与影音和安装共用任务入口，后台回调仍通过 Qt 信号到达此页。
        if hasattr(self.ctx, "tasks"):
            self._push_job = self.ctx.tasks.begin("文件推送 · " + os.path.basename(local))
        # 推送前先显示文件大小并亮起进度条
        if op in ("push", "push_any") and os.path.isfile(local):
            try:
                self._push_size_bytes = os.path.getsize(local)
            except OSError:
                self._push_size_bytes = 0
            self.push_bar.setValue(0)
            self.push_bar.setVisible(True)
            self.push_label.setVisible(True)
            self.push_label.setText(f"准备推送到 {self._device_dir_display()}…")
        self._pool.start(_OpTask(self._signals, op, (self.ctx.apps, local, remote)))

    def _capture_screenshot(self) -> None:
        """截取头显画面。"""
        # 每次采集使用独立名称，避免覆盖之前的截图或录像。
        remote = f"/sdcard/Pictures/questpanel_{datetime.now():%Y%m%d_%H%M%S_%f}.png"
        self._pool.start(_OpTask(self._signals, "screenshot", (self.ctx.apps, remote)))

    def _record_screen(self) -> None:
        """录屏 15 秒。"""
        remote = f"/sdcard/Movies/questpanel_{datetime.now():%Y%m%d_%H%M%S_%f}.mp4"
        # 录屏是长操作，独立线程执行
        self._pool.start(_OpTask(self._signals, "record", (self.ctx.apps, remote)))

    def _browse_local(self) -> None:
        """选择本地文件。"""
        path, _ = QFileDialog.getOpenFileName(self, "选择文件")
        if path:
            self.local_path.setText(path)

    def _browse_dir(self) -> None:
        """选择本地目录。"""
        path = QFileDialog.getExistingDirectory(self, "选择目录")
        if path:
            self.local_path.setText(path)

    def _install_apk(self) -> None:
        """多选和拖放使用相同的确认步骤。"""
        paths, _ = QFileDialog.getOpenFileNames(self, "选择安装包", "", "安装包 (*.apk *.zip)")
        if paths:
            self._confirm_install(paths)

    def _install_apk_dir(self) -> None:
        """选择目录并批量安装其中的 APK。"""
        path = QFileDialog.getExistingDirectory(self, "选择 APK 目录")
        if not path:
            return
        try:
            self._confirm_install(sorted(str(p) for p in Path(path).iterdir()
                                         if p.suffix.lower() == ".apk" and p.is_file()))
        except OSError as exc:
            QMessageBox.warning(self, "无法读取目录", str(exc))

    def _drop_paths(self, event) -> List[str]:
        """仅允许本地 APK，混入其他格式时整批拒绝。"""
        urls = event.mimeData().urls()
        if (not self.install_btn.isEnabled() or not urls or
                not all(u.isLocalFile() and u.toLocalFile().lower().endswith((".apk", ".zip"))
                        for u in urls)):
            return []
        return list(dict.fromkeys(u.toLocalFile() for u in urls))

    def dragEnterEvent(self, event) -> None:
        """仅提示复制动作，确保拖放不会移除本地源文件。"""
        if event.possibleActions() & Qt.CopyAction and self._drop_paths(event):
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        """拖放后展示清单，取消不会提交后台任务。"""
        paths = self._drop_paths(event)
        if not paths or not event.possibleActions() & Qt.CopyAction:
            event.ignore()
            return
        event.setDropAction(Qt.CopyAction)
        event.accept()
        self._confirm_install(paths)

    def _confirm_install(self, paths: List[str]) -> None:
        """确认具体文件清单，默认取消，防止重复提交。"""
        if not self.install_btn.isEnabled():
            return
        if not paths or not all(os.path.isfile(p) and p.lower().endswith((".apk", ".zip")) for p in paths):
            self.status_label.setText("未找到有效的 APK 文件，请重新选择")
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("确认安装")
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(f"将安装 {len(paths)} 个 APK，可能覆盖已有版本。请确认来源可信。")
        summary = "\n".join(os.path.basename(p) for p in paths[:5])
        dialog.setInformativeText(summary + ("\n完整清单见详细信息" if len(paths) > 5 else ""))
        dialog.setDetailedText("\n".join(paths))
        dialog.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
        dialog.setDefaultButton(QMessageBox.Cancel)
        if dialog.exec() != QMessageBox.Ok:
            return
        self.install_btn.setEnabled(False)
        self.install_dir_btn.setEnabled(False)
        self.status_label.setText(f"正在安装 {len(paths)} 个 APK…")
        self.install_job = PackageJob(self, paths)
        self._pool.start(self.install_job)

    @Slot(str, bool)
    def _on_install_result(self, msg: str, ok: bool) -> None:
        """批量安装可能部分成功，因此即使报错也重新读取列表。"""
        self.install_btn.setEnabled(True)
        self.install_dir_btn.setEnabled(True)
        self._refresh_apps()
        self.status_label.setText(msg.splitlines()[0])
        dialog = QMessageBox(self)
        dialog.setWindowTitle("安装完成" if ok else "安装存在失败项")
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(msg.splitlines()[0])
        dialog.setDetailedText(msg)
        dialog.exec()

    # ------------------------------------------------------------------ 设备目录浏览

    def _load_device_dir(self, path: str) -> None:
        """后台加载设备目录列表，并把当前所在目录设为推送目标。"""
        self.dev_list.clear()
        self.dev_list.addItem("加载中…")
        self.dev_path_label.setText(path)
        self._device_dir = path
        self._pool.start(_DeviceDirTask(self.ctx.apps, self._signals, path))

    @Slot(object, str)
    def _on_dir_listed(self, entries, path: str) -> None:
        """设备目录列表加载完成，渲染目录树。"""
        if path != self._device_dir:
            return  # 过期请求（用户已切换目录），忽略
        self.dev_list.clear()
        # 顶部加"返回上级"项（根目录不加）
        if path.rstrip("/") != "/storage/emulated/0":
            self.dev_list.addItem("⬆ .. （返回上级）")
        for e in entries:
            if e["is_parent"]:
                continue
            icon = "📁" if e["is_dir"] else "📄"
            self.dev_list.addItem(f"{icon} {e['name']}")
        # 底部提示当前目标目录
        self.status_label.setText(f"目标目录：{self._device_dir_display()}")

    def _dev_item_clicked(self, item) -> None:
        """点击设备目录项：目录则进入（当前所在文件夹即目标目录），文件仅提示。"""
        text = item.text()
        if text.startswith("⬆"):
            self._dev_go_up()
            return
        # 去掉图标前缀，取名称
        name = text.split(" ", 1)[-1]
        if not name:
            return
        if text.startswith("📁"):
            new_path = self._device_dir.rstrip("/") + "/" + name
            self._load_device_dir(new_path)
        else:
            self.status_label.setText(
                f"这是文件：{name}。当前目标目录：{self._device_dir_display()}")

    def _dev_go_up(self) -> None:
        """返回上级目录。"""
        cur = self._device_dir.rstrip("/")
        if cur == "/storage/emulated/0":
            return  # 已是根目录
        parent = cur.rsplit("/", 1)[0] or "/"
        if parent.startswith("/storage/emulated/0") or parent == "/storage/emulated/0":
            self._load_device_dir(parent)

    def _device_dir_display(self) -> str:
        """把内部真实路径显示为 /sdcard 形式（更直观）。"""
        return self._device_dir.replace("/storage/emulated/0", "/sdcard", 1)

    # ------------------------------------------------------------------ 设备目录右键操作

    def _dev_selected_remote(self) -> list:
        """获取当前选中条目的设备端完整路径列表。

        跳过"返回上级"占位项。返回 [远程路径, ...]。
        """
        paths = []
        for item in self.dev_list.selectedItems():
            text = item.text()
            if not text.startswith(("📁 ", "📄 ")):
                continue
            name = text.split(" ", 1)[-1]
            if name:
                paths.append(self._device_dir.rstrip("/") + "/" + name)
        return paths

    def _dev_context_menu(self, pos: QPoint) -> None:
        """在设备目录列表项上弹右键菜单：删除/复制/移动。"""
        item = self.dev_list.itemAt(pos)
        if not item:
            return
        # 确保右键项被选中
        if not item.isSelected():
            self.dev_list.setCurrentItem(item)
        paths = self._dev_selected_remote()
        if not paths:
            return
        menu = QMenu(self)
        act_rename = None
        # 重命名仅对单选可用
        if len(paths) == 1:
            act_rename = menu.addAction("✏️ 重命名")
        act_copy = menu.addAction("📋 复制")
        act_move = menu.addAction("📦 移动")
        act_del = menu.addAction("🗑 删除")
        selected = menu.exec(self.dev_list.mapToGlobal(pos))
        if selected == act_rename:
            self._dev_rename(paths[0])
        elif selected == act_del:
            self._dev_delete(paths)
        elif selected == act_copy:
            self._dev_copy(paths)
        elif selected == act_move:
            self._dev_move(paths)

    def _dev_delete(self, paths: list) -> None:
        """删除选中项（带确认）。支持多个文件/目录。"""
        names = "、".join(p.rsplit("/", 1)[-1] for p in paths)
        ret = QMessageBox.question(
            self, "确认删除",
            f"确定删除以下项目？\n{names}\n\n此操作不可恢复！")
        if ret != QMessageBox.Yes:
            return
        for p in paths:
            self._pool.start(_DevOpTask(self.ctx.apps, self._signals, "delete", (p,)))

    def _dev_rename(self, src: str) -> None:
        """重命名选中的文件/目录。

        输入框默认清空（用户输入完整新文件名，含后缀则自行带上）。mv 直接
        用输入内容作为新文件名重命名原文件，不修改后缀、不产生备份。
        支持中文/英文/特殊字符。
        """
        old_name = src.rsplit("/", 1)[-1]
        new_name, ok = QInputDialog.getText(
            self, "重命名",
            f"原文件：{old_name}\n输入新名称（要保留 .mp4 等后缀请完整输入）：",
            text="")
        if not ok:
            return
        new_name = new_name.strip()
        if not new_name:
            self.status_label.setText("名称不能为空")
            return
        self._pool.start(
            _DevOpTask(self.ctx.apps, self._signals, "rename",
                       (src, new_name)))

    def _dev_copy(self, paths: list) -> None:
        """复制选中项到目标路径。"""
        if len(paths) == 1:
            src = paths[0]
            default = self._device_dir.rstrip("/") + "/" + src.rsplit("/", 1)[-1] + "_copy"
            dst, ok = QInputDialog.getText(
                self, "复制到", "目标完整路径：", text=default)
            if not ok or not dst.strip():
                return
            self._pool.start(
                _DevOpTask(self.ctx.apps, self._signals, "copy",
                           (src, dst.strip())))
        else:
            # 多选复制：目标必须是目录，输入目录路径后逐个复制进去
            dst, ok = QInputDialog.getText(
                self, "复制到目录", "目标目录（复制进此目录）：",
                text=self._device_dir_display())
            if not ok or not dst.strip():
                return
            dst_dir = dst.strip().rstrip("/")
            for src in paths:
                target = f"{dst_dir}/{src.rsplit('/', 1)[-1]}"
                self._pool.start(
                    _DevOpTask(self.ctx.apps, self._signals, "copy",
                               (src, target)))

    def _dev_move(self, paths: list) -> None:
        """移动选中项到目标路径。"""
        if len(paths) == 1:
            src = paths[0]
            default = self._device_dir.rstrip("/") + "/" + src.rsplit("/", 1)[-1]
            dst, ok = QInputDialog.getText(
                self, "移动到", "目标完整路径：", text=default)
            if not ok or not dst.strip():
                return
            self._pool.start(
                _DevOpTask(self.ctx.apps, self._signals, "move",
                           (src, dst.strip())))
        else:
            dst, ok = QInputDialog.getText(
                self, "移动到目录", "目标目录：",
                text=self._device_dir_display())
            if not ok or not dst.strip():
                return
            dst_dir = dst.strip().rstrip("/")
            for src in paths:
                target = f"{dst_dir}/{src.rsplit('/', 1)[-1]}"
                self._pool.start(
                    _DevOpTask(self.ctx.apps, self._signals, "move",
                               (src, target)))

    @Slot(str, bool)
    def _on_dev_op_result(self, msg: str, ok: bool) -> None:
        """设备端操作完成：提示并刷新当前目录。"""
        self.status_label.setText(msg)
        if ok:
            QMessageBox.information(self, "操作完成", msg)
            # 刷新目录列表反映删除/复制/移动结果
            self._load_device_dir(self._device_dir)
        else:
            QMessageBox.warning(self, "操作失败", msg)

    # ------------------------------------------------------------------ 文件操作

    @Slot(int, str)
    def _on_push_progress(self, pct: int, name: str) -> None:
        """实时更新文件推送进度条。

        pct=0 是传输开始阶段，显示"开始传输 + 文件大小"；后续显示百分比。
        （adb 管道模式不输出 [xx%]，进度由后台轮询设备端文件大小估算。）
        """
        self.push_bar.setValue(pct)
        if getattr(self, "_push_job", None):
            self.ctx.tasks.update(self._push_job, pct, name)
        if pct == 0:
            size = self._push_size_bytes
            if size >= 2**30:
                size_txt = f"{size / 2**30:.1f} GB"
            elif size >= 2**20:
                size_txt = f"{size / 2**20:.0f} MB"
            else:
                size_txt = f"{size / 2**10:.0f} KB"
            self.push_label.setText(f"开始传输 {name}（{size_txt}）…")
        else:
            self.push_label.setText(f"正在推送 {name} … {pct}%")

    @Slot(float, str)
    def _on_push_rate(self, mbps: float, name: str) -> None:
        """推送完成，显示实际传输速率。"""
        self.push_label.setText(f"✅ {name} 传输完成（{mbps:.1f} MB/s）")

    @Slot(str, bool)
    def _on_op_result(self, msg: str, ok: bool) -> None:
        """操作结果提示。"""
        self.status_label.setText(msg)
        if ok:
            QMessageBox.information(self, "操作完成", msg)

    @Slot(str, bool)
    def _on_push_result(self, msg: str, ok: bool) -> None:
        """推送结束后恢复按钮，切到其他页面时也要清空进度。"""
        self.push_btn.setEnabled(True)
        if getattr(self, "_push_job", None):
            self.ctx.tasks.finish(self._push_job, ok, msg)
            self._push_job = None
        self.push_bar.setVisible(False)
        self.push_label.setVisible(False)
        self.push_label.setText("")
        self._on_op_result(msg, ok)

    # ------------------------------------------------------------------ 生命周期

    def on_shown(self) -> None:
        self._refresh_apps()
        # 首次显示时加载设备根目录，供用户浏览选择目标目录
        self._load_device_dir("/storage/emulated/0")

    def shutdown(self) -> None:
        if hasattr(self, "install_job"):
            self.install_job.cancel.set()

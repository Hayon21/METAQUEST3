"""ADB 工具箱页面 —— 常用 adb 命令一键操作 + 自由命令终端。

布局：
- 上半区「一键操作」：常用操作按钮网格（重启/无线ADB/清logcat/重置电池/查信息）。
- 下半区「自由命令」：任意 shell 命令输入框 + 运行按钮 + 等宽字体输出回显区。

设计要点：与工程其它页面一致，用 QThreadPool + QRunnable + Signal 把耗时命令
放到后台线程，避免阻塞 UI。高危操作（重启设备、重置统计）带二次确认。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox, QGroupBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from core.adb_service import AdbService
from services.adb_tools_service import KEY_EVENTS, AdbToolsService


# ---------------------------------------------------------------- 格式化辅助

def _fmt_mem(info: dict) -> str:
    """把内存 dict 格式化为可读文本（KB → MB）。"""
    if not info:
        return "无法读取内存信息"
    total = info.get("MemTotal", 0) // 1024
    avail = info.get("MemAvailable", 0) // 1024
    free = info.get("MemFree", 0) // 1024
    used = total - avail
    lines = [f"内存总量: {total} MB", f"可用: {avail} MB", f"空闲: {free} MB",
             f"已用: {used} MB（{100 * used // total if total else 0}%）"]
    return "\n".join(lines)


def _fmt_disp(info: dict) -> str:
    """把显示信息 dict 格式化为可读文本。"""
    if not info:
        return "无法读取显示信息"
    res = info.get("resolution", "未知")
    density = info.get("density", "未知")
    return f"分辨率: {res}\nDPI: {density}"


def _fmt_net(info: dict) -> str:
    """把网络信息 dict 格式化为可读文本。"""
    if not info:
        return "无法读取网络信息（可能未连接 Wi-Fi）"
    ip = info.get("ip", "未知")
    gw = info.get("gateway", "未知")
    return f"IP: {ip}\n网关: {gw}"


# ---------------------------------------------------------------- 后台任务

class _AdbCmdSignals(QObject):
    """工具箱操作信号。"""

    apps_ready = Signal(object)  # 由主线程更新下拉框
    run_done = Signal(str)   # 一条完整输出文本（含命令名 + 结果）


class _AdbCmdTask(QRunnable):
    """后台执行一个工具箱操作，把输出文本回传。"""

    # 按钮动作 → (标题, 执行函数, 是否需确认)
    # 执行函数收到 AdbToolsService 实例，返回纯文本结果。
    ACTIONS = [
        ("restart", "重启设备", lambda s: ("已发送重启指令 ✅" if s.restart_device() else "重启失败"),
         True),
        ("restart_ui", "重启系统 UI", lambda s: (
            "已重启系统 UI（vrshell 自动拉起）✅" if s.restart_system_ui() else "重启失败"),
         True),
        ("wifi_on", "启用无线 ADB", lambda s: (
            f"无线 ADB 已启用: {s.enable_wireless_adb()[1]}" if s.enable_wireless_adb()[0]
            else s.enable_wireless_adb()[1]), False),
        ("wifi_off", "断开无线 ADB", lambda s: (
            "已断开无线 ADB ✅" if s.disconnect_wireless() else "断开失败"), False),
        ("clear_log", "清除 logcat", lambda s: (
            "已清空 logcat ✅" if s.clear_logcat() else "清除失败"), False),
        ("reset_batt", "重置电池统计", lambda s: (
            "已重置电池统计 ✅" if s.reset_battery_stats() else "重置失败"), True),
        ("mem", "查看内存", lambda s: _fmt_mem(s.get_memory_info()), False),
        ("disp", "查看显示", lambda s: _fmt_disp(s.get_display_info()), False),
        ("net", "查看网络", lambda s: _fmt_net(s.get_network_info()), False),
        ("adb_restart", "重启 adb 服务", lambda s: (
            f"{s.restart_adb_server()[1]}" if s.restart_adb_server()[0]
            else s.restart_adb_server()[1]), False),
    ]

    def __init__(self, service: AdbToolsService, sig: _AdbCmdSignals, action: str):
        super().__init__()
        self._svc = service
        self._sig = sig
        self._action = action
        self.setAutoDelete(True)

    def run(self) -> None:
        """执行对应动作并把结果文本发射。"""
        try:
            title, fn, _need = next(
                (t, f, n) for t, f, n in self.ACTIONS if t == self._action)
        except StopIteration:
            title, fn = self._action, lambda s: "未知操作"
        try:
            text = fn(self._svc)
        except Exception as exc:
            text = f"执行失败: {exc}"
        try:
            self._sig.run_done.emit(f"> {title}\n{text}")
        except RuntimeError:
            pass  # 窗口已关闭，信号源被回收


class _AdbCmdSignals2(QObject):
    """自由命令信号。"""

    cmd_done = Signal(str)   # 完整命令回显文本


class _AdbCmdFree(QRunnable):
    """后台执行自由 shell 命令。"""

    def __init__(self, service: AdbToolsService, sig: _AdbCmdSignals2, cmd: str):
        super().__init__()
        self._svc = service
        self._sig = sig
        self._cmd = cmd
        self.setAutoDelete(True)

    def run(self) -> None:
        result = self._svc.run_shell_command(self._cmd)
        lines = [f"$ {self._cmd}"]
        if result.stdout:
            lines.append(result.stdout.rstrip())
        if result.stderr:
            lines.append(f"[stderr] {result.stderr.rstrip()}")
        lines.append(f"[返回码 {result.returncode} · {result.duration_ms:.0f}ms]")
        try:
            self._sig.cmd_done.emit("\n".join(lines))
        except RuntimeError:
            pass  # 窗口已关闭


class _ParamTask(QRunnable):
    """后台执行带参命令（按键/应用操作）。

    执行函数 fn 收到 AdbToolsService 与位置参数，返回纯文本结果。
    """

    def __init__(self, service: AdbToolsService, sig: _AdbCmdSignals,
                 fn, title: str, args: tuple = (), need_confirm: bool = False):
        super().__init__()
        self._svc = service
        self._sig = sig
        self._fn = fn
        self._title = title
        self._args = args
        self._need = need_confirm
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            text = self._fn(self._svc, *self._args)
        except Exception as exc:
            text = f"执行失败: {exc}"
        try:
            self._sig.run_done.emit(f"> {self._title}\n{text}")
        except RuntimeError:
            pass  # 窗口已关闭，信号源被回收


# ---------------------------------------------------------------- 页面主体

class AdbToolsView(QWidget):
    """ADB 工具箱页面。"""

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self._pool = QThreadPool.globalInstance()
        self._sig = _AdbCmdSignals()
        self._sig.apps_ready.connect(self._show_apps)
        self._sig.run_done.connect(self._on_run_done)
        self._sig2 = _AdbCmdSignals2()
        self._sig2.cmd_done.connect(self._on_cmd_done)
        self._build_ui()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        title = QLabel("ADB 工具箱")
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        lay.addWidget(title)

        # ---- 一键操作
        quick_box = QGroupBox("一键操作")
        grid = QGridLayout()
        self._btn_state: dict = {}
        for idx, (_t, label, _fn, need) in enumerate(_AdbCmdTask.ACTIONS):
            btn = QPushButton(label)
            btn.clicked.connect(lambda _, a=_t: self._run_action(a))
            grid.addWidget(btn, idx // 3, idx % 3)
        grid.setSpacing(8)
        quick_box.setLayout(grid)
        lay.addWidget(quick_box)

        # ---- 按键模拟
        key_box = QGroupBox("按键模拟（遥控头显）")
        kv = QHBoxLayout(key_box)
        kv.addWidget(QLabel("按键："))
        self.key_combo = QComboBox()
        self.key_combo.addItems(list(KEY_EVENTS.keys()))
        kv.addWidget(self.key_combo)
        self.key_btn = QPushButton("📡 发送按键")
        self.key_btn.clicked.connect(self._send_key)
        kv.addWidget(self.key_btn)
        kv.addStretch(1)
        key_hint = QLabel("场景：手柄没电/失灵时，用电脑直接遥控头显回到 Home。")
        key_hint.setStyleSheet("color: #a2b6cf; font-size: 11px;")
        kv.addWidget(key_hint)
        lay.addWidget(key_box)

        # ---- 应用操作
        app_box = QGroupBox("应用操作（清理 / 内存 / 权限）")
        av = QVBoxLayout(app_box)
        app_row = QHBoxLayout()
        app_row.addWidget(QLabel("应用包名："))
        self.app_combo = QComboBox()
        self.app_combo.setEditable(True)  # 允许手动输入包名
        self.app_combo.setPlaceholderText("选择或输入应用包名…")
        app_row.addWidget(self.app_combo, stretch=1)
        self.app_refresh = QPushButton("刷新")
        self.app_refresh.clicked.connect(self._refresh_apps)
        app_row.addWidget(self.app_refresh)
        av.addLayout(app_row)

        perm_row = QHBoxLayout()
        perm_row.addWidget(QLabel("权限名："))
        self.perm_edit = QLineEdit()
        self.perm_edit.setPlaceholderText("如 android.permission.CAMERA…")
        perm_row.addWidget(self.perm_edit, stretch=1)
        av.addLayout(perm_row)

        act_row = QHBoxLayout()
        self.mem_btn = QPushButton("查看内存")
        self.mem_btn.clicked.connect(self._app_meminfo)
        self.clear_btn = QPushButton("清除数据")
        self.clear_btn.clicked.connect(self._clear_app_data)
        self.grant_btn = QPushButton("授予权限")
        self.grant_btn.clicked.connect(self._grant_perm)
        self.revoke_btn = QPushButton("撤销权限")
        self.revoke_btn.clicked.connect(self._revoke_perm)
        act_row.addWidget(self.mem_btn)
        act_row.addWidget(self.clear_btn)
        act_row.addWidget(self.grant_btn)
        act_row.addWidget(self.revoke_btn)
        act_row.addStretch(1)
        av.addLayout(act_row)
        lay.addWidget(app_box)

        # ---- 自由命令
        free_box = QGroupBox("自由命令")
        fv = QVBoxLayout(free_box)
        cmd_row = QHBoxLayout()
        self.cmd_edit = QLineEdit()
        self.cmd_edit.setPlaceholderText("输入 adb shell 命令，如 echo test、ls /sdcard …")
        self.cmd_edit.returnPressed.connect(self._run_free_cmd)
        run_btn = QPushButton("▶ 运行")
        run_btn.clicked.connect(self._run_free_cmd)
        clear_btn = QPushButton("清空")
        clear_btn.clicked.connect(lambda: self.output.clear())
        cmd_row.addWidget(self.cmd_edit, stretch=1)
        cmd_row.addWidget(run_btn)
        cmd_row.addWidget(clear_btn)
        fv.addLayout(cmd_row)

        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(2000)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.Monospace)
        self.output.setFont(mono)
        self.output.setPlaceholderText("命令输出会显示在这里…")
        fv.addWidget(self.output, stretch=1)
        lay.addWidget(free_box, stretch=1)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color: #a2b6cf;")
        lay.addWidget(self.status_label)

    # ------------------------------------------------------------------ 操作

    def _run_action(self, action: str) -> None:
        """派发一键操作，高危动作二次确认。"""
        need = next(n for _t, _l, _f, n in _AdbCmdTask.ACTIONS if _t == action)
        if need:
            label = next(l for _t, l, _f, n in _AdbCmdTask.ACTIONS if _t == action)
            ret = QMessageBox.question(self, "确认操作",
                                       f"确定执行「{label}」？此操作会重启头显或改动系统状态。")
            if ret != QMessageBox.Yes:
                return
        self._pool.start(_AdbCmdTask(self.ctx.tools, self._sig, action))

    def _run_free_cmd(self) -> None:
        """运行用户输入的自由命令。"""
        cmd = self.cmd_edit.text().strip()
        if not cmd:
            self.status_label.setText("请输入命令")
            return
        self._pool.start(_AdbCmdFree(self.ctx.tools, self._sig2, cmd))

    # ------------------------------------------------------------------ 应用下拉

    def _refresh_apps(self) -> None:
        """刷新应用包名下拉列表（后台线程，避免阻塞）。"""
        # 后台任务只访问服务与信号，避免访问已经销毁的控件。
        self.app_refresh.setEnabled(False)
        service, signals = self.ctx.apps, self._sig

        def load_apps() -> None:
            try:
                packages = sorted(a.package for a in service.list_apps(include_system=False))
            except Exception:
                packages = None
            signals.apps_ready.emit(packages)

        self._pool.start(load_apps)

    @Slot(object)
    def _show_apps(self, packages) -> None:
        """在界面线程恢复刷新按钮及原有输入。"""
        self.app_refresh.setEnabled(True)
        if packages is None:
            self.status_label.setText("应用列表读取失败，请检查连接后重试")
            return
        current = self.app_combo.currentText().strip()
        self.app_combo.clear()
        self.app_combo.addItems(packages)
        if current:
            self.app_combo.setCurrentText(current)

    def _selected_pkg(self) -> str:
        """取当前应用包名；空则提示。"""
        pkg = self.app_combo.currentText().strip()
        if not pkg:
            self.status_label.setText("请先选择或输入应用包名")
        return pkg

    # ------------------------------------------------------------------ 按键 / 应用操作

    def _send_key(self) -> None:
        """发送按键模拟。"""
        label = self.key_combo.currentText()
        keycode = KEY_EVENTS.get(label)
        if keycode is None:
            self.status_label.setText("未知按键")
            return
        self._pool.start(_ParamTask(
            self.ctx.tools, self._sig,
            lambda s, kc: ("已发送「%s」按键 ✅" % label if s.send_keyevent(kc)
                           else "发送失败"),
            f"按键 {label}", (keycode,)))

    def _app_meminfo(self) -> None:
        """查看应用内存。"""
        pkg = self._selected_pkg()
        if pkg:
            self._pool.start(_ParamTask(
                self.ctx.tools, self._sig,
                lambda s, p: s.dumpsys_app_meminfo(p),
                f"内存 {pkg}", (pkg,)))

    def _clear_app_data(self) -> None:
        """清除应用数据（高危，二次确认）。"""
        pkg = self._selected_pkg()
        if not pkg:
            return
        ret = QMessageBox.question(
            self, "确认清除", f"确定清除 <b>{pkg}</b> 的全部数据？\n"
            "应用将被重置（登录/设置/缓存全清），此操作不可撤销。")
        if ret != QMessageBox.Yes:
            return
        def _do_clear(s, p):
            ok, msg = s.clear_app_data(p)
            return f"清除 {p} — {'成功 ✅' if ok else '失败'}: {msg}"
        self._pool.start(_ParamTask(
            self.ctx.tools, self._sig, _do_clear, f"清除数据 {pkg}", (pkg,)))

    def _grant_perm(self) -> None:
        """授予权限。"""
        pkg = self._selected_pkg()
        perm = self.perm_edit.text().strip()
        if not pkg:
            return
        if not perm:
            self.status_label.setText("请填写权限名")
            return
        def _do_grant(s, p, pm):
            ok, msg = s.grant_permission(p, pm)
            return f"授予 {pm} — {'成功 ✅' if ok else '失败'}: {msg}"
        self._pool.start(_ParamTask(
            self.ctx.tools, self._sig, _do_grant, f"授予 {perm}", (pkg, perm)))

    def _revoke_perm(self) -> None:
        """撤销权限。"""
        pkg = self._selected_pkg()
        perm = self.perm_edit.text().strip()
        if not pkg:
            return
        if not perm:
            self.status_label.setText("请填写权限名")
            return
        def _do_revoke(s, p, pm):
            ok, msg = s.revoke_permission(p, pm)
            return f"撤销 {pm} — {'成功 ✅' if ok else '失败'}: {msg}"
        self._pool.start(_ParamTask(
            self.ctx.tools, self._sig, _do_revoke, f"撤销 {perm}", (pkg, perm)))

    # ------------------------------------------------------------------ 槽

    @Slot(str)
    def _on_run_done(self, text: str) -> None:
        """一键操作结果回显。"""
        self.output.appendPlainText(text)
        self.status_label.setText(text.splitlines()[0] if text else "")

    @Slot(str)
    def _on_cmd_done(self, text: str) -> None:
        """自由命令结果回显。"""
        self.output.appendPlainText("")
        self.output.appendPlainText(text)
        self.status_label.setText("命令完成")

    # ------------------------------------------------------------------ 生命周期

    def on_shown(self) -> None:
        self._refresh_apps()

    def shutdown(self) -> None:
        pass

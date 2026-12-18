"""系统状态与救援页面（System & Rescue）。

三个 Tab，对应一次真实排障沉淀的三大能力：
1. 系统状态：屏幕电源（唤醒/常亮）+ 前台 Activity 诊断 + 控制器检测 + 截屏
2. WiFi 连接：扫描可用网络 + 密码输入 + 手动连接/切换
3. 前台应用管理：查看当前占前台的元凶 + 强制停止 + 禁用开机自启 + 返回 Home

设计要点：把"头显卡在某个画面/操作不了/连不上网"这类现象，转成
可读的诊断结果 + 一键救援按钮，不用开 adb 命令行。
"""

from __future__ import annotations

import os
import re
from typing import Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget,
)

from core.adb_service import AdbService
from services.app_descriptions import describe_app
from services.system_service import (
    ControllerInfo, ForegroundInfo, PowerState, SystemService, WifiScanEntry,
)


# ---------------------------------------------------------------- 后台任务

class _SysSignals(QObject):
    """系统操作信号。"""

    power_state = Signal(object)    # PowerState
    wifi_scanned = Signal(object)   # List[WifiScanEntry]
    foreground = Signal(object)     # ForegroundInfo
    controller = Signal(object)     # ControllerInfo
    screenshot_done = Signal(bool, str)  # (是否成功, 本地路径)
    op_result = Signal(str, bool)   # (消息, 是否成功)


class _ReadPower(QRunnable):
    """后台读取电源状态。"""

    def __init__(self, svc: SystemService, sig: _SysSignals):
        super().__init__()
        self._svc = svc
        self._sig = sig
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            state = self._svc.get_power_state()
            self._emit(self._sig.power_state, state)
        except Exception:
            pass

    def _emit(self, signal, obj) -> None:
        try:
            signal.emit(obj)
        except RuntimeError:
            pass


class _ScanWifi(QRunnable):
    """后台扫描 WiFi。"""

    def __init__(self, svc: SystemService, sig: _SysSignals):
        super().__init__()
        self._svc = svc
        self._sig = sig
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            entries = self._svc.scan_wifi()
            self._emit(self._sig.wifi_scanned, entries)
        except Exception:
            pass

    def _emit(self, signal, obj) -> None:
        try:
            signal.emit(obj)
        except RuntimeError:
            pass


class _ReadForeground(QRunnable):
    """后台读取前台诊断。"""

    def __init__(self, svc: SystemService, sig: _SysSignals):
        super().__init__()
        self._svc = svc
        self._sig = sig
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            info = self._svc.get_foreground()
            self._emit(self._sig.foreground, info)
            ctrl = self._svc.get_controller_info()
            self._emit(self._sig.controller, ctrl)
        except Exception:
            pass

    def _emit(self, signal, obj) -> None:
        try:
            signal.emit(obj)
        except RuntimeError:
            pass


class _ShotTask(QRunnable):
    """后台截屏并拉取到本地。"""

    def __init__(self, svc: SystemService, sig: _SysSignals, local_path: str):
        super().__init__()
        self._svc = svc
        self._sig = sig
        self._path = local_path
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            result = self._svc.capture_screenshot(self._path)
            ok = result is not None
            self._emit(self._sig.screenshot_done, ok, self._path)
        except Exception:
            self._emit(self._sig.screenshot_done, False, self._path)

    def _emit(self, signal, ok, path) -> None:
        try:
            signal.emit(ok, path)
        except RuntimeError:
            pass


# ---------------------------------------------------------------- 页面主体

class SystemView(QWidget):
    """系统状态与救援页面。"""

    # 截图默认保存目录（与项目同级的 screenshots/）
    SHOT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "screenshots")

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self._pool = QThreadPool.globalInstance()
        self._sig = _SysSignals()
        self._sig.power_state.connect(self._on_power_state)
        self._sig.wifi_scanned.connect(self._on_wifi_scanned)
        self._sig.foreground.connect(self._on_foreground)
        self._sig.controller.connect(self._on_controller)
        self._sig.screenshot_done.connect(self._on_screenshot_done)
        self._sig.op_result.connect(self._on_op_result)
        self._foreground_top = ""
        self._build_ui()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)

        title = QLabel("系统状态与救援")
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        lay.addWidget(title)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_status_tab(), "系统状态")
        self.tabs.addTab(self._build_wifi_tab(), "WiFi 连接")
        self.tabs.addTab(self._build_foreground_tab(), "前台应用管理")
        lay.addWidget(self.tabs, stretch=1)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #a2b6cf;")
        lay.addWidget(self.status_label)

    # ---------------------------------------------------------- Tab1: 系统状态

    def _build_status_tab(self) -> QWidget:
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setSpacing(14)

        # ---- 屏幕电源
        power_box = QGroupBox("屏幕电源")
        pv = QVBoxLayout(power_box)
        self.power_lbl = QLabel("读取中…")
        self.power_lbl.setWordWrap(True)
        pv.addWidget(self.power_lbl)
        prow = QHBoxLayout()
        self.wake_btn = QPushButton("🔆 唤醒屏幕")
        self.wake_btn.clicked.connect(self._wake_screen)
        self.stay_btn = QPushButton("保持常亮：开")
        self.stay_btn.clicked.connect(self._toggle_stay_on)
        self.stay_btn.setCheckable(True)
        prow.addWidget(self.wake_btn)
        prow.addWidget(self.stay_btn)
        prow.addStretch(1)
        pv.addLayout(prow)
        v.addWidget(power_box)

        # ---- 前台 Activity 诊断
        fg_box = QGroupBox("前台 Activity 诊断")
        fv = QVBoxLayout(fg_box)
        self.fg_lbl = QLabel("读取中…")
        self.fg_lbl.setWordWrap(True)
        fv.addWidget(self.fg_lbl)
        frow = QHBoxLayout()
        self.fg_refresh = QPushButton("刷新")
        self.fg_refresh.clicked.connect(self._read_foreground)
        frow.addWidget(self.fg_refresh)
        frow.addStretch(1)
        fv.addLayout(frow)
        v.addWidget(fg_box)

        # ---- 控制器检测
        ctrl_box = QGroupBox("控制器 / 输入设备")
        cv = QVBoxLayout(ctrl_box)
        self.ctrl_lbl = QLabel("读取中…")
        self.ctrl_lbl.setWordWrap(True)
        cv.addWidget(self.ctrl_lbl)
        v.addWidget(ctrl_box)

        # ---- 截屏
        shot_box = QGroupBox("截屏（拉取到本地）")
        sv = QVBoxLayout(shot_box)
        srow = QHBoxLayout()
        self.shot_btn = QPushButton("📷 截屏当前画面")
        self.shot_btn.clicked.connect(self._take_screenshot)
        srow.addWidget(self.shot_btn)
        srow.addStretch(1)
        sv.addLayout(srow)
        self.shot_lbl = QLabel("点击按钮截取头显当前画面并保存到本地。")
        self.shot_lbl.setWordWrap(True)
        self.shot_lbl.setStyleSheet("color: #a2b6cf; font-size: 11px;")
        sv.addWidget(self.shot_lbl)
        # 缩略图
        self.shot_preview = QLabel("")
        self.shot_preview.setFixedHeight(160)
        self.shot_preview.setAlignment(Qt.AlignCenter)
        self.shot_preview.setStyleSheet(
            "background: #222; color: #a2b6cf; border-radius: 6px;")
        self.shot_preview.setText("（暂无截图预览）")
        sv.addWidget(self.shot_preview)
        v.addWidget(shot_box)

        v.addStretch(1)
        scroll.setWidget(body)
        out = QVBoxLayout(page)
        out.addWidget(scroll)
        return page

    # ---------------------------------------------------------- Tab2: WiFi 连接

    def _build_wifi_tab(self) -> QWidget:
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setSpacing(14)

        # ---- 当前网络
        cur_box = QGroupBox("当前网络")
        cv = QVBoxLayout(cur_box)
        self.cur_wifi_lbl = QLabel("读取中…")
        self.cur_wifi_lbl.setWordWrap(True)
        cv.addWidget(self.cur_wifi_lbl)
        v.addWidget(cur_box)

        # ---- 扫描
        scan_box = QGroupBox("可用 WiFi 网络")
        sv = QVBoxLayout(scan_box)
        srow = QHBoxLayout()
        self.scan_btn = QPushButton("🛰 扫描网络")
        self.scan_btn.clicked.connect(self._scan_wifi)
        srow.addWidget(self.scan_btn)
        srow.addStretch(1)
        sv.addLayout(srow)
        self.wifi_list = QListWidget()
        self.wifi_list.setMaximumHeight(240)
        self.wifi_list.currentItemChanged.connect(self._on_wifi_selected)
        sv.addWidget(self.wifi_list)
        v.addWidget(scan_box)

        # ---- 连接
        conn_box = QGroupBox("连接网络")
        conv = QVBoxLayout(conn_box)
        form = QHBoxLayout()
        form.addWidget(QLabel("SSID："))
        self.ssid_edit = QLineEdit()
        self.ssid_edit.setPlaceholderText("选择网络后自动填入，也可手动输入")
        form.addWidget(self.ssid_edit, stretch=1)
        conv.addLayout(form)
        pass_row = QHBoxLayout()
        pass_row.addWidget(QLabel("密码："))
        self.pass_edit = QLineEdit()
        self.pass_edit.setPlaceholderText("Wi-Fi 密码（开放网络可留空）")
        self.pass_edit.setEchoMode(QLineEdit.Password)
        pass_row.addWidget(self.pass_edit, stretch=1)
        self.show_pass = QPushButton("显示")
        self.show_pass.setCheckable(True)
        self.show_pass.clicked.connect(self._toggle_password_visible)
        pass_row.addWidget(self.show_pass)
        conv.addLayout(pass_row)
        conn_btn_row = QHBoxLayout()
        self.connect_btn = QPushButton("🔗 连接 / 切换")
        self.connect_btn.clicked.connect(self._connect_wifi)
        conn_btn_row.addWidget(self.connect_btn)
        self.refresh_btn2 = QPushButton("刷新当前网络")
        self.refresh_btn2.clicked.connect(self._read_current_wifi)
        conn_btn_row.addWidget(self.refresh_btn2)
        conn_btn_row.addStretch(1)
        conv.addLayout(conn_btn_row)
        v.addWidget(conn_box)

        v.addStretch(1)
        scroll.setWidget(body)
        out = QVBoxLayout(page)
        out.addWidget(scroll)
        return page

    # ---------------------------------------------------------- Tab3: 前台应用管理

    def _build_foreground_tab(self) -> QWidget:
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setSpacing(14)

        # ---- 当前前台
        cur_box = QGroupBox("当前前台应用")
        cv = QVBoxLayout(cur_box)
        self.cur_fg_lbl = QLabel("读取中…")
        self.cur_fg_lbl.setWordWrap(True)
        cv.addWidget(self.cur_fg_lbl)
        crow = QHBoxLayout()
        self.fg_analyze_btn = QPushButton("🔍 分析前台应用")
        self.fg_analyze_btn.clicked.connect(self._analyze_foreground)
        crow.addWidget(self.fg_analyze_btn)
        self.fg_refresh2 = QPushButton("刷新")
        self.fg_refresh2.clicked.connect(self._read_foreground)
        crow.addWidget(self.fg_refresh2)
        crow.addStretch(1)
        cv.addLayout(crow)
        v.addWidget(cur_box)

        # ---- 救援操作
        rescue_box = QGroupBox("救援操作")
        rv = QVBoxLayout(rescue_box)
        self.rescue_detail_lbl = QLabel("选择“分析前台应用”查看详情。")
        self.rescue_detail_lbl.setWordWrap(True)
        self.rescue_detail_lbl.setStyleSheet("color: #a2b6cf; padding: 4px;")
        rv.addWidget(self.rescue_detail_lbl)
        rrow = QHBoxLayout()
        self.stop_btn = QPushButton("⛔ 强制停止前台应用")
        self.stop_btn.clicked.connect(self._force_stop_foreground)
        self.disable_boot_btn = QPushButton("🚫 禁用开机接收器")
        self.disable_boot_btn.clicked.connect(self._disable_boot)
        self.home_btn = QPushButton("🏠 返回 VR Home")
        self.home_btn.clicked.connect(self._go_home)
        rrow.addWidget(self.stop_btn)
        rrow.addWidget(self.disable_boot_btn)
        rrow.addWidget(self.home_btn)
        rv.addLayout(rrow)
        rhint = QLabel("场景：第三方应用开机自启抢占前台（如“虚拟阁”），"
                       "导致按 Oculus 键退不出桌面。用“强制停止”释放前台，"
                       "再用“禁用开机接收器”尝试限制自启。系统可能拒绝修改，不会改为禁用整个应用。")
        rhint.setWordWrap(True)
        rhint.setStyleSheet("color: #a2b6cf; font-size: 11px;")
        rv.addWidget(rhint)
        v.addWidget(rescue_box)

        # ---- 常用问题应用（直接列出包名，一键操作）
        known_box = QGroupBox("常用问题应用（一键禁用/恢复）")
        kv = QVBoxLayout(known_box)
        # 虚拟阁：历史上最常导致「退不出」
        pipi_row = QHBoxLayout()
        pipi_info = QLabel(
            "<b>虚拟阁</b>　包名：<code>com.pipi.pipi520x</code>\n"
            "<span style='color:#888'>第三方 VR 影音/虚拟空间，曾抢占前台导致退不出</span>")
        pipi_info.setWordWrap(True)
        pipi_row.addWidget(pipi_info, stretch=1)
        self.pipi_disable_btn = QPushButton("🔒 彻底禁用+重启")
        self.pipi_disable_btn.clicked.connect(
            lambda: self._disable_and_reboot("com.pipi.pipi520x"))
        self.pipi_enable_btn = QPushButton("🔓 恢复")
        self.pipi_enable_btn.clicked.connect(
            lambda: self._enable_package("com.pipi.pipi520x"))
        pipi_row.addWidget(self.pipi_disable_btn)
        pipi_row.addWidget(self.pipi_enable_btn)
        kv.addLayout(pipi_row)
        ksep = QLabel("─" * 40)
        ksep.setStyleSheet("color:#a2b6cf;")
        kv.addWidget(ksep)
        kfoot = QLabel("确认后将禁用整个应用并请求重启设备。"
                       "点「恢复」随时启用。不删数据。")
        kfoot.setWordWrap(True)
        kfoot.setStyleSheet("color:#a2b6cf; font-size:11px;")
        kv.addWidget(kfoot)
        v.addWidget(known_box)

        # ---- 包级禁用/恢复（根治 VR 渲染层霸占）—— 一键根治
        pkg_box = QGroupBox("🔒 禁用或恢复整个应用")
        pvv = QVBoxLayout(pkg_box)
        # 主操作：一键根治当前前台应用（无需输入包名）
        one_row = QHBoxLayout()
        self.onekey_btn = QPushButton("禁用当前前台应用并重启")
        self.onekey_btn.clicked.connect(self._onekey_disable_foreground)
        self.onekey_btn.setStyleSheet(
            "background:#e74c3c; color:white; font-weight:bold; padding:8px 12px;")
        one_row.addWidget(self.onekey_btn, stretch=1)
        pvv.addLayout(one_row)
        self.onekey_lbl = QLabel("确认后将禁用整个应用并请求重启。请先保存进度。")
        self.onekey_lbl.setWordWrap(True)
        self.onekey_lbl.setStyleSheet("color: #a2b6cf; font-size: 11px;")
        pvv.addWidget(self.onekey_lbl)

        # 辅助：按包名操作（恢复被禁用的应用 / 禁用非前台应用）
        adv_box = QGroupBox("高级：按包名操作")
        advv = QVBoxLayout(adv_box)
        aprow = QHBoxLayout()
        aprow.addWidget(QLabel("包名："))
        self.pkg_edit = QLineEdit()
        self.pkg_edit.setPlaceholderText("如 com.pipi.pipi520x")
        aprow.addWidget(self.pkg_edit, stretch=1)
        advv.addLayout(aprow)
        apbtn = QHBoxLayout()
        self.disable_pkg_btn = QPushButton("🔒 彻底禁用+重启")
        self.disable_pkg_btn.clicked.connect(self._disable_and_reboot)
        self.enable_pkg_btn = QPushButton("🔓 恢复启用")
        self.enable_pkg_btn.clicked.connect(self._enable_package)
        self.pkg_status_btn = QPushButton("查状态")
        self.pkg_status_btn.clicked.connect(self._pkg_status)
        apbtn.addWidget(self.disable_pkg_btn)
        apbtn.addWidget(self.enable_pkg_btn)
        apbtn.addWidget(self.pkg_status_btn)
        apbtn.addStretch(1)
        advv.addLayout(apbtn)
        pvv.addWidget(adv_box)

        phint = QLabel("「彻底禁用」禁用整个包（含 VR 会话/开机自启/服务），重启后彻底不再加载，"
                       "不删数据，可随时「恢复启用」。强制停止无效时用它。")
        phint.setWordWrap(True)
        phint.setStyleSheet("color: #a2b6cf; font-size: 11px;")
        pvv.addWidget(phint)
        v.addWidget(pkg_box)

        v.addStretch(1)
        scroll.setWidget(body)
        out = QVBoxLayout(page)
        out.addWidget(scroll)
        return page

    # ------------------------------------------------------------------ 数据刷新

    def _refresh_all(self) -> None:
        """进入页面时刷新所有数据。"""
        self._read_power()
        self._read_foreground()
        self._read_current_wifi()

    def _read_power(self) -> None:
        self._pool.start(_ReadPower(self.ctx.system, self._sig))

    def _read_foreground(self) -> None:
        self._pool.start(_ReadForeground(self.ctx.system, self._sig))

    def _read_current_wifi(self) -> None:
        """读取当前 SSID（同步，轻量）。"""
        try:
            ssid = self.ctx.system.get_current_ssid()
            self.cur_wifi_lbl.setText(
                f"当前连接: {ssid or '（未连接 / 未知）'}")
        except Exception:
            self.cur_wifi_lbl.setText("读取失败")

    def _scan_wifi(self) -> None:
        self.wifi_list.clear()
        self.wifi_list.addItem("（扫描中…）")
        self._pool.start(_ScanWifi(self.ctx.system, self._sig))

    # ------------------------------------------------------------------ 槽：状态回填

    @Slot(object)
    def _on_power_state(self, state: PowerState) -> None:
        """回填电源状态。"""
        color = "#4caf50" if not state.is_asleep else "#e53935"
        lines = [
            f"唤醒状态: <b style='color:{color}'>{state.wakefulness}</b>"
            f"（{'已唤醒' if not state.is_asleep else '休眠中，点击唤醒' }）",
            f"佩戴检测(proximity): {'是' if state.proximity_positive else '否'}",
            f"保持常亮: {'已开启 ✅' if state.stay_on else '未开启'}",
        ]
        self.power_lbl.setText("\n".join(lines))
        self.stay_btn.setText("保持常亮：开" if not state.stay_on else "保持常亮：关")
        self.stay_btn.setChecked(state.stay_on)

    @Slot(object)
    def _on_wifi_scanned(self, entries) -> None:
        """回填 WiFi 扫描结果。"""
        self.wifi_list.clear()
        if not entries:
            self.wifi_list.addItem("（未扫描到网络）")
            return
        cur = self.ctx.system.get_current_ssid()
        for e in entries:
            mark = "● " if e.ssid == cur else "   "
            text = (f"{mark}{e.ssid}  [{e.band}] {e.signal_str} · {e.security}")
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, e.ssid)  # 存 SSID 便于选择
            self.wifi_list.addItem(item)

    @Slot(object)
    def _on_foreground(self, info: ForegroundInfo) -> None:
        """回填前台诊断。"""
        self._foreground_top = info.top_resumed
        lines = []
        if info.resumed_activities:
            lines.append("前台 Activity 栈（顶→底）：")
            for act in info.resumed_activities[:6]:
                lines.append(f"  • {act}")
        else:
            lines.append("前台 Activity 栈：（空）")
        lines.append(f"焦点窗口: {info.focused_window or '（无，VR 模式正常）'}")
        lines.append(f"焦点应用: {info.focused_app or '（无）'}")
        self.fg_lbl.setText("\n".join(lines))

        # 前台管理 tab 同步
        self.cur_fg_lbl.setText(
            f"当前前台（栈顶）: <b>{self._foreground_top}</b>\n"
            f"可见窗口: {', '.join(info.visible_windows[:5]) or '（无）'}")

    @Slot(object)
    def _on_controller(self, ctrl: ControllerInfo) -> None:
        """回填控制器状态。"""
        if ctrl.controllers > 0:
            self.ctrl_lbl.setText(
                f"检测到 {ctrl.controllers} 个 VR 外设（Touch 控制器）✅\n"
                f"蓝牙配对: {', '.join(ctrl.bonded_devices) or '（无）'}")
            self.ctrl_lbl.setStyleSheet("color: #4caf50; padding: 2px;")
        else:
            self.ctrl_lbl.setText(
                f"未检测到 VR 外设（{ctrl.hand_tracking_hint or '可能没有控制器配对'}）\n"
                f"蓝牙配对: {', '.join(ctrl.bonded_devices) or '（无）'}")
            self.ctrl_lbl.setStyleSheet("color: #e53935; padding: 2px;")

    @Slot(bool, str)
    def _on_screenshot_done(self, ok: bool, path: str) -> None:
        """截屏完成，显示预览。"""
        if ok and os.path.exists(path):
            self.shot_lbl.setText(f"已保存: {path}")
            self.shot_lbl.setStyleSheet("color: #4caf50;")
            pix = QPixmap(path)
            if not pix.isNull():
                self.shot_preview.setPixmap(
                    pix.scaledToHeight(150, Qt.SmoothTransformation))
        else:
            self.shot_lbl.setText("截屏失败，请确认设备连接。")
            self.shot_lbl.setStyleSheet("color: #e53935;")

    @Slot(str, bool)
    def _on_op_result(self, msg: str, ok: bool) -> None:
        self.status_label.setText(msg)
        self.status_label.setStyleSheet(
            "color: #4caf50;" if ok else "color: #e53935;")

    # ------------------------------------------------------------------ 操作：系统状态

    def _wake_screen(self) -> None:
        ok = self.ctx.system.wake_screen()
        self._sig.op_result.emit("已发送唤醒指令" if ok else "唤醒失败", ok)
        self._read_power()

    def _toggle_stay_on(self) -> None:
        want_on = not self.stay_btn.isChecked()
        ok = self.ctx.system.set_stay_on(want_on)
        self.stay_btn.setText("保持常亮：开" if want_on else "保持常亮：关")
        self._sig.op_result.emit(
            f"保持常亮{'已开启' if want_on else '已关闭'}（{'成功' if ok else '失败'}）", ok)
        self._read_power()

    def _take_screenshot(self) -> None:
        os.makedirs(self.SHOT_DIR, exist_ok=True)
        path = os.path.join(self.SHOT_DIR, "quest_screen.png")
        self.shot_lbl.setText("截图中…")
        self.shot_lbl.setStyleSheet("color: #a2b6cf;")
        self._pool.start(_ShotTask(self.ctx.system, self._sig, path))

    # ------------------------------------------------------------------ 操作：WiFi

    def _on_wifi_selected(self, current, previous) -> None:
        """选中网络后自动填入 SSID。"""
        if current and current.data(Qt.UserRole):
            self.ssid_edit.setText(current.data(Qt.UserRole))

    def _toggle_password_visible(self) -> None:
        self.pass_edit.setEchoMode(
            QLineEdit.Normal if self.show_pass.isChecked() else QLineEdit.Password)

    def _connect_wifi(self) -> None:
        """连接 / 切换 WiFi。"""
        ssid = self.ssid_edit.text().strip()
        password = self.pass_edit.text().strip()
        if not ssid:
            self._sig.op_result.emit("请选择或输入网络名称", False)
            return
        self.connect_btn.setEnabled(False)
        self.connect_btn.setText("连接中…")
        ok, msg = self.ctx.system.connect_wifi(ssid, password)
        self.connect_btn.setEnabled(True)
        self.connect_btn.setText("🔗 连接 / 切换")
        self._sig.op_result.emit(msg, ok)
        self._read_current_wifi()

    # ------------------------------------------------------------------ 操作：前台管理

    def _analyze_foreground(self) -> None:
        """分析前台应用详情（是否开机自启）。"""
        top = self._extract_package(self._foreground_top)
        if not top or top == "（无）":
            self.rescue_detail_lbl.setText("没有可分析的前台应用。")
            return
        detail = self.ctx.system.get_foreground_app_detail(top)
        boot = "检测到相关声明" if detail.boot_auto_start else "未检测到"
        rec = detail.boot_receiver or "（未识别）"
        self.rescue_detail_lbl.setText(
            f"包名: <b>{detail.package}</b>\n"
            f"入口: {detail.activity or '（未知）'}\n"
            f"开机自启: {boot}\n"
            f"开机接收器: {rec}")

    def _force_stop_foreground(self) -> None:
        """强制停止前台应用。"""
        top = self._extract_package(self._foreground_top)
        if not top or top == "（无）":
            self._sig.op_result.emit("没有可停止的前台应用", False)
            return
        ret = QMessageBox.question(
            self, "确认", f"确定强制停止 <b>{top}</b>？\n（会释放前台，回到 VR Home）")
        if ret != QMessageBox.Yes:
            return
        ok = self.ctx.system.force_stop_app(top)
        home = ok and self.ctx.system.go_home()
        msg = f"已强制停止 {top}" if ok else f"强制停止 {top} 失败"
        if ok:
            msg += "，已请求返回 Home" if home else "，返回 Home 失败"
        self._sig.op_result.emit(msg, home)
        self._read_foreground()

    def _disable_boot(self) -> None:
        """禁用前台应用的开机自启。"""
        top = self._extract_package(self._foreground_top)
        if not top or top == "（无）":
            self._sig.op_result.emit("没有可处理的前台应用", False)
            return
        component = self.ctx.system.get_foreground_app_detail(top).boot_receiver
        if not component or not component.startswith(top + "/"):
            self._sig.op_result.emit("无法唯一识别开机接收器，未进行修改", False)
            return
        ok, msg = self.ctx.system.disable_boot_receiver(component)
        self._sig.op_result.emit(msg, ok)
        self._read_foreground()

    def _go_home(self) -> None:
        ok = self.ctx.system.go_home()
        self._sig.op_result.emit("已发送返回 Home 指令" if ok else "失败", ok)
        self._read_foreground()

    # ------------------------------------------------------------------ 操作：包级禁用/恢复

    @staticmethod
    def _extract_package(activity_or_pkg: str) -> str:
        """从 '包名/Activity' 或 '包名' 中提取纯包名（斜杠前部分，去空白）。"""
        if not activity_or_pkg or activity_or_pkg == "（无）":
            return ""
        return activity_or_pkg.split("/", 1)[0].strip()

    def _pkg_name(self) -> str:
        """读取包名输入框内容并校验。空则提示并返回空串。"""
        name = self.pkg_edit.text().strip()
        if not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+", name):
            self._sig.op_result.emit("请输入有效包名，例如 com.example.app", False)
            return ""
        return name

    def _onekey_disable_foreground(self) -> None:
        """一键根治：彻底禁用当前前台应用（无需输入包名）。"""
        pkg = self._extract_package(self._foreground_top)
        if not pkg:
            self._sig.op_result.emit("当前没有可处理的前台应用", False)
            return
        self._disable_and_reboot(pkg)

    def _disable_and_reboot(self, package: str | None = None) -> None:
        """所有整包禁用并重启的入口共用保护和确认。"""
        pkg = package if package else self._pkg_name()
        if not pkg:
            return
        # 防御：不能禁用 vrshell 等系统 Home 组件
        if pkg == "android" or pkg.startswith(("com.oculus.", "com.meta.", "com.android.", "android.")):
            self._sig.op_result.emit(
                f"{pkg} 是系统组件，不能禁用。请选择第三方应用。", False)
            return
        # 中文用途描述，让用户清楚要禁用的是什么
        desc = describe_app(pkg)
        # 先查当前状态，避免对已禁用的应用重复操作
        cur = self.ctx.system.get_package_enabled(pkg)
        if cur is False:
            self._sig.op_result.emit(
                f"{pkg}（{desc}）当前已被禁用 🔒，无需重复操作。", False)
            return
        ret = QMessageBox.question(
            self, "确认彻底禁用 + 重启",
            f"将禁用整个应用 {pkg}（{desc}），包括服务和开机接收器。\n"
            "成功后会自动重启设备，未保存的进度可能丢失。确定继续？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ret != QMessageBox.Yes:
            return
        ok = self.ctx.system.disable_package(pkg)
        if ok:
            self._sig.op_result.emit(
                f"已禁用 {pkg}（{desc}），正在重启设备…", True)
            try:
                restarted = self.ctx.tools.restart_device()
            except Exception:
                restarted = False
            msg = "已发送重启请求，等待设备重新连接" if restarted else "重启请求失败，请手动重启"
            self._sig.op_result.emit(f"已禁用 {pkg}（{desc}），{msg}", restarted)
        else:
            self._sig.op_result.emit(f"未确认禁用 {pkg}，未发送重启请求", False)

    def _enable_package(self, package: str | None = None) -> None:
        """恢复启用被禁用的应用包。

        package 可显式传入（如常用列表按钮）；不传则从包名输入框读取。
        """
        pkg = package if package else self._pkg_name()
        if not pkg:
            return
        ok = self.ctx.system.enable_package(pkg)
        msg = "成功 ✅" if ok else "失败"
        desc = describe_app(pkg)
        self._sig.op_result.emit(f"恢复启用 {pkg}（{desc}）{msg}", ok)

    def _pkg_status(self) -> None:
        """查询应用包启用状态。"""
        pkg = self._pkg_name()
        if not pkg:
            return
        state = self.ctx.system.get_package_enabled(pkg)
        desc = describe_app(pkg)
        if state is None:
            self._sig.op_result.emit(f"查询 {pkg} 状态失败（可能未安装）", False)
        elif state:
            self._sig.op_result.emit(f"{pkg}（{desc}）：已启用 ✅", True)
        else:
            self._sig.op_result.emit(f"{pkg}（{desc}）：已被禁用 🔒", False)

    # ------------------------------------------------------------------ 生命周期

    def on_shown(self) -> None:
        self._refresh_all()

    def shutdown(self) -> None:
        pass

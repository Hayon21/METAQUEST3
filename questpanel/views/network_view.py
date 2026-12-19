"""网络与开发者页面（Network & Developer）。

三个 Tab，对应设计文档的功能分层：
1. 网络环境适配（常用层）：一键修复连通性误判 + NTP 替换 + 代理/DNS 配置
2. 网络质量诊断（诊断层）：Wi-Fi 链路信息 + ping 测试 + 配置检查清单
3. 开发者模式适配：状态徽章 + 分层诊断引导 + 重新授权按钮

设计要点：把"找不到开发者模式选项"的困惑转化为可操作的诊断路径——
先看状态，再按常见原因逐层排查，最后处理授权细节。
"""

from __future__ import annotations

import re
from typing import Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QFormLayout, QFrame, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QRadioButton,
    QScrollArea, QTabWidget, QVBoxLayout, QWidget,
)

from core.adb_service import AdbService
from services.network_service import (
    DevModeStatus, NetworkFixStatus, NetworkService, PingResult, WifiInfo,
)


# ---------------------------------------------------------------- 后台任务

class _NetSignals(QObject):
    """网络操作信号。"""

    fix_status = Signal(object)     # NetworkFixStatus
    wifi_info = Signal(object)      # WifiInfo
    ping_result = Signal(object)    # PingResult
    dev_status = Signal(object)     # DevModeStatus
    op_result = Signal(str, bool)   # (消息, 是否成功)


class _ReadFixStatus(QRunnable):
    """后台读取网络适配状态。"""

    def __init__(self, svc: NetworkService, sig: _NetSignals):
        super().__init__()
        self._svc = svc
        self._sig = sig
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            status = self._svc.get_fix_status()
            self._safe_emit(self._sig.fix_status, status)
        except Exception:
            pass

    def _safe_emit(self, signal, obj) -> None:
        try:
            signal.emit(obj)
        except RuntimeError:
            pass


class _ReadWifi(QRunnable):
    """后台读取 Wi-Fi 信息。"""

    def __init__(self, svc: NetworkService, sig: _NetSignals):
        super().__init__()
        self._svc = svc
        self._sig = sig
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            info = self._svc.get_wifi_info()
            self._safe_emit(self._sig.wifi_info, info)
        except Exception:
            pass

    def _safe_emit(self, signal, obj) -> None:
        try:
            signal.emit(obj)
        except RuntimeError:
            pass


class _PingTask(QRunnable):
    """后台执行 ping 测试。"""

    def __init__(self, svc: NetworkService, sig: _NetSignals, target: str):
        super().__init__()
        self._svc = svc
        self._sig = sig
        self._target = target
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            result = self._svc.ping(self._target)
            try:
                self._sig.ping_result.emit(result)
            except RuntimeError:
                pass
        except Exception:
            pass


class _ReadDevStatus(QRunnable):
    """后台读取开发者模式状态。"""

    def __init__(self, svc: NetworkService, sig: _NetSignals):
        super().__init__()
        self._svc = svc
        self._sig = sig
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            status = self._svc.get_dev_mode_status()
            try:
                self._sig.dev_status.emit(status)
            except RuntimeError:
                pass
        except Exception:
            pass


# ---------------------------------------------------------------- 页面主体

class NetworkView(QWidget):
    """网络与开发者页面。"""

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self._pool = QThreadPool.globalInstance()
        self._sig = _NetSignals()
        self._sig.fix_status.connect(self._on_fix_status)
        self._sig.wifi_info.connect(self._on_wifi_info)
        self._sig.ping_result.connect(self._on_ping_result)
        self._sig.dev_status.connect(self._on_dev_status)
        self._sig.op_result.connect(self._on_op_result)
        self._build_ui()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)

        title = QLabel("网络与开发者适配")
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        lay.addWidget(title)

        self.tabs = QTabWidget()
        # 无线连接与自动重连共用一套地址历史。
        from views.wireless_view import WirelessView
        self.wireless = WirelessView(self.ctx)
        self.tabs.addTab(self.wireless, "无线连接")
        self.tabs.addTab(self._build_adapter_tab(), "网络环境适配")
        self.tabs.addTab(self._build_diagnose_tab(), "网络质量诊断")
        self.tabs.addTab(self._build_devmode_tab(), "开发者模式")
        lay.addWidget(self.tabs, stretch=1)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #a2b6cf;")
        lay.addWidget(self.status_label)

    # ---------------------------------------------------------- Tab1: 网络环境适配

    def _build_adapter_tab(self) -> QWidget:
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setSpacing(14)

        # ---- 当前状态摘要
        status_box = QGroupBox("当前状态")
        sv = QVBoxLayout(status_box)
        self.fix_mode_lbl = QLabel("强制门户检测: 读取中…")
        self.fix_det_lbl = QLabel("连通性检测: 读取中…")
        self.fix_ntp_lbl = QLabel("NTP 服务器: 读取中…")
        self.fix_proxy_lbl = QLabel("HTTP 代理: 读取中…")
        for lbl in (self.fix_mode_lbl, self.fix_det_lbl,
                    self.fix_ntp_lbl, self.fix_proxy_lbl):
            lbl.setWordWrap(True)
            sv.addWidget(lbl)
        refresh_btn = QPushButton("刷新状态")
        refresh_btn.clicked.connect(lambda: self._read_fix_status())
        sv.addWidget(refresh_btn)
        v.addWidget(status_box)

        # ---- 一键修复区
        fix_box = QGroupBox("一键网络环境适配（国内网络）")
        fv = QVBoxLayout(fix_box)

        fix_row = QHBoxLayout()
        self.fix_btn = QPushButton("🛠 一键修复（关闭门户检测 + 国内 NTP）")
        self.fix_btn.clicked.connect(self._apply_fix)
        fix_row.addWidget(self.fix_btn, stretch=1)
        fv.addLayout(fix_row)

        hint = QLabel("说明：关闭强制门户检测后，系统连上路由器即视为正常网络，"
                      "开机自动重连问题消失；NTP 改用国内服务器后，时间同步稳定，"
                      "解决证书校验/代理失败的隐蔽问题。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #a2b6cf; font-size: 11px;")
        fv.addWidget(hint)
        v.addWidget(fix_box)

        # ---- NTP 单独选择
        ntp_box = QGroupBox("NTP 时间服务器")
        nv = QHBoxLayout(ntp_box)
        nv.addWidget(QLabel("服务器："))
        self.ntp_combo = QComboBox()
        self.ntp_combo.addItems(NetworkService.NTP_SERVERS)
        self.ntp_combo.setEditable(True)
        nv.addWidget(self.ntp_combo, stretch=1)
        self.ntp_btn = QPushButton("应用")
        self.ntp_btn.clicked.connect(self._apply_ntp)
        nv.addWidget(self.ntp_btn)
        v.addWidget(ntp_box)

        # ---- 代理与 DNS
        proxy_box = QGroupBox("代理与 DNS 手动配置")
        pv = QVBoxLayout(proxy_box)
        form = QFormLayout()
        row1 = QHBoxLayout()
        self.proxy_host = QLineEdit()
        self.proxy_host.setPlaceholderText("代理 IP（如 127.0.0.1）")
        self.proxy_port = QLineEdit()
        self.proxy_port.setPlaceholderText("端口（如 7890）")
        self.proxy_port.setMaximumWidth(90)
        row1.addWidget(self.proxy_host)
        row1.addWidget(self.proxy_port)
        form.addRow("HTTP 代理：", row1)

        self.dns_edit = QLineEdit()
        self.dns_edit.setPlaceholderText("私有 DNS（如 1.1.1.1 或 114.114.114.114）")
        form.addRow("私有 DNS：", self.dns_edit)
        pv.addLayout(form)

        prow = QHBoxLayout()
        self.proxy_btn = QPushButton("应用代理")
        self.proxy_btn.clicked.connect(self._apply_proxy)
        self.dns_btn = QPushButton("应用 DNS")
        self.dns_btn.clicked.connect(self._apply_dns)
        self.proxy_clear = QPushButton("清除代理")
        self.proxy_clear.clicked.connect(self._clear_proxy)
        prow.addWidget(self.proxy_btn)
        prow.addWidget(self.dns_btn)
        prow.addWidget(self.proxy_clear)
        prow.addStretch(1)
        pv.addLayout(prow)

        phint = QLabel("⚠️ 代理设置持久性可能不如 portal 设置，头显重启后请复查是否仍生效。")
        phint.setWordWrap(True)
        phint.setStyleSheet("color: #b26a00; font-size: 11px;")
        pv.addWidget(phint)
        v.addWidget(proxy_box)

        v.addStretch(1)
        scroll.setWidget(body)
        out = QVBoxLayout(page)
        out.addWidget(scroll)
        return page

    # ---------------------------------------------------------- Tab2: 网络质量诊断

    def _build_diagnose_tab(self) -> QWidget:
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setSpacing(14)

        # ---- Wi-Fi 信息
        wifi_box = QGroupBox("当前 Wi-Fi 链路")
        wv = QVBoxLayout(wifi_box)
        self.wifi_lbl = QLabel("读取中…")
        self.wifi_lbl.setWordWrap(True)
        wv.addWidget(self.wifi_lbl)
        wrow = QHBoxLayout()
        self.wifi_refresh = QPushButton("刷新 Wi-Fi 信息")
        self.wifi_refresh.clicked.connect(lambda: self._read_wifi())
        wrow.addWidget(self.wifi_refresh)
        wrow.addStretch(1)
        wv.addLayout(wrow)
        v.addWidget(wifi_box)

        # ---- ping 测试
        ping_box = QGroupBox("网络质量测试（ping）")
        pv = QVBoxLayout(ping_box)
        prow = QHBoxLayout()
        prow.addWidget(QLabel("目标："))
        self.ping_target = QLineEdit()
        self.ping_target.setText("ntp.aliyun.com")
        prow.addWidget(self.ping_target, stretch=1)
        self.ping_btn = QPushButton("测试")
        self.ping_btn.clicked.connect(self._run_ping)
        prow.addWidget(self.ping_btn)
        # 快捷目标按钮
        for t in ["ntp.aliyun.com", "网关", "192.168.1.1"]:
            b = QPushButton(t)
            b.clicked.connect(lambda checked, tgt=t: self.ping_target.setText(tgt))
            prow.addWidget(b)
        pv.addLayout(prow)
        self.ping_result_lbl = QLabel("尚未测试")
        self.ping_result_lbl.setWordWrap(True)
        self.ping_result_lbl.setStyleSheet("font-size: 13px;")
        pv.addWidget(self.ping_result_lbl)
        v.addWidget(ping_box)

        # ---- Wi-Fi 配置检查清单
        check_box = QGroupBox("Wi-Fi 配置检查清单（Quest 3 兼容性）")
        cv = QVBoxLayout(check_box)
        checklist = [
            "✅ 保持 2.4GHz 开启，辅助 6GHz 网络发现",
            "✅ 关闭路由器的“频段引导（band steering）”",
            "✅ 为 Quest 3 创建独立的 5GHz 或 6GHz SSID",
            "✅ 避开 DFS 信道（雷达占用频段）",
            "✅ 优先选择 36/40/44/48 等非 DFS 信道",
            "✅ 关闭路由器的 AP 隔离 / 客户端隔离",
        ]
        for item in checklist:
            lbl = QLabel(item)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("padding: 2px 0; color: #a2b6cf;")
            cv.addWidget(lbl)
        chint = QLabel("注：这些配置在路由器端完成（面板无法直接改路由器），"
                       "逐项确认有助于排查 Quest 3 的 Wi-Fi 兼容性问题。")
        chint.setWordWrap(True)
        chint.setStyleSheet("color: #a2b6cf; font-size: 11px;")
        cv.addWidget(chint)
        v.addWidget(check_box)

        v.addStretch(1)
        scroll.setWidget(body)
        out = QVBoxLayout(page)
        out.addWidget(scroll)
        return page

    # ---------------------------------------------------------- Tab3: 开发者模式

    def _build_devmode_tab(self) -> QWidget:
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setSpacing(14)

        # ---- 状态徽章
        badge_box = QGroupBox("当前状态")
        bv = QVBoxLayout(badge_box)
        self.dev_badge = QLabel("检测中…")
        self.dev_badge.setStyleSheet(
            "font-size: 16px; font-weight: bold; padding: 8px; border-radius: 6px;")
        self.dev_badge.setAlignment(Qt.AlignCenter)
        bv.addWidget(self.dev_badge)
        self.dev_serial_lbl = QLabel("")
        self.dev_serial_lbl.setStyleSheet("color: #a2b6cf;")
        bv.addWidget(self.dev_serial_lbl)
        brow = QHBoxLayout()
        self.dev_refresh = QPushButton("重新检测")
        self.dev_refresh.clicked.connect(lambda: self._read_dev_status())
        brow.addWidget(self.dev_refresh)
        self.reauth_btn = QPushButton("重启 adb 服务（唤起授权弹窗）")
        self.reauth_btn.clicked.connect(self._restart_adb)
        brow.addWidget(self.reauth_btn)
        brow.addStretch(1)
        bv.addLayout(brow)
        v.addWidget(badge_box)

        # ---- 分层诊断引导
        guide_box = QGroupBox("开发者模式开启引导")
        gv = QVBoxLayout(guide_box)
        guide_items = [
            ("① 注册开发者组织", "Meta 要求先创建免费开发者组织并完成验证，"
             "手机 App 里的“开发者模式”开关才会出现。\n"
             "访问 developer.oculus.com/manage/organizations/create/ 完成注册。"),
            ("② 确认主账户", "开发者模式只能由头显绑定的主账户开启，"
             "共享设备上的测试/次要账户看不到此选项。\n"
             "确认手机 Meta Horizon App 登录的是主账户。"),
            ("③ 更新与重启", "若选项仍不出现，更新固件和 App 到最新版本，"
             "重启头显与 App 让账户验证同步到设备。"),
            ("④ 首次 USB 授权", "开发者模式开启后，第一次 USB 连接电脑，"
             "需戴上头显点击“允许 USB 调试”弹窗。\n"
             "建议勾选“始终允许来自这台计算机”。"),
        ]
        for title, desc in guide_items:
            g = QGroupBox(title)
            gv2 = QVBoxLayout(g)
            lbl = QLabel(desc)
            lbl.setWordWrap(True)
            gv2.addWidget(lbl)
            gv.addWidget(g)
        v.addWidget(guide_box)

        v.addStretch(1)
        scroll.setWidget(body)
        out = QVBoxLayout(page)
        out.addWidget(scroll)
        return page

    # ------------------------------------------------------------------ 数据刷新

    def _refresh_all(self) -> None:
        """进入页面时刷新所有数据。"""
        self._read_fix_status()
        self._read_wifi()
        self._read_dev_status()

    def _read_fix_status(self) -> None:
        self._pool.start(_ReadFixStatus(self.ctx.network, self._sig))

    def _read_wifi(self) -> None:
        self._pool.start(_ReadWifi(self.ctx.network, self._sig))

    def _read_dev_status(self) -> None:
        self._pool.start(_ReadDevStatus(self.ctx.network, self._sig))

    # ------------------------------------------------------------------ 槽：状态回填

    @Slot(object)
    def _on_fix_status(self, status: NetworkFixStatus) -> None:
        """回填网络适配状态。"""
        # 强制门户检测
        if status.captive_portal_mode == 0:
            self._set_lbl(self.fix_mode_lbl, "强制门户检测: 已关闭 ✅（修复生效）", "#4caf50")
        elif status.captive_portal_mode == 1:
            self._set_lbl(self.fix_mode_lbl, "强制门户检测: 默认（检测中，可能导致误判）", "#e53935")
        else:
            self._set_lbl(self.fix_mode_lbl, "强制门户检测: 未知", "#888")

        if status.detection_fixed:
            self._set_lbl(self.fix_det_lbl, "连通性检测: 已关闭 ✅", "#4caf50")
        else:
            self._set_lbl(self.fix_det_lbl, "连通性检测: 默认", "#e53935")

        if status.ntp_adapted:
            self._set_lbl(self.fix_ntp_lbl, f"NTP 服务器: {status.ntp_server} ✅", "#4caf50")
        else:
            cur = status.ntp_server or "Google 默认"
            self._set_lbl(self.fix_ntp_lbl, f"NTP 服务器: {cur}（建议改为国内源）", "#e53935")

        if status.http_proxy:
            self._set_lbl(self.fix_proxy_lbl, f"HTTP 代理: {status.http_proxy}", "#444")
            if ":" in status.http_proxy:
                host, _, port = status.http_proxy.partition(":")
                self.proxy_host.setText(host)
                self.proxy_port.setText(port)
        else:
            self._set_lbl(self.fix_proxy_lbl, "HTTP 代理: 未设置", "#444")

    def _set_lbl(self, lbl: QLabel, text: str, color: str) -> None:
        lbl.setText(text)
        lbl.setStyleSheet(f"color: {color}; padding: 2px;")

    @Slot(object)
    def _on_wifi_info(self, info: WifiInfo) -> None:
        """回填 Wi-Fi 信息。"""
        lines = [
            f"连接状态: {'已连接 ✅' if info.connected else '未连接 / 未知'}",
            f"SSID: {info.ssid or '（未读取到）'}",
            f"IP: {info.ip or '--'} · 网关: {info.gateway or '--'}",
            f"频段: {info.band or '未知'} · 信道: {info.channel or '未知'}",
            f"链路速率: {info.link_speed_mbps or '--'} Mbps · 信号: {info.signal_str}",
        ]
        self.wifi_lbl.setText("\n".join(lines))

    @Slot(object)
    def _on_ping_result(self, result: PingResult) -> None:
        """回填 ping 结果。"""
        color = "#4caf50" if result.ok else "#e53935"
        self.ping_result_lbl.setText(result.summary)
        self.ping_result_lbl.setStyleSheet(
            f"color: {color}; font-size: 14px; font-weight: bold; padding: 4px;")

    @Slot(object)
    def _on_dev_status(self, status: DevModeStatus) -> None:
        """回填开发者模式状态徽章。"""
        text, color = status.summary
        self.dev_badge.setText(text)
        self.dev_badge.setStyleSheet(
            f"font-size: 16px; font-weight: bold; padding: 10px; "
            f"border-radius: 6px; background: {color}22; color: {color};")
        self.dev_serial_lbl.setText(f"设备: {status.serial or '未检测到'} · adb 状态: {status.adb_state}")

    @Slot(str, bool)
    def _on_op_result(self, msg: str, ok: bool) -> None:
        self.status_label.setText(msg)
        if ok:
            self.status_label.setStyleSheet("color: #4caf50;")
        else:
            self.status_label.setStyleSheet("color: #e53935;")

    # ------------------------------------------------------------------ 操作

    def _apply_fix(self) -> None:
        """一键修复：关门户检测 + 国内 NTP。"""
        ret = QMessageBox.question(
            self, "应用网络适配",
            "将执行：\n1. 关闭强制门户检测 (captive_portal_mode=0)\n"
            "2. 关闭连通性检测 (captive_portal_detection_enabled=0)\n"
            "3. NTP 服务器改为国内源\n\n继续？")
        if ret != QMessageBox.Yes:
            return
        ok1 = self.ctx.network.set_captive_portal_mode(0)
        ok2 = self.ctx.network.set_detection_enabled(0)
        ok3 = self.ctx.network.set_ntp_server(self.ntp_combo.currentText().strip())
        msgs = [
            f"强制门户检测: {'成功 ✅' if ok1 else '失败 ❌'}",
            f"连通性检测: {'成功 ✅' if ok2 else '失败 ❌'}",
            f"NTP 服务器: {'成功 ✅' if ok3 else '失败 ❌'}",
        ]
        QMessageBox.information(self, "修复结果", "\n".join(msgs))
        self._read_fix_status()

    def _apply_ntp(self) -> None:
        """应用 NTP 服务器选择。"""
        server = self.ntp_combo.currentText().strip()
        ok = self.ctx.network.set_ntp_server(server)
        self._sig.op_result.emit(f"NTP 服务器: {server} — {'成功' if ok else '失败'}", ok)
        self._read_fix_status()

    def _apply_proxy(self) -> None:
        """应用 HTTP 代理。"""
        host = self.proxy_host.text().strip()
        port = self.proxy_port.text().strip()
        if not host or not port:
            self._sig.op_result.emit("请填写代理 IP 与端口", False)
            return
        ok = self.ctx.network.set_http_proxy(host, port)
        self._sig.op_result.emit(f"代理: {host}:{port} — {'成功' if ok else '失败'}", ok)

    def _apply_dns(self) -> None:
        """应用私有 DNS。"""
        dns = self.dns_edit.text().strip()
        ok = self.ctx.network.set_private_dns(dns)
        self._sig.op_result.emit(f"私有 DNS: {dns or '已清除'} — {'成功' if ok else '失败'}", ok)

    def _clear_proxy(self) -> None:
        """清除代理。"""
        ok = self.ctx.network.clear_http_proxy()
        self._sig.op_result.emit(f"清除代理 — {'成功' if ok else '失败'}", ok)

    def _run_ping(self) -> None:
        """执行 ping 测试。"""
        target = self.ping_target.text().strip()
        if not target:
            target = "ntp.aliyun.com"
        if target == "网关":
            info = self.ctx.network.get_wifi_info()
            target = info.gateway or "192.168.1.1"
        self.ping_result_lbl.setText(f"正在测试 {target}…")
        self._pool.start(_PingTask(self.ctx.network, self._sig, target))

    def _restart_adb(self) -> None:
        """重启 adb 服务（唤起授权）。"""
        ok = self.ctx.network.restart_adb_server()
        self._sig.op_result.emit("已重启 adb 服务，若需授权请戴着头显确认弹窗", ok)
        # 稍后重新检测状态
        from PySide6.QtCore import QTimer as _QTimer
        _QTimer.singleShot(1500, self._read_dev_status)

    # ------------------------------------------------------------------ 生命周期

    def on_shown(self) -> None:
        self._refresh_all()

    def shutdown(self) -> None:
        pass

"""仅连接用户选择的局域网地址。配对码经标准输入传递，不写历史。"""
import ipaddress
import re
import subprocess
import time
from PySide6.QtCore import QSettings, QThreadPool, Signal, Slot, Qt
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QComboBox,
    QPushButton, QLineEdit, QCheckBox, QMessageBox, QGroupBox, QListWidget)


def endpoint(value):
    """限定为局域网 IPv4 和有效端口，避免把命令参数当地址。"""
    host, sep, port = value.strip().partition(":")
    ip = ipaddress.IPv4Address(host)
    if not any(ip in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("请填写私有局域网 IPv4 地址")
    port = port if sep else "5555"
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("端口应在 1 到 65535 之间")
    return f"{ip}:{int(port)}"


def discover(text):
    """仅展示 ADB 广播的服务，区分配对与连接端口。"""
    results = []
    for line in text.splitlines():
        if "_adb" not in line:
            continue
        try:
            addr = endpoint(line.split()[-1])
        except ValueError:
            continue
        results.append(("配对" if "pairing" in line else "连接", addr))
    return results


class WirelessView(QWidget):
    ready = Signal(object)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.store = QSettings("QuestPanel", "Wireless")
        self.busy = False
        self.next_retry = 0
        self.retries = 0
        self.ready.connect(self._show)
        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        box = QGroupBox("连接头显")
        panel = QVBoxLayout(box)
        note = QLabel("只在可信局域网启用无线 ADB。支持无线调试的固件可先配对，再使用连接端口。两者通常不同。")
        note.setWordWrap(True)
        panel.addWidget(note)
        row = QHBoxLayout()
        self.host = QComboBox()
        self.host.setEditable(True)
        self.host.addItems(self.store.value("history", [], list))
        self.host.lineEdit().setPlaceholderText("设备 IP:端口，默认 5555")
        row.addWidget(self.host, 1)
        for name, op in [("连接", "connect"), ("断开", "disconnect"), ("USB 转无线", "usb"), ("忘记地址", "forget")]:
            btn = QPushButton(name)
            btn.clicked.connect(lambda _, action=op: self.run(action))
            row.addWidget(btn)
        panel.addLayout(row)
        self.auto = QCheckBox("断开后自动重连此地址")
        self.auto.setChecked(bool(self.store.value("auto", "")) and self.host.currentText() == self.store.value("auto"))
        self.auto.clicked.connect(self._remember)
        self.host.currentTextChanged.connect(self._sync)
        panel.addWidget(self.auto)
        layout.addWidget(box)
        group = QGroupBox("无线配对与发现")
        body = QVBoxLayout(group)
        row = QHBoxLayout()
        self.code = QLineEdit()
        self.code.setEchoMode(QLineEdit.Password)
        self.code.setMaxLength(6)
        self.code.setPlaceholderText("设备显示的 6 位配对码")
        row.addWidget(self.code)
        for name, op in [("使用上方地址配对", "pair"), ("发现设备", "mdns")]:
            button = QPushButton(name)
            button.clicked.connect(lambda _, a=op: self.run(a))
            row.addWidget(button)
        body.addLayout(row)
        self.found = QListWidget()
        self.found.itemClicked.connect(lambda item: self.host.setCurrentText(item.text().split()[-1]))
        body.addWidget(self.found)
        layout.addWidget(group)
        self.status = QLabel("点击发现结果可填入地址。配对码不会保存。")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def _sync(self, value):
        self.auto.setChecked(bool(value) and value == self.store.value("auto", ""))

    def _remember(self, checked):
        try:
            addr = endpoint(self.host.currentText()) if checked else ""
            self.store.setValue("auto", addr)
            if addr:
                self._history(addr)
            self.next_retry = 0
            self.retries = 0
        except ValueError as exc:
            self.status.setText(str(exc))
            self.auto.setChecked(False)

    def _history(self, addr):
        entries = [addr] + [x for x in self.store.value("history", [], list) if x != addr][:9]
        self.store.setValue("history", entries)
        self.host.clear()
        self.host.addItems(entries)

    def reconnect(self, targets):
        # 不在已有 USB 会话或其他目标窗口中插入新设备。
        target = self.store.value("auto", "")
        if not target or self.busy or self.ctx.adb.serial not in (None, target):
            return
        if targets:
            if any(d.serial == target for d in targets):
                self.retries = 0
            return
        if time.monotonic() >= self.next_retry:
            self.retries += 1
            self.next_retry = time.monotonic() + min(120, 5 * 2 ** min(5, self.retries))
            self.run("connect", target)

    def run(self, op, saved=None):
        if self.busy:
            return
        try:
            addr = endpoint(saved or self.host.currentText()) if op not in ("usb", "mdns") else ""
            if op == "forget":
                if self.store.value("auto") == addr:
                    self._remember(False)
                self.store.setValue("history", [a for a in self.store.value("history", [], list) if a != addr])
                self.host.clear()
                self.host.addItems(self.store.value("history", [], list))
                return
            if op == "disconnect" and self.store.value("auto") == addr:
                self._remember(False)
                self.auto.setChecked(False)
            code = self.code.text() if op == "pair" else ""
            if op == "pair":
                if not re.fullmatch("[0-9]{6}", code):
                    raise ValueError("请输入六位配对码")
                self.code.clear()
            if op == "usb" and QMessageBox.question(self, "USB 转无线", "将在头显开启 TCP 5555 调试，可能中断 USB 任务。确认处于可信网络并继续？") != QMessageBox.Yes:
                return
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.busy = True
        self.status.setText("正在处理…")
        adb, tools, signal = self.ctx.adb, self.ctx.tools, self.ready

        def work():
            result, ok, dest = "", False, addr
            try:
                if op == "usb":
                    devices = [d for d in adb.list_devices() if d.state == "device" and (not adb.serial or d.serial == adb.serial)]
                    if len(devices) != 1 or ":" in devices[0].serial:
                        raise ValueError("请先选定一台通过 USB 连接的头显")
                    ok, result = tools.enable_wireless_adb()
                    dest = result if ok else ""
                else:
                    args = ["mdns", "services"] if op == "mdns" else [op, addr]
                    proc = subprocess.run([adb.resolve_adb(), *args], input=(code+"\n") if op=="pair" else None,
                        capture_output=True, text=True, encoding="utf8", errors="replace", timeout=15,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    result = (proc.stdout + proc.stderr).strip()
                    ok = proc.returncode == 0
                    if op == "connect":
                        ok = ok and any(d.serial == addr and d.state == "device" for d in adb.list_devices())
                    elif op == "pair":
                        ok = ok and "successfully paired" in result.lower()
                        result = "配对成功，请切换到连接端口" if ok else "配对失败，请检查配对码和端口"
            except Exception as exc:
                result = str(exc)
            signal.emit((op, ok, result, dest))
        QThreadPool.globalInstance().start(work)

    @Slot(object)
    def _show(self, data):
        self.busy = False
        op, ok, result, addr = data
        if op == "mdns":
            self.found.clear()
            self.found.addItems([f"{kind}    {address}" for kind, address in discover(result)])
            if ok:
                result = f"发现 {self.found.count()} 个服务"
        elif ok and op in ("connect", "usb"):
            self._history(addr)
        self.status.setText(("成功 · " if ok else "未完成 · ") + result[:320])

"""本机历史与只读诊断。只存白名单聚合指标，原始 dumpsys 不落盘。"""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path


class DiagnosticsService:
    """每次独立打开数据库，供不同采样线程安全调用。"""

    def __init__(self, device, path=None):
        self.device = device
        self.path = Path(path) if path else Path(__file__).resolve().parents[2] / "runtime" / "monitor.sqlite3"

    def _db(self):
        self.path.parent.mkdir(exist_ok=True, parents=True)
        db = sqlite3.connect(self.path, timeout=2)
        db.execute("CREATE TABLE IF NOT EXISTS samples(id INTEGER PRIMARY KEY, target TEXT, kind TEXT, stamp TEXT, data TEXT)")
        db.execute("CREATE INDEX IF NOT EXISTS target_idx ON samples(target,kind,id)")
        db.execute("CREATE TABLE IF NOT EXISTS profiles(app TEXT PRIMARY KEY, preset TEXT)")
        return db

    @staticmethod
    def token(text):
        """设备及应用标识只存摘要，不随报告导出。"""
        return hashlib.sha256(text.encode()).hexdigest()

    def save(self, serial, kind, data):
        if not serial or serial.lower() == "unknown":
            return
        target = self.token(serial)
        with closing(self._db()) as db, db:
            db.execute("INSERT INTO samples(target,kind,stamp,data) VALUES(?,?,?,?)",
                       (target, kind, datetime.now().astimezone().isoformat(timespec="seconds"),
                        json.dumps(data, ensure_ascii=False)))
            # 对每台设备分别限制历史长度。
            limit = 100 if kind == "诊断" else 5000
            db.execute("DELETE FROM samples WHERE target=? AND kind=? AND id <= "
                       "(SELECT id FROM samples WHERE target=? AND kind=? ORDER BY id DESC LIMIT 1 OFFSET ?)",
                       (target, kind, target, kind, limit))

    def history(self, serial, kind):
        with closing(self._db()) as db:
            rows = [(stamp, json.loads(raw)) for stamp, raw in db.execute(
                "SELECT stamp,data FROM samples WHERE target=? AND kind=? ORDER BY id DESC",
                (self.token(serial), kind))]
        # 旧版曾误读充电器电压及零条错误标题。保留原记录，只在展示和导出时标为无效。
        if kind == "诊断":
            for _, row in rows:
                if (row.get("电压 (mV)") or 0) > 20000:
                    row["电压 (mV)"] = None
                if row.get("相机错误关键词") == "有，可能为历史记录":
                    row["相机错误关键词"] = "旧版未核实"
        return rows

    def resources(self):
        """仅交互查询进程名，不把进程明细保存到脱敏记录中。"""
        raw = self.device._read_sections({
            "disk": "dumpsys diskstats | grep -E '^[A-Za-z ]+ Size: [0-9]+$'",
            "rss": "dumpsys meminfo | head -n 30",
        })
        names = {"App":"应用", "App Data":"应用数据", "Videos":"视频", "Photos":"图片",
                 "Downloads":"下载", "Audio":"音频", "Other":"其他"}
        disk = {names[name]: int(size) for name, size in re.findall(
            r"^([A-Za-z ]+) Size: (\d+)$", raw.get("disk", ""), re.M) if name in names}
        # RSS 包含共享页，不把各进程占用累加为总内存。
        rss = []
        if "Total RSS by process" in raw.get("rss", ""):
            rss = [(name, int(value.replace(",", ""))/1024)
                   for value, name in re.findall(r"([\d,]+)K:\s+([^\s]+)\s+\(pid ", raw["rss"])][:12]
        return disk, rss

    def profile(self, serial, package, name=None):
        """应用只关联预设名，实际写入仍需用户逐次确认。"""
        if not serial or serial.lower() == "unknown" or not package:
            raise ValueError("未识别设备或活动应用")
        key = self.token(serial + "/" + package)
        with closing(self._db()) as db, db:
            if name is not None:
                db.execute("INSERT OR REPLACE INTO profiles VALUES(?,?)", (key, name))
            row = db.execute("SELECT preset FROM profiles WHERE app=?", (key,)).fetchone()
            return row[0] if row else ""

    @staticmethod
    def foreground(text):
        """只识别 Android 焦点，不声称等于实际 VR 合成层。"""
        match = re.search(r"(?:mCurrentFocus|mResumedActivity|topResumedActivity).*?\s([\w.]+)/", text)
        return match[1] if match else ""

    def inspect(self):
        raw = self.device._read_sections({
            "serial": "getprop ro.serialno",
            "build": "getprop ro.build.version.incremental",
            "focus": "dumpsys window windows | grep mCurrentFocus; dumpsys activity activities | grep -E 'topResumedActivity|mResumedActivity'",
            "awake": "dumpsys power | grep -m1 mWakefulness=",
            "shell": "pidof com.oculus.vrshell",
            "disabled": "pm list packages -d",
            "input": "dumpsys input | grep -iE 'device [0-9]+:|name:|controller|gamepad|keyboard|mouse'",
            "battery": "dumpsys battery",
            "camera": "dumpsys media.camera | grep -iE 'camera.*error|error.*camera' | head -n 8",
            "thermal": "dumpsys thermalservice | grep 'Thermal Status'",
        })
        package = self.foreground(raw.get("focus", ""))
        serial = raw.get("serial", "")
        if not serial or serial.lower() == "unknown":
            raise ValueError("未获得设备标识，请检查连接与 USB 调试授权")
        devices = raw.get("input", "")
        peripherals = [label for label, pattern in (
            ("左手柄", r"left.*(?:touch|controller)|(?:touch|controller).*left"),
            ("右手柄", r"right.*(?:touch|controller)|(?:touch|controller).*right"),
            ("游戏手柄", r"gamepad|dualshock|dualsense|xbox"),
            ("键盘", r"(?:usb|bluetooth).*keyboard"),
            ("鼠标", r"(?:usb|bluetooth).*mouse"),
        ) if re.search(pattern, devices, re.I)]
        def number(text, key):
            # 精确匹配行首字段，避免把 Max charging voltage 当成电池电压。
            match = re.search(r"^\s*" + re.escape(key) + r":\s*(\d+)", text, re.I | re.M)
            return int(match[1]) if match else None

        battery = raw.get("battery", "")
        build = raw.get("build", "")
        # 设备即使没有错误，也会输出 Camera error traces (0) 标题。
        camera = raw.get("camera", "")
        count = re.search(r"Camera error traces\s*\((\d+)\)", camera, re.I)
        camera_status = f"系统记录 {int(count[1])} 条" if count else ("有关键词，需核查" if camera else "未检出")
        wake = raw.get("awake", "").partition("=")[2].strip()
        data = {
            "系统构建号": build if re.fullmatch(r"\d{5,20}", build) else "未公开",
            "安卓焦点": "系统桌面" if package == "com.oculus.vrshell" else "其他应用" if package else "未知",
            "VR Shell 进程": "检测到" if re.fullmatch(r"[\d ]+", raw.get("shell", "")) else "未检出",
            "VR Shell 禁用记录": "有" if "package:com.oculus.vrshell" in raw.get("disabled", "").splitlines() else "未检出",
            "头显状态": {"Awake":"已唤醒","Asleep":"休眠","Dozing":"待机"}.get(wake,"未知"),
            "相机错误关键词": camera_status,
            "输入设备线索": "、".join(peripherals) or "未公开或未识别",
            "系统热状态码": number(raw.get("thermal", ""), "Thermal Status"),
            "电量 (%)": number(battery, "level"),
            "电压 (mV)": number(battery, "voltage"),
            "电池温度 (°C)": number(battery, "temperature"),
        }
        if data["电池温度 (°C)"] is not None:
            data["电池温度 (°C)"] /= 10
        self.save(serial, "诊断", data)
        return serial, package, data

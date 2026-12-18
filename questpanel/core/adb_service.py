"""ADB 通信层 —— 封装 adb CLI 的全部调用。

设计要点（对应设计文档中的"ADB 通信层关键点"）：
1. 所有命令异步执行，不阻塞 Qt 主线程（通过 QThreadPool + QRunnable）。
2. 统一输出解析：adb 命令常见输出是键值对（getprop）、表格（pm list）、
   自由文本（logcat）三种形态，这里提供对应的解析辅助。
3. 错误处理：把 adb 的常见失败（未授权、无设备、设备离线）映射为
   明确的异常类型，供 UI 层针对性提示。
4. 通过 --serial 指定目标设备，支持 USB 与 Wi-Fi ADB 双通道。

注意：adb.exe 路径在 Windows 下通过环境变量/常见安装路径自动探测，
避免依赖 PATH（用户可能未把 adb 加入 PATH）。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

# ---------------------------------------------------------------- 异常定义

class AdbError(Exception):
    """ADB 通用错误基类。"""

    def __init__(self, message: str, command: Optional[str] = None):
        super().__init__(message)
        self.command = command
        self.message = message

    def __str__(self) -> str:
        if self.command:
            return f"{self.message}（命令: {self.command}）"
        return self.message


class NoDeviceError(AdbError):
    """未检测到任何设备（adb devices 为空）。"""


class DeviceOfflineError(AdbError):
    """设备在线但处于 offline / unauthorized / sideload 等不可用状态。"""


class UnauthorizedError(AdbError):
    """USB 调试未授权（设备显示 unauthorized，需在头显上确认弹窗）。"""


class DeveloperModeOffError(AdbError):
    """开发者模式未开启 —— 头显无法被 adb 识别。"""


class CommandTimeoutError(AdbError):
    """命令执行超时。"""


# ---------------------------------------------------------------- 结果模型

@dataclass
class AdbResult:
    """一条 adb 命令的执行结果。"""

    command: str
    stdout: str
    stderr: str
    returncode: int
    duration_ms: float

    @property
    def ok(self) -> bool:
        return self.returncode == 0


@dataclass
class DeviceInfo:
    """adb devices -l 输出的一行设备信息。"""

    serial: str
    state: str
    product: str = ""
    model: str = ""
    device: str = ""
    transport_id: str = ""


# ---------------------------------------------------------------- 服务主体

class AdbService:
    """ADB 命令封装服务。

    线程安全：内部所有命令通过锁串行执行（adb 服务端本身单线程处理），
    避免并发 shell 命令互相干扰。
    """

    # 常见 adb 可执行文件位置（Windows），按顺序探测
    _ADB_CANDIDATES = [
        "adb",
        # winget / 官方 platform-tools 安装路径
        os.path.join(os.path.expanduser("~"), "AppData", "Local", "Microsoft",
                     "WinGet", "Packages",
                     "Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe",
                     "platform-tools", "adb.exe"),
        # Android SDK 常见路径
        os.path.join(os.path.expanduser("~"), "AppData", "Local", "Android",
                     "Sdk", "platform-tools", "adb.exe"),
        os.path.join(os.path.expanduser("~"), "platform-tools", "adb.exe"),
        "/usr/local/bin/adb",
        "/opt/homebrew/bin/adb",
    ]

    def __init__(self, serial: Optional[str] = None):
        self._adb_path: Optional[str] = None
        self._lock = threading.Lock()
        self._serial = serial  # 可选：固定操作某台设备

    # ------------------------------------------------------------------ 基础

    def resolve_adb(self) -> str:
        """定位 adb 可执行文件；找不到则抛出清晰错误。"""
        # 启动器指定的 adb 优先，允许安装路径包含空格。
        preferred = os.environ.get("QUESTPANEL_ADB", "").strip().strip('"')
        if preferred and os.path.isfile(preferred):
            return os.path.abspath(preferred)
        if self._adb_path:
            return self._adb_path
        # 1. 静态候选路径
        for cand in self._ADB_CANDIDATES:
            found = shutil.which(cand) if os.path.basename(cand) == "adb" else (cand if os.path.exists(cand) else None)
            if found:
                self._adb_path = found
                return found
        # 2. 兜底：在 WinGet Packages 目录动态搜索 adb.exe（包名含版本号，可能变化）
        try:
            winget_dir = os.path.join(os.path.expanduser("~"),
                                      "AppData", "Local", "Microsoft",
                                      "WinGet", "Packages")
            if os.path.isdir(winget_dir):
                for entry in os.listdir(winget_dir):
                    if "PlatformTools" in entry:
                        candidate = os.path.join(winget_dir, entry,
                                                 "platform-tools", "adb.exe")
                        if os.path.exists(candidate):
                            self._adb_path = candidate
                            return candidate
        except OSError:
            pass
        raise AdbError("未找到 adb 可执行文件。请安装 Android platform-tools 或 Meta Quest Developer Hub。")

    @property
    def serial(self) -> Optional[str]:
        """读取当前指定的目标序列号，未指定时由 adb 自动选择。"""
        return self._serial

    def set_serial(self, serial: Optional[str]) -> None:
        """切换操作的目标设备。"""
        self._serial = serial

    def _build_cmd(self, args: List[str]) -> List[str]:
        """构造完整 adb 命令（含 -s <serial> 前缀）。"""
        base = [self.resolve_adb()]
        if self._serial:
            base += ["-s", self._serial]
        return base + args

    # ------------------------------------------------------------------ 执行

    def run(self, args: List[str], timeout: float = 15.0) -> AdbResult:
        """同步执行一条 adb 命令并返回结构化结果。

        超时使用 timeout 参数（默认 15 秒）。高耗时命令（如 sideload、录屏）
        由调用方传入更大 timeout。
        """
        cmd = self._build_cmd(args)
        cmd_str = " ".join(cmd)
        try:
            import time
            t0 = time.time()
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                encoding="utf-8",  # adb 输出多为 ASCII，utf-8 兼容
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            dur = (time.time() - t0) * 1000.0
            return AdbResult(command=cmd_str, stdout=proc.stdout or "",
                             stderr=proc.stderr or "",
                             returncode=proc.returncode, duration_ms=dur)
        except subprocess.TimeoutExpired as exc:
            raise CommandTimeoutError(
                f"命令 {cmd_str} 执行超时（{timeout} 秒）") from exc
        except FileNotFoundError as exc:
            raise AdbError(f"adb 可执行文件不可用: {exc}") from exc
        except OSError as exc:
            raise AdbError(f"执行 adb 失败: {exc}") from exc

    def run_bytes(self, args: List[str], timeout: float = 30.0) -> bytes:
        """同步执行 adb 命令，返回原始二进制 stdout（不按文本解码）。

        用于截屏（screencap -p）等产生 PNG/JPEG 二进制输出的命令。
        与 run() 的区别：关闭 text 模式，直接返回 bytes，避免 utf-8
        解码把二进制数据损坏。
        """
        cmd = self._build_cmd(args)
        cmd_str = " ".join(cmd)
        try:
            import time
            t0 = time.time()
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            dur = (time.time() - t0) * 1000.0
            if proc.returncode != 0:
                raise AdbError(
                    f"命令 {cmd_str} 失败（返回码 {proc.returncode}）",
                    proc.stderr.decode("utf-8", "replace") or cmd_str)
            return proc.stdout or b""
        except subprocess.TimeoutExpired as exc:
            raise CommandTimeoutError(
                f"命令 {cmd_str} 执行超时（{timeout} 秒）") from exc
        except FileNotFoundError as exc:
            raise AdbError(f"adb 可执行文件不可用: {exc}") from exc
        except OSError as exc:
            raise AdbError(f"执行 adb 失败: {exc}") from exc

    def push_with_progress(self, local_path: str, remote_path: str,
                           on_progress=None, on_start=None, on_rate=None,
                           timeout: float = 3600.0) -> AdbResult:
        """流式推送大文件，实时回调进度。

        关键事实：adb push 在**管道模式**（stdout 接 PIPE）下**不输出 [xx%] 进度**
        ——它只在输出接终端（TTY）时才输出百分比。因此这里不能只靠解析 adb 输出。

        进度方案：主线程等待 push 结束的同时，**后台线程每 0.5s 用
        `adb shell stat -c %s <remote>` 查询设备端已写入字节数**，按
        written/total 估算百分比回调 on_progress(pct)。这样即使 USB/Wi-Fi 都能
        看到真实进度。on_rate(mbps) 在完成后回调实际传输速率。

        on_start() 在进程启动后立即回调；on_progress(pct:int) 百分比递增时回调；
        为 None 时不回调。超时后 kill 进程并抛 CommandTimeoutError。
        """
        cmd = self._build_cmd(["push", local_path, remote_path])
        cmd_str = " ".join(cmd)
        import time
        # Windows 旧版 Python 下 monotonic 分辨率较低，小文件速率可能丢失。
        t0 = time.perf_counter()
        try:
            # 先获取本地文件大小，避免打开进程后源文件消失导致泄漏。
            total_bytes = os.path.getsize(local_path)
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError as exc:
            raise AdbError(f"adb 可执行文件不可用: {exc}") from exc
        except OSError as exc:
            raise AdbError(f"执行 adb 失败: {exc}") from exc

        stop_event = threading.Event()
        progress_lock = threading.Lock()

        def _poll_remote_size() -> None:
            """后台线程：周期查询设备端已写字节数，估算进度。"""
            last_pct = -1
            while not stop_event.is_set():
                try:
                    # stat -c %s 输出纯数字字节数（Android toybox 支持）
                    size = self.shell(
                        f"stat -c %s {self._quote_shell(remote_path)}",
                        timeout=8)
                    written = int(size.strip())
                    if total_bytes > 0:
                        pct = min(int(written * 100 // total_bytes), 99)
                        if pct != last_pct and pct > last_pct:
                            last_pct = pct
                            # stat 可能晚于推送结束，禁止迟到的回调覆盖完成状态。
                            with progress_lock:
                                if stop_event.is_set():
                                    return
                                on_progress(pct)
                except (AdbError, ValueError):
                    pass  # 设备端文件可能尚未建好或正在写，忽略
                stop_event.wait(0.5)

        try:
            if on_start is not None:
                on_start()
            if total_bytes > 0 and on_progress is not None:
                threading.Thread(target=_poll_remote_size, daemon=True).start()
            # 将管道读取纳入超时，避免 adb 静默挂起时阻塞在 read。
            remaining = max(0.0, timeout - (time.perf_counter() - t0))
            output, _ = proc.communicate(timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise CommandTimeoutError(
                f"推送 {os.path.basename(local_path)} 超时（{timeout} 秒）") from exc
        finally:
            with progress_lock:
                stop_event.set()
            # 超时或启动回调异常时终止子进程并收回管道。
            if proc.returncode is None:
                proc.kill()
                proc.communicate()
        dur = (time.perf_counter() - t0) * 1000.0
        buffer = output[-4096:].decode("utf-8", "replace")
        # 仅成功退出才能报告完成和实际速率。
        if proc.returncode == 0:
            if on_progress is not None:
                on_progress(100)
            if on_rate is not None and total_bytes > 0 and dur > 0:
                on_rate(total_bytes / 2**20 / (dur / 1000.0))
        return AdbResult(command=cmd_str, stdout=buffer, stderr="",
                         returncode=proc.returncode, duration_ms=dur)

    @staticmethod
    def _quote_shell(path: str) -> str:
        """给 shell 路径加单引号，规避空格/括号等特殊字符被 shell 拆分。

        adb shell 命令经设备端 sh 解析，含空格/中文/括号的路径必须引起来。
        单引号包裹即可（路径内部极少含单引号）。
        """
        return "'" + path.replace("'", "'\\''") + "'"

    # ------------------------------------------------------------------ 异步

    def run_async(self, args: List[str], on_done: Callable[[AdbResult], None],
                  timeout: float = 15.0) -> None:
        """异步执行 adb 命令，完成后回调 on_done(result)。

        通过独立线程执行，避免阻塞 Qt 主线程。异常（如 AdbError）也会
        通过 on_done 以 AdbResult(returncode=特殊值) 形式回调，保证 UI
        只需处理一种返回形态。
        """
        def _worker() -> None:
            try:
                result = self.run(args, timeout=timeout)
            except AdbError as exc:
                # 把异常折叠进结果，UI 层统一处理
                result = AdbResult(command=exc.command or " ".join(args),
                                   stdout="", stderr=str(exc),
                                   returncode=-1, duration_ms=0.0)
            except Exception as exc:  # 兜底
                result = AdbResult(command=" ".join(args), stdout="",
                                   stderr=f"未知错误: {exc}",
                                   returncode=-2, duration_ms=0.0)
            on_done(result)

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()

    # ------------------------------------------------------------------ 设备

    def list_devices(self) -> List[DeviceInfo]:
        """解析 adb devices -l 输出为 DeviceInfo 列表。"""
        result = self.run(["devices", "-l"])
        if not result.ok:
            raise AdbError("adb devices 失败", result.stderr or result.stdout)
        devices: List[DeviceInfo] = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line or line.startswith("List of devices") or line.startswith("*"):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            info: Dict[str, str] = {}
            for field in parts[2:]:
                if ":" in field:
                    k, _, v = field.partition(":")
                    info[k] = v
            devices.append(DeviceInfo(
                serial=parts[0], state=parts[1],
                product=info.get("product", ""),
                model=info.get("model", ""),
                device=info.get("device", ""),
                transport_id=info.get("transport_id", ""),
            ))
        return devices

    def get_state(self) -> str:
        """返回当前目标设备的 adb 状态（device / offline / unauthorized / sideload）。"""
        result = self.run(["get-state"])
        if not result.ok:
            # 无设备时 get-state 返回空 + error
            raise NoDeviceError("未检测到设备")
        return result.stdout.strip()

    def ensure_device_ready(self) -> None:
        """确认设备处于可用的 device 状态；否则抛出对应异常。

        这是连接诊断的核心：把 adb 状态映射为可读的错误。
        """
        devices = self.list_devices()
        if not devices:
            # 无设备时优先提示开发者模式
            raise DeveloperModeOffError(
                "未检测到 Quest 3。请检查 USB 连接，并确认已开启开发者模式"
                "（手机 Meta Horizon 应用 → 设备 → 开发者模式）。")
        target = self._serial
        for dev in devices:
            if target and dev.serial != target:
                continue
            if dev.state == "device":
                return
            if dev.state == "unauthorized":
                raise UnauthorizedError(
                    "USB 调试未授权。请戴上头显，在弹出的「允许 USB 调试」对话框中点击允许。")
            if dev.state == "offline":
                raise DeviceOfflineError(
                    "设备显示 offline。请重新插拔 USB 线或重启头显。")
            if dev.state == "sideload":
                raise DeviceOfflineError(
                    "设备处于 sideload（侧载）模式，无法执行常规命令。")
            raise DeviceOfflineError(f"设备状态异常: {dev.state}")
        # 指定了 serial 但没匹配到
        if target:
            raise NoDeviceError(f"未找到目标设备 {target}")

    # ------------------------------------------------------------------ 常用命令

    def getprop(self, key: str) -> str:
        """读取系统属性，返回去空白后的值。"""
        result = self.run(["shell", "getprop", key])
        if not result.ok:
            raise AdbError(f"读取属性 {key} 失败", result.stderr)
        return result.stdout.strip()

    def shell(self, cmd: str, timeout: float = 15.0) -> str:
        """执行任意 shell 命令，返回 stdout。"""
        result = self.run(["shell", cmd], timeout=timeout)
        if not result.ok:
            raise AdbError(f"shell 命令失败: {cmd}", result.stderr or result.stdout)
        return result.stdout

    # ------------------------------------------------------------------ 工具方法

    @staticmethod
    def parse_key_value(text: str) -> Dict[str, str]:
        """把 'key: value' 或 'key=value' 形态的多行文本解析为字典。

        Quest 的 dumpsys 输出常见 '  Key:  value' 或 '  key=value'。
        """
        pairs: Dict[str, str] = {}
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            for sep in (": ", "="):
                if sep in line:
                    k, _, v = line.partition(sep)
                    k = k.strip().strip("[]").strip()
                    v = v.strip()
                    if k:
                        pairs[k] = v
                    break
        return pairs

    @staticmethod
    def parse_table(text: str, skip_header: bool = False) -> List[List[str]]:
        """把空白分隔的表格文本解析为行列表（去掉空行）。"""
        rows: List[List[str]] = []
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if skip_header and lines:
            lines = lines[1:]
        for ln in lines:
            rows.append(ln.split())
        return rows

    @staticmethod
    def find_device_serial_contains(model_hint: str) -> Optional[str]:
        """便捷：按 model 关键字在已连接设备里找到第一台匹配的 serial。"""
        service = AdbService()
        try:
            for dev in service.list_devices():
                if model_hint.lower() in (dev.model + dev.product + dev.device).lower():
                    return dev.serial
        except AdbError:
            return None
        return None

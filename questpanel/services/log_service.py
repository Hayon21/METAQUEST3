"""日志与诊断服务层。

封装 Quest 日志获取与性能追踪：
- logcat 实时流式读取（可按标签/级别过滤）
- Perfetto 性能追踪启动/停止/拉取

logcat 是持续输出的流，本服务用独立线程后台读取，通过回调把
新行推送给 UI；UI 侧负责过滤与展示。

【安全边界】Perfetto 追踪文件可较大，且会轻微影响设备性能，
本层只提供启动/停止/导出，不提供无限制的低层命令入口。
"""

from __future__ import annotations

import os
import subprocess
import threading
from typing import Callable, List, Optional

from core.adb_service import AdbError, AdbService


class LogStream:
    """后台读取 logcat 的流。

    start() 后独立线程持续读取，逐行回调 on_line。
    stop() 终止流。支持按 tag / level 过滤。
    """

    def __init__(self, adb: AdbService, on_line: Callable[[str], None],
                 tag_filter: str = "", level: str = "",
                 include_preexisting: bool = True):
        self.adb = adb
        self.on_line = on_line
        self.tag_filter = tag_filter
        self.level = level
        self.include_preexisting = include_preexisting
        self._proc: Optional[subprocess.Popen] = None
        self._running = False
        self.error = ""
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        """启动 logcat 流。"""
        if self._running:
            return
        # 使用统一设备选择逻辑和固定格式，便于按标签、级别过滤。
        cmd = self.adb._build_cmd(["logcat", "-v", "threadtime"])
        if not self.include_preexisting:
            cmd += ["-T", "1"]
        self.error = ""
        self._running = True
        self._thread = threading.Thread(target=self._reader, args=(cmd,), daemon=True)
        self._thread.start()

    @property
    def running(self) -> bool:
        """供界面轮询日志流是否已结束。"""
        return self._running

    def _reader(self, cmd: List[str]) -> None:
        try:
            # 用 CREATE_NO_WINDOW 避免 Windows 弹黑窗
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                creationflags=creationflags,
            )
            # 用户可能在进程创建期间已点击停止。
            if not self._running:
                return
            for line in self._proc.stdout:
                if not self._running:
                    break
                self.on_line(line.rstrip())
        except Exception as exc:
            if self._running:
                self.error = f"日志读取失败：{exc}"
        finally:
            # 回收进程的等待只发生在读取线程。
            self.stop()
            if self._proc:
                with self._proc:
                    try:
                        self._proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        self._proc.kill()

    def stop(self) -> None:
        """停止 logcat 流。"""
        self._running = False
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:
                pass

    def set_filters(self, tag_filter: str, level: str) -> None:
        """更新过滤条件（对后续行生效，已有行由 UI 端重过滤）。"""
        self.tag_filter = tag_filter
        self.level = level


class LogService:
    """日志服务（logcat 流 + 单次快照）。"""

    def __init__(self, adb: AdbService):
        self.adb = adb

    def open_stream(self, on_line: Callable[[str], None],
                    tag_filter: str = "", level: str = "") -> LogStream:
        """创建并启动一个 logcat 流。"""
        stream = LogStream(self.adb, on_line, tag_filter, level)
        stream.start()
        return stream

    def get_logcat_snapshot(self, lines: int = 200, tag: str = "") -> List[str]:
        """一次性读取最近 lines 条日志（用于崩溃排查快照）。"""
        cmd = "logcat -t"  # -t 读取尾部
        try:
            out = self.adb.shell(f"{cmd} {lines}", timeout=15)
            return out.splitlines()
        except AdbError:
            return []

    # ------------------------------------------------------------------ 过滤辅助

    @staticmethod
    def parse_log_line(line: str) -> dict:
        """解析 logcat 单行为结构化字段（尽量兼容多种格式）。"""
        # 常见格式: 06-01 12:00:00.123  1234  5678 E Tag: message
        parts = line.split()
        if len(parts) < 6:
            return {"raw": line, "level": "", "tag": "", "message": line}
        # 级别通常是 parts[4]（E/I/W/D/V）
        level = parts[4] if len(parts) > 4 else ""
        # tag 是 ':' 前的部分
        rest = " ".join(parts[5:])
        tag = rest.split(":", 1)[0].strip() if ":" in rest else ""
        message = rest.split(":", 1)[1].strip() if ":" in rest else rest
        return {"raw": line, "level": level, "tag": tag, "message": message}


class PerfettoService:
    """Perfetto 性能追踪封装。

    Quest 3（Android）支持 Perfetto 追踪。开启后设备性能会轻微受影响，
    面板对普通用户折叠隐藏此功能。
    """

    def __init__(self, adb: AdbService):
        self.adb = adb
        self._running = False
        # Perfetto 常见输出路径（设备侧）
        self.trace_path = "/data/local/tmp/questpanel_perfetto.pb"

    def start_trace(self, duration_s: int = 15) -> bool:
        """启动一段 Perfetto 追踪（后台录制 duration_s 秒）。

        使用 shell 端 perfetto 命令；若无该命令则返回失败提示。
        """
        cmd = (f"perfetto -o {self.trace_path} -t {duration_s}s "
               f"-s 4096 --app com.oculus.vrshell")
        try:
            # 异步启动（perfetto 自带 -t 限时结束）
            subprocess.Popen(
                self.adb._build_cmd(["shell", cmd]),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._running = True
            return True
        except (OSError, AdbError):
            return False

    def stop_trace(self) -> bool:
        """终止追踪（若仍在运行）。"""
        if not self._running:
            return True
        try:
            self.adb.shell("perfetto --stop", timeout=10)
            self._running = False
            return True
        except AdbError:
            return False

    def pull_trace(self, local_dir: str) -> Optional[str]:
        """拉取追踪文件到本地，返回本地路径。"""
        try:
            out = self.adb.shell(f"ls {self.trace_path}", timeout=10)
            if self.trace_path not in out:
                return None
            local = os.path.join(local_dir, "questpanel_trace.pb")
            result = self.adb.run(["pull", self.trace_path, local], timeout=60)
            if result.ok:
                return local
        except AdbError:
            return None
        return None

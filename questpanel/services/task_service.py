"""跨工作线程的任务记录。回调只在界面线程主动操作时执行。"""
from dataclasses import dataclass, replace
from threading import RLock
from time import monotonic, strftime
from PySide6.QtCore import QObject, Signal


@dataclass
class Task:
    label: str
    started: str
    cancel: object = None
    retry: object = None
    pause: object = None
    percent: int = 0
    detail: str = ""
    state: str = "运行中"
    tick: float = 0.0


class TaskService(QObject):
    """限制进度通知频率，大文件传输也不会淹没界面线程。"""
    changed = Signal()
    completed = Signal(str, bool)

    def __init__(self):
        super().__init__()
        self.lock = RLock()
        self.items = {}
        self.sequence = 0

    def begin(self, label, cancel=None, retry=None, pause=None):
        with self.lock:
            self.sequence += 1
            key = self.sequence
            self.items[key] = Task(label, strftime("%H:%M:%S"), cancel, retry, pause)
            for old in list(self.items):
                if len(self.items) <= 200:
                    break
                if self.items[old].state in ("已完成", "未完成"):
                    del self.items[old]
        self.changed.emit()
        return key

    def update(self, key, percent, detail=""):
        with self.lock:
            row = self.items.get(key)
            if not row or row.state in ("已完成", "未完成"):
                return
            row.percent = min(99, max(0, int(percent or 0)))
            row.detail = str(detail)
            if monotonic() - row.tick < 0.12:
                return
            row.tick = monotonic()
        self.changed.emit()

    def finish(self, key, ok, detail=""):
        with self.lock:
            row = self.items.get(key)
            if not row or row.state in ("已完成", "未完成"):
                return
            row.state = "已完成" if ok else "未完成"
            row.detail = str(detail)
            row.cancel = row.pause = None
            if ok:
                row.percent = 100
                row.retry = None
        self.changed.emit()
        self.completed.emit(row.label, bool(ok))

    def rows(self):
        with self.lock:
            return [(k, replace(v)) for k, v in reversed(self.items.items())]

    def clear(self):
        with self.lock:
            self.items = {k: v for k, v in self.items.items() if v.state not in ("已完成", "未完成")}
        self.changed.emit()

    def control(self, key, action):
        with self.lock:
            row = self.items.get(key)
            if not row:
                return
            if action == "retry" and row.state != "未完成":
                return
            fn = getattr(row, action)
            if not fn:
                return
            paused = row.state != "已暂停"
        # 回调可能启动新任务，不能持锁调用。
        if action == "pause":
            fn(paused)
        else:
            fn()
        with self.lock:
            if row.state in ("运行中", "已暂停"):
                if action == "cancel":
                    row.state = "取消中"
                    row.cancel = row.pause = None
                elif action == "pause":
                    row.state = "已暂停" if paused else "运行中"
        self.changed.emit()

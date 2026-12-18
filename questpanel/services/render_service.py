"""显示与渲染调校服务层。

负责 Quest 渲染相关系统属性的读取、校验与写入：
- 读取当前生效值（getprop）
- 校验写入值合法性（防止非法值导致黑屏/启动循环）
- 写入并确认（setprop + 回读比对）
- 应用预设档位、一键恢复默认

【持久性警示】通过 setprop 写入的 debug.* 属性在重启/重连后会恢复默认。
本服务所有写入都返回一个结果对象，UI 据此提示用户"仅本次会话生效"。
"""

from __future__ import annotations

import json
import shlex
from threading import Lock
from dataclasses import dataclass
from typing import Dict, List, Optional

from core.adb_service import AdbError, AdbService
from core.device_models import PresetProfile
from core.quest_properties import (
    PROPERTY_BY_KEY, QUEST_PROPERTIES, get_presets, QuestProperty,
)


@dataclass
class SetPropResult:
    """一次属性写入的结果。"""

    key: str
    value: str
    applied: bool          # 是否成功写入
    verified: bool         # 回读是否一致
    message: str           # 用户可读的说明
    error: str = ""        # 失败原因


class RenderService:
    """显示渲染参数读写服务。"""

    def __init__(self, adb: AdbService):
        self.adb = adb
        # 最近一次快照只保留在内存，并与设备身份绑定。
        self._snapshot = {}
        self._serial = ""
        self._lock = Lock()

    @staticmethod
    def validate_values(values):
        """以界面选项及范围为准，防止自定义校验器跳过范围。"""
        if not isinstance(values, dict) or not values:
            raise ValueError("请至少勾选一个参数")
        for key, value in values.items():
            prop = PROPERTY_BY_KEY.get(key)
            if not prop or not isinstance(value, str):
                raise ValueError(f"未知参数或值类型错误：{key}")
            if prop.options:
                valid = value in prop.options
            else:
                valid = (value.isascii() and value.isdecimal() and len(value) <= 3
                         and prop.min_value <= int(value) <= prop.max_value
                         and str(int(value)) == value)
            if not valid:
                raise ValueError(f"{prop.label} 取值不在允许范围内")
        rate = values.get("debug.oculus.bitrate")
        limit = values.get("debug.oculus.maxBitrate")
        if rate and limit and int(rate) > int(limit):
            raise ValueError("编码比特率不能超过最大编码比特率")

    @classmethod
    def encode_profile(cls, name, values):
        """导出时不包含设备身份。"""
        if not isinstance(name, str) or not name.strip() or len(name) > 64 or not name.isprintable():
            raise ValueError("请输入 1 至 64 个可显示字符作为预设名")
        cls.validate_values(values)
        return json.dumps({"version": 1, "name": name.strip(), "values": values},
                          ensure_ascii=False, indent=2)

    @classmethod
    def decode_profile(cls, data):
        """拒绝不认识的预设版本及字段。"""
        if len(data) > 16384:
            raise ValueError("预设文件不能超过 16 KB")
        obj = json.loads(data)
        if (not isinstance(obj, dict) or set(obj) != {"version", "name", "values"}
                or type(obj["version"]) is not int or obj["version"] != 1):
            raise ValueError("无法识别预设格式或版本")
        cls.encode_profile(obj["name"], obj["values"])
        return obj["name"].strip(), obj["values"]

    @property
    def has_snapshot(self):
        """是否有待恢复的改动。"""
        return bool(self._snapshot)

    def apply_values(self, values, restore=False):
        """先读取全部原值，中途失败时保留已尝试项以便恢复。"""
        if not self._lock.acquire(blocking=False):
            raise ValueError("另一项渲染操作尚未完成")
        try:
            if not restore:
                self.validate_values(values)
            serial = self.adb.getprop("ro.serialno").strip()
            if not serial or serial.lower() == "unknown":
                raise ValueError("无法确认设备身份，已取消操作")
            if restore:
                if not self._snapshot or serial != self._serial:
                    raise ValueError("没有适用于当前设备的快照")
                values = dict(self._snapshot)
            else:
                before = {k: self.adb.getprop(k) for k in values}
                # 单项调整码率时也检查设备的另一项。
                pair = ("debug.oculus.bitrate", "debug.oculus.maxBitrate")
                if any(k in values for k in pair):
                    rates = [values[k] if k in values else self.adb.getprop(k) for k in pair]
                    if all(v.isascii() and v.isdecimal() for v in rates) and int(rates[0]) > int(rates[1]):
                        raise ValueError("码率超过上限，请同时调整两项")
                values = {k: v for k, v in values.items() if before[k] != v}
                if not values:
                    return []
                self._serial, self._snapshot = serial, {}

            results = []
            for key, value in values.items():
                if not restore:
                    self._snapshot[key] = before[key]
                result = self._write(key, value, True)
                results.append(result)
                if not result.verified:
                    break
                if restore:
                    del self._snapshot[key]
            return results
        finally:
            self._lock.release()

    def restore_snapshot(self):
        """仅恢复同一台设备的上次改动。"""
        return self.apply_values({}, restore=True)

    # ------------------------------------------------------------------ 读取

    def get_current_values(self) -> Dict[str, str]:
        """读取全部已定义属性的当前生效值（属性不存在则为空）。"""
        values: Dict[str, str] = {}
        for prop in QUEST_PROPERTIES:
            # 连接故障时及时退出，不重复等待其余各项超时。
            values[prop.key] = self.adb.getprop(prop.key)
        return values

    def get_prop_definition(self, key: str) -> Optional[QuestProperty]:
        """按属性键获取定义。"""
        return PROPERTY_BY_KEY.get(key)

    # ------------------------------------------------------------------ 写入

    def set_property(self, key: str, value: str, confirm_readback: bool = True) -> SetPropResult:
        """校验并写入一个属性。

        流程：
        1. 校验取值合法性（非法直接拒绝，避免黑屏）
        2. setprop 写入
        3. （可选）回读确认一致
        """
        prop = PROPERTY_BY_KEY.get(key)
        if prop is None:
            return SetPropResult(key=key, value=value, applied=False,
                                 verified=False, message="未知属性",
                                 error=f"未定义的属性 {key}")

        try:
            self.validate_values({key: value})
        except ValueError as exc:
            return SetPropResult(key, value, False, False, str(exc), str(exc))
        return self._write(key, value, confirm_readback)

    def _write(self, key, value, confirm_readback):
        """原始快照可能含空值，传给设备前统一安全引用。"""
        # 写入
        try:
            self.adb.shell(f"setprop {key} {shlex.quote(value)}", timeout=10)
        except AdbError as exc:
            return SetPropResult(key=key, value=value, applied=False,
                                 verified=False, message="写入失败",
                                 error=str(exc))

        # 回读确认
        verified = False
        if confirm_readback:
            try:
                readback = self.adb.getprop(key)
                verified = (readback.strip() == value)
            except AdbError:
                pass

        msg = "已应用（本次会话生效）"
        if confirm_readback and not verified:
            msg = "已写入但回读不一致，可能被系统覆盖"
        return SetPropResult(key=key, value=value, applied=True,
                             verified=verified, message=msg)

    # ------------------------------------------------------------------ 预设

    def apply_preset(self, profile: PresetProfile) -> List[SetPropResult]:
        """应用一个预设档位，返回每个属性的写入结果。"""
        return self._apply_builtin(profile.as_dict())

    def reset_all_to_default(self) -> List[SetPropResult]:
        """应用工具内置参考值，保留回退快照。"""
        return self._apply_builtin({p.key: p.default_value for p in QUEST_PROPERTIES
                                    if p.default_value})

    def _apply_builtin(self, values):
        """兼容性能页原有的逐项结果展示。"""
        try:
            return self.apply_values(values) or [SetPropResult("预设", "", True, True, "无需修改")]
        except (ValueError, AdbError) as exc:
            return [SetPropResult("预设", "", False, False, str(exc))]

    def get_preset_profiles(self):
        """返回预设档位列表。"""
        return get_presets()

    # ------------------------------------------------------------------ 外部修改检测

    def detect_external_changes(self, last_known: Dict[str, str]) -> List[str]:
        """对比上次已知值与当前值，检测是否被外部工具（OTT/SideQuest 等）修改。

        返回发生变化的属性键列表。
        """
        current = self.get_current_values()
        changed: List[str] = []
        for key, old_val in last_known.items():
            new_val = current.get(key, "")
            if old_val and new_val and old_val != new_val:
                changed.append(key)
        return changed

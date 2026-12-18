"""Quest 系统属性定义表。

集中管理通过 setprop 修改的 Quest 3 系统属性：
- 属性键名（debug.oculus.* 系列为 Quest 特有的调试属性）
- 可选取值（枚举或数值范围）
- 校验规则（防止写入非法值导致黑屏/启动循环）
- 风险说明与持久性提示（文档强调的"参数写入持久性"坑）

参考来源：Quest 社区（QuestAppSwitcher / OTT / SideQuest 等工具）公开的
属性清单。部分属性在不同系统版本下行为有差异，写入前应校验当前版本支持性。

【持久性说明】通过 `setprop` 设置的 debug 属性在头显重启或断开连接后会
恢复默认值。面板需提示用户：应用后仅当前会话生效，重连后需重新应用；
这也是"安全模式一键回退"存在的意义——出问题可一键恢复默认。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Union


@dataclass
class QuestProperty:
    """一个可调的 Quest 系统属性定义。"""

    key: str                        # setprop 的键名
    label: str                      # 面板显示名称（中文）
    category: str                   # 所属分类（display / performance / encoding）
    description: str                # 作用与风险说明
    options: List[str] = field(default_factory=list)   # 枚举取值（优先）
    min_value: Optional[float] = None                   # 数值下限
    max_value: Optional[float] = None                   # 数值上限
    step: Optional[float] = None                        # 数值步进
    default_value: str = ""         # 默认值（用于回退）
    persist: bool = False           # 是否持久（重启后仍生效；绝大多数为 False）
    risk: str = "low"               # low / medium / high —— 决定 UI 警告级别
    unit: str = ""                  # 单位显示（Hz / MBps / % 等）
    validator: Optional[Callable[[str], bool]] = None  # 自定义校验器

    # ------------------------------------------------------------------ 校验

    def validate(self, value: str) -> Tuple[bool, str]:
        """校验写入值是否合法。返回 (是否合法, 错误信息)。"""
        # 自定义校验器优先
        if self.validator is not None:
            ok = self.validator(value)
            return (ok, "" if ok else f"非法取值: {value}")

        # 枚举校验
        if self.options:
            if value in self.options:
                return (True, "")
            return (False, f"取值必须是以下之一: {', '.join(self.options)}")

        # 数值校验
        if self.min_value is not None or self.max_value is not None:
            try:
                num = float(value)
            except (TypeError, ValueError):
                return (False, f"必须是一个数值，收到: {value!r}")
            if self.min_value is not None and num < self.min_value:
                return (False, f"不能小于 {self.min_value}")
            if self.max_value is not None and num > self.max_value:
                return (False, f"不能大于 {self.max_value}")
            return (True, "")

        # 无约束的自由文本
        return (True, "")


# --------------------------------------------------------------------------
# 属性定义表（Quest 3 / eureka）
# --------------------------------------------------------------------------

def _validator_refresh_rate(value: str) -> bool:
    """刷新率必须是受支持的值。Quest 3 支持 60/72/80/90/120（部分实验性）。"""
    return value in {"60", "72", "80", "90", "120", "120.0", "90.0"}


def _validator_int(value: str) -> bool:
    """必须是非负整数。"""
    return value.isdigit()


def _validator_float(value: str) -> bool:
    """必须是正浮点数（避免 0 或负数导致渲染异常）。"""
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


QUEST_PROPERTIES: List[QuestProperty] = [
    # ---------------------------------------------------------- 显示基础
    QuestProperty(
        key="debug.oculus.refreshRate",
        label="刷新率",
        category="display",
        description="头显画面刷新率。越高越流畅但 GPU 负载越大；若帧时间超预算"
                    "会导致掉帧或启用 ASW。Quest 3 原生支持 72/90/120Hz。",
        options=["72", "80", "90", "120"],
        default_value="90",
        persist=False,
        risk="medium",
        unit="Hz",
        validator=_validator_refresh_rate,
    ),
    QuestProperty(
        key="debug.oculus.textureSize",
        label="渲染分辨率（纹理尺寸）",
        category="display",
        description="渲染纹理的尺寸（如 2048/2688/3072）。数值越高画面越清晰但"
                    "GPU 压力越大。过高可能导致帧时间超标或过载黑屏。",
        options=["1024", "1536", "2048", "2688", "3072", "4096"],
        default_value="2048",
        persist=False,
        risk="high",
        unit="px",
        validator=_validator_int,
    ),
    QuestProperty(
        key="debug.oculus.pixelPerDisplayOverrides",
        label="像素密度覆盖 (PPD Override)",
        category="display",
        description="覆盖每度像素数（像素密度）。数值越大越清晰、负载越高。"
                    "这是实验性参数，过大的值可能引发渲染异常。",
        options=["0", "1.0", "1.2", "1.5", "2.0"],
        default_value="0",
        persist=False,
        risk="high",
        validator=_validator_float,
    ),
    QuestProperty(
        key="debug.oculus.fov_tangent_multiplier",
        label="FOV 切线乘数",
        category="display",
        description="视野切线乘数，调整渲染视野范围。小于 1 缩小 FOV（省性能），"
                    "大于 1 扩大 FOV（更沉浸但负载高）。极端值会引发畸变或追踪异常。",
        options=["0.75", "0.9", "1.0", "1.1", "1.25"],
        default_value="1.0",
        persist=False,
        risk="high",
        validator=_validator_float,
    ),
    # ---------------------------------------------------------- ASW
    QuestProperty(
        key="debug.oculus.asw_mode",
        label="ASW 异步空间扭曲模式",
        category="performance",
        description="ASW 在帧时间不足时生成中间帧。自动=按需启用，锁定=固定"
                    "帧生成，关闭=禁用（关闭后掉帧更明显但延迟更低）。",
        options=["auto", "off", "on", "lock45"],
        default_value="auto",
        persist=False,
        risk="low",
    ),
    # ---------------------------------------------------------- 编码（串流）
    QuestProperty(
        key="debug.oculus.bitrate",
        label="编码比特率 (Link/Air Link)",
        category="encoding",
        description="串流编码比特率（Mbps）。越高画面越清晰但延迟增加、"
                    "网络带宽需求大。过低会出现压缩马赛克。",
        min_value=1.0,
        max_value=500.0,
        step=5,
        default_value="150",
        persist=False,
        risk="low",
        unit="Mbps",
        validator=_validator_float,
    ),
    QuestProperty(
        key="debug.oculus.maxBitrate",
        label="最大编码比特率",
        category="encoding",
        description="串流允许的最大比特率上限。一般与 bitrate 配合，"
                    "限制高动态场景的带宽峰值。",
        min_value=1.0,
        max_value=960.0,
        step=10,
        default_value="200",
        persist=False,
        risk="low",
        unit="Mbps",
        validator=_validator_float,
    ),
]


# 属性索引（按 key）
PROPERTY_BY_KEY: Dict[str, QuestProperty] = {p.key: p for p in QUEST_PROPERTIES}


# 预设档位定义（对应文档"安全模式/稳定/性能/画质"）
PRESET_PROFILES: List["PresetProfile"] = [
    # 使用延迟导入避免循环依赖
]


def get_presets():
    """获取预设档位列表（延迟导入避免与 device_models 循环引用）。"""
    from .device_models import PresetProfile
    return [
        PresetProfile(
            name="稳定模式",
            description="保守参数，优先保证不掉帧、不黑屏，适合一般使用。",
            refresh_rate=90,
            texture_size="2048",
            ppd_override="0",
            fov_tangent="1.0",
            asw_mode="auto",
        ),
        PresetProfile(
            name="性能模式",
            description="降低负载换取稳定高帧率，适合高帧率需求或发热场景。",
            refresh_rate=72,
            texture_size="1536",
            ppd_override="0",
            fov_tangent="0.9",
            asw_mode="auto",
        ),
        PresetProfile(
            name="画质模式",
            description="拉满画质，适合静态观看或强 GPU 场景，负载与发热更高。",
            refresh_rate=90,
            texture_size="3072",
            ppd_override="1.2",
            fov_tangent="1.0",
            asw_mode="off",
        ),
    ]

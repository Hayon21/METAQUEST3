"""应用用途描述字典 —— 把包名翻译成用户能看懂的中文用途。

Quest 应用列表里只有包名（如 com.pipi.pipi520x、tv.danmaku.bilibilihd），
用户无法判断"这是干什么的"。本模块维护一个开放可扩展的中文用途字典，
未命中的按包名前缀自动归类（Meta 系统组件 / Android 系统组件 / 第三方应用）。

用法：
    from services.app_descriptions import describe_app
    desc = describe_app("com.pipi.pipi520x")  # → 虚拟阁（第三方 VR 影音…）
"""

from __future__ import annotations

from typing import Dict, List, Tuple

# 已见过的第三方/官方应用：包名 → 中文用途
APP_DESCRIPTIONS: Dict[str, str] = {
    # ---- 排障时见过的问题应用 ----
    "com.pipi.pipi520x": "虚拟阁（第三方 VR 影音/虚拟空间，曾抢占前台导致退不出）",
    # ---- 影音 / 播放器 ----
    "tv.danmaku.bilibilihd": "哔哩哔哩 HD（B 站视频/番剧/直播）",
    "tv.danmaku.bili": "哔哩哔哩（B 站视频客户端）",
    "com.heresphere.vrvideoplayer": "HereSphere（VR 视频播放器，支持自定义/挂载字幕）",
    "com.StashXR.StashXR": "StashXR（VR 本地视频播放器）",
    "com.facebook.arvr.quillplayer": "Quill（VR 动画/逐帧绘画播放器）",
    # ---- 社交 / 通讯 ----
    "com.whatsapp": "WhatsApp（即时通讯）",
    "com.vrchat.oculus.quest": "VRChat（VR 社交/虚拟形象互动）",
    "com.oculus.facebook": "Facebook（Meta 社交）",
    # ---- 串流 / 游戏 ----
    "com.valvesoftware.steamlinkvr": "Steam Link（串流 PC 游戏到头显）",
    # ---- Meta 官方小工具 ----
    "com.meta.curio.toybox": "Meta Toybox（手势交互/物体操纵演示）",
    "com.meta.curio.ruler": "Meta 测距工具（空间尺子）",
    "com.meta.handseducationmodule": "Meta 手部追踪教学模块",
    "com.meta.shell.env.vista.calming": "Meta 环境（Vista 舒缓场景）",
    "com.meta.environment.prod.theaterhome": "Meta 环境（影院式 Home 场景）",
    "com.meta.shell.env.footprint.haven2025": "Meta 环境（Haven 2025 场景）",
    "com.oculus.vrprivacycheckup": "Meta 隐私检查（引导确认隐私设置）",
    "com.oculus.accountscenter": "Meta 账号中心",
    "com.oculus.helpcenter": "Meta 帮助中心",
    "com.oculus.igvr": "Meta 安装向导/新手引导",
    # ---- Quest 核心面板 ----
    "com.oculus.panelapp.library": "Meta 应用库（已安装应用入口）",
    "com.oculus.store": "Meta Store（应用商店）",
    "com.oculus.vrshell": "VR Shell（Quest 主系统界面/Home 壳）",
    "com.oculus.systemux": "Quest 系统 UI（通用界面层）",
    "com.oculus.android_panel_app.AndroidPanelLayer": "Quest 系统面板层",
}

# 包名前缀 → 分类标签（未命中字典时按此归类）
PREFIX_RULES: List[Tuple[str, str]] = [
    ("com.oculus", "Meta 系统/官方组件"),
    ("com.meta", "Meta 系统/官方组件"),
    ("com.android", "Android 系统组件"),
    ("android", "Android 系统组件"),
    ("com.qualcomm", "高通底层组件"),
    ("com.google", "Google 组件"),
]


def describe_app(package: str) -> str:
    """根据包名返回中文用途描述。

    命中字典返回具体用途；否则按前缀归类；再否则标为未收录的第三方应用。
    """
    pkg = (package or "").strip()
    if not pkg:
        return "（未知应用）"
    # 1. 字典精确命中
    if pkg in APP_DESCRIPTIONS:
        return APP_DESCRIPTIONS[pkg]
    # 2. 前缀归类
    for prefix, category in PREFIX_RULES:
        if pkg.startswith(prefix):
            return f"{category}（未识别具体用途）"
    # 3. 兜底
    return "第三方应用（用途未收录）"

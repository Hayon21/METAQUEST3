"""QuestPanel 启动辅助：检测 Meta Quest 3 连接状态。

供「启动QuestPanel.bat」调用，输出设备状态供用户确认。
不依赖任何第三方库，仅用 core.adb_service 的基础探测。
"""

import sys


def main() -> int:
    """检测设备并打印状态，返回 0=有在线设备，1=无。"""
    # 手动加入项目路径（脚本位于 questpanel/ 下，往上一级是项目根）
    project_root = __import__("os").path.dirname(
        __import__("os").path.dirname(__file__))
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    try:
        from core.adb_service import AdbService
    except Exception as exc:  # 依赖异常不阻断启动
        print(f"[提示] 无法加载 ADB 检测模块（{exc}），跳过设备检测")
        return 1

    try:
        on = [d.serial for d in AdbService().list_devices()
              if d.state == "device"]
    except Exception:
        on = []
    if on:
        print(f"[状态] 已连接设备: {', '.join(on)}")
        return 0
    print("[提示] 未检测到在线 Quest 3。请确认 USB 已连接、头显已开启开发者模式，"
          "并在头显上允许 USB 调试；应用内仍可手动刷新重试。")
    return 1


if __name__ == "__main__":
    sys.exit(main())

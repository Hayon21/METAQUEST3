"""应用与文件管理服务层。

封装 Quest 应用管理（列表/启动/停止/卸载）与文件操作（推/拉/截图）。
对应设计文档模块 4 —— 提供轻量级设备管理能力。

adb 常用命令：
- pm list packages    列出应用
- am start           启动应用
- am force-stop      停止应用
- pm uninstall       卸载应用
- adb push / pull    文件传输
- screencap          截图
"""

from __future__ import annotations

import csv
import glob
import io
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from services.package_bundle import prepare_bundle, check_cancel, validate_package
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from core.adb_service import AdbError, AdbService
from services.app_descriptions import describe_app


@dataclass
class AppInfo:
    """一个已安装应用的信息。"""

    package: str
    label: str = ""          # 应用名（解析自 package 相关文件，可能为空）
    version: str = ""        # 版本号
    is_system: bool = False  # 是否系统应用
    is_running: bool = False
    description: str = ""    # 中文用途描述（来自内置字典）

    @property
    def display_name(self) -> str:
        return self.label or self.package


class AppService:
    """应用管理服务。"""

    def __init__(self, adb: AdbService):
        self.adb = adb

    @staticmethod
    def apps_csv(apps: List[AppInfo]) -> bytes:
        """按界面的实际显示顺序导出，带 BOM 便于 Windows Excel 识别中文。"""
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(("包名", "显示名称", "类型", "用途"))
        for app in apps:
            # 来自设备的文本按纯文本导出，防止表格软件误作公式。
            row = (app.package, app.display_name, "系统" if app.is_system else "第三方",
                   app.description)
            writer.writerow("'" + s if s.lstrip().startswith(("=", "+", "-", "@"))
                            else s for s in row)
        return stream.getvalue().encode("utf-8-sig")

    # ------------------------------------------------------------------ 应用列表

    def list_apps(self, include_system: bool = True) -> List[AppInfo]:
        """列出已安装应用。system=true 时包含系统应用。"""
        cmd = "pm list packages --show-versioncode"
        if not include_system:
            cmd += " -3"  # 仅第三方
        try:
            out = self.adb.shell(cmd, timeout=20)
            system = set(self.adb.shell("pm list packages -s", timeout=20).splitlines()) if include_system else set()
        except AdbError:
            try:
                out = self.adb.shell("pm list packages" + ("" if include_system else " -3"))
                system = set()
            except AdbError:
                return []
        apps: List[AppInfo] = []
        for line in out.splitlines():
            line = line.strip()
            # pm list packages 输出格式: package:<包名>
            m = re.match(r"package:(\S+)", line)
            if not m:
                continue
            pkg = m.group(1)
            # 系统应用判断：常见系统前缀
            is_sys = pkg.startswith("com.oculus") or pkg.startswith("com.android") \
                     or pkg.startswith("android") or pkg.startswith("com.system")
            # 填充中文用途描述（内置字典，未命中按前缀归类）
            desc = describe_app(pkg)
            code = re.search(r"versionCode:(\d+)", line)
            apps.append(AppInfo(package=pkg, is_system=("package:" + pkg in system) if system else is_sys,
                                description=desc, version=code.group(1) if code else ""))
        apps.sort(key=lambda a: a.package)
        return apps

    def apk_paths(self, package):
        """获取 base 和所有 split 路径。"""
        out = self.adb.shell(f"pm path {validate_package(package)}")
        paths = [s[8:] for s in out.splitlines() if s.startswith("package:/") and s.endswith(".apk")]
        if not paths:
            raise ValueError("无法获取安装包路径")
        return paths

    def package_detail(self, package):
        """按需查询选中包的版本和 APK 占用，私有数据不计入。"""
        paths = self.apk_paths(package)
        sizes = self.adb.shell("stat -c %s " + " ".join(self.adb._quote_shell(p) for p in paths))
        total = sum(int(s) for s in sizes.splitlines())
        return f"{package}  ·  版本 {self.get_app_version(package) or '未知'}  ·  APK {total / 2**20:.1f} MiB"

    def backup_apks(self, package, folder, cancelled, include_files=False):
        """完整拉取 base 和 split 后再提交新目录，不覆盖旧备份。"""
        paths = self.apk_paths(package)
        target = Path(folder) / f"{package}-{uuid4().hex[:8]}"
        with TemporaryDirectory(dir=folder) as tmp:
            stage = Path(tmp) / "apks"
            stage.mkdir()
            for index, remote in enumerate(paths):
                check_cancel(cancelled)
                local = stage / ("base.apk" if not index else f"split-{index}.apk")
                if not self.adb.run(["pull", remote, str(local)], timeout=3600).ok or not local.is_file():
                    raise ValueError("备份失败，请检查空间和设备权限")
            # 用户明确要求时只复制该应用的共享目录，不访问系统私有数据。
            if include_files:
                for kind in ("obb", "data"):
                    check_cancel(cancelled)
                    source = f"/sdcard/Android/{kind}/{package}"
                    status = self.adb.shell(f"if [ -d {source} ]; then echo found; fi").strip()
                    if status != "found":
                        continue
                    directory = stage / "Android" / kind
                    directory.mkdir(parents=True, exist_ok=True)
                    if not self.adb.run(["pull", source, str(directory)], timeout=3600).ok:
                        raise ValueError(f"无法完整读取 {kind}，请检查权限，或仅备份 APK")
            check_cancel(cancelled)
            stage.rename(target)
        return str(target)

    def install_bundle(self, source, confirm, cancelled):
        """核对冲突，OBB 先写临时文件再改名。"""
        with prepare_bundle(source, cancelled) as (package, apk, obbs):
            directory = f"/sdcard/Android/obb/{package}"
            installed = "package:" + package in self.adb.shell(f"pm list packages {package}").splitlines()
            conflict = [package] if installed else []
            for obb in obbs:
                if self.adb.shell(f"if [ -e {directory}/{obb.name} ]; then echo yes; fi").strip():
                    conflict.append(obb.name)
            if conflict and not confirm("\n".join(conflict)):
                raise ValueError("已跳过，未确认覆盖")
            check_cancel(cancelled)
            result = self.adb.run(["install"] + (["-r"] if installed else []) + [str(apk)], timeout=600)
            if not result.ok or "Success" not in result.stdout.splitlines():
                raise ValueError((result.stderr or result.stdout or "安装失败")[-300:])
            for obb in obbs:
                check_cancel(cancelled)
                temp = f"{directory}/.quest-{uuid4().hex}.tmp"
                dest = f"{directory}/{obb.name}"
                self.adb.shell(f"mkdir -p {directory} && [ ! -L {directory} ]")
                if not self.adb.run(["push", str(obb), temp], timeout=3600).ok:
                    raise ValueError(f"APK 已安装，OBB 传输中断，临时文件 {temp}")
                flag = "-f" if obb.name in conflict else "-n"
                self.adb.shell(f"[ ! -d {dest} ] && mv {flag} {temp} {dest} && [ ! -e {temp} ]")
            return package

    def get_app_version(self, package: str) -> str:
        """查询应用版本号。"""
        try:
            out = self.adb.shell(f"dumpsys package {package}", timeout=15)
        except AdbError:
            return ""
        m = re.search(r"versionName=([\d.]+)", out)
        return m.group(1) if m else ""

    def enrich_apps(self, apps: List[AppInfo]) -> List[AppInfo]:
        """批量补充版本号信息（逐个查询，可能较慢，用于后台填充）。"""
        for app in apps[:]:
            if app.is_system:
                continue
            app.version = self.get_app_version(app.package)
        return apps

    # ------------------------------------------------------------------ 操作

    def launch_app(self, package: str) -> bool:
        """启动应用。"""
        try:
            out = self.adb.shell(f"am start -n {package}/.MainActivity", timeout=15)
            return "Error" not in out
        except AdbError:
            return False

    def launch_by_monkey(self, package: str) -> bool:
        """用 monkey 启动（更可靠，能启动多种入口）。"""
        try:
            out = self.adb.shell(f"monkey -p {package} -c android.intent.category.LAUNCHER 1", timeout=15)
            return "Error" not in out and "OK" in out or "monkey" in out.lower()
        except AdbError:
            return False

    def stop_app(self, package: str) -> bool:
        """强制停止应用。"""
        try:
            self.adb.shell(f"am force-stop {package}", timeout=15)
            return True
        except AdbError:
            return False

    def uninstall_app(self, package: str) -> bool:
        """卸载应用（含未知来源）。"""
        try:
            out = self.adb.shell(f"pm uninstall {package}", timeout=30)
            return "Success" in out
        except AdbError:
            return False

    def is_app_running(self, package: str) -> bool:
        """判断应用是否在运行。"""
        try:
            out = self.adb.shell(f"pidof {package}", timeout=10)
            return out.strip() != ""
        except AdbError:
            return False

    # ------------------------------------------------------------------ 文件与截图

    def push_file(self, local_path: str, remote_path: str) -> bool:
        """推送文件到头显。"""
        try:
            result = self.adb.run(["push", local_path, remote_path], timeout=60)
            return result.ok
        except AdbError:
            return False

    def pull_file(self, remote_path: str, local_path: str) -> bool:
        """从头显拉取文件。"""
        try:
            result = self.adb.run(["pull", remote_path, local_path], timeout=60)
            return result.ok
        except AdbError:
            return False

    def push_local_path(self, local_path: str, remote_dir: str) -> Tuple[bool, str]:
        """把本地文件或目录推送到头显指定目录。

        目录会整体递归上传到 <remote_dir>/<目录名>/，文件则直接推入 remote_dir。
        返回 (是否成功, 说明文本)。
        """
        local_path = os.path.abspath(local_path)
        if os.path.isdir(local_path):
            # 目录：推送到 remote_dir/<basename>/
            name = os.path.basename(local_path.rstrip("/\\")) or "folder"
            dest = f"{remote_dir.rstrip('/')}/{name}/"
            src = local_path.rstrip("/\\") + "/"  # adb push 目录需尾斜杠
        else:
            dest = remote_dir
            src = local_path
        try:
            result = self.adb.run(["push", src, dest], timeout=180)
            if result.ok:
                return True, f"已推送 {os.path.basename(src.rstrip('/'))} → {dest}"
            return False, f"推送失败: {result.stderr or result.stdout}"
        except AdbError as exc:
            return False, f"推送失败: {exc}"

    def get_device_free_space_bytes(self) -> int:
        """读取 Quest 内部存储剩余字节；读取失败返回 -1。"""
        try:
            out = self.adb.shell("df /storage/emulated", timeout=10)
        except AdbError:
            return -1
        # df 输出: Filesystem 1K-blocks Used Available Use% Mounted on
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 6 and "storage" in parts[-1]:
                try:
                    return int(parts[3]) * 1024  # Available 列 × 1K
                except ValueError:
                    continue
        return -1

    def push_large_file(self, local_path: str, remote_dir: str = "/sdcard/Movies/",
                        on_progress=None, on_start=None) -> Tuple[bool, str]:
        """大文件流式推送：预检空间 → 推送到 remote_dir → 实时回调进度。

        面向 20G 级视频等大文件，超时放宽到 3600s，并解析 adb push 的
        [xx%] 输出回调进度。on_start 在传输真正开始时回调（USB 直连太快，
        无百分比输出，UI 靠 on_start 显示"开始传输"）。返回 (是否成功, 说明文本)。
        """
        local_path = os.path.abspath(local_path)
        if not os.path.isfile(local_path):
            return False, f"文件不存在: {local_path}"
        size = os.path.getsize(local_path)

        # 1. 空间预检：仅在"确定不足"时拦截，读不到(-1)不拦截避免误伤
        free = self.get_device_free_space_bytes()
        if free >= 0 and free < size:
            return False, (f"设备剩余空间不足（剩 {free // 2**30}GB"
                           f" < 需 {size // 2**30}GB）")
        # 2. 组装远端路径并流式推送
        remote = f"{remote_dir.rstrip('/')}/{os.path.basename(local_path)}"
        try:
            result = self.adb.push_with_progress(
                local_path, remote, on_progress=on_progress,
                on_start=on_start, timeout=3600.0)
        except AdbError as exc:
            return False, f"推送失败: {exc}"
        if result.ok:
            # 大文件推送成功后同样刷新文件管理器列表缓存
            self.refresh_file_manager()
            return True, f"已推送 {os.path.basename(local_path)} → {remote}"
        return False, (result.stdout or result.stderr or "推送失败").strip()[-300:]

    def push_any_file(self, local_path: str, remote_dir: str = "/sdcard/Download/",
                      on_progress=None, on_start=None, on_rate=None) -> Tuple[bool, str]:
        """统一推送入口：任意文件/目录 → 头显任意目录，带空间预检与实时进度。

        取代原先"普通推送 + 推大文件"两条路径：无论文件大小统一走流式
        push_with_progress（小文件瞬时完成，大文件实时回进度）。目录则整体
        递归推送到 remote_dir/<目录名>/。
        on_rate(mbps) 传输完成后回调实际速率。
        返回 (是否成功, 说明文本)。
        """
        local_path = os.path.abspath(local_path)
        if not os.path.exists(local_path):
            return False, f"文件不存在: {local_path}"
        remote_dir = self.normalize_remote_path(remote_dir)
        remote_dir = remote_dir if remote_dir != "/" else "/storage/emulated/0"

        # 目录：递归上传到 remote_dir/<目录名>/
        if os.path.isdir(local_path):
            name = os.path.basename(local_path.rstrip("/\\")) or "folder"
            remote = f"{remote_dir.rstrip('/')}/{name}/"
            try:
                result = self.adb.run(["push", local_path.rstrip("/\\") + "/",
                                       remote], timeout=3600.0)
            except AdbError as exc:
                return False, f"推送失败: {exc}"
            if result.ok:
                # 目录推送完成后同样刷新文件管理器列表，让新目录立即可见
                self.refresh_file_manager()
                return True, f"已推送目录 {name} → {remote}"
            return False, (result.stdout or result.stderr or "推送失败").strip()[-300:]

        # 文件：空间预检 + 流式推送（显式远程文件名，规避中文/特殊字符被 adb 截断）
        size = os.path.getsize(local_path)
        free = self.get_device_free_space_bytes()
        if free >= 0 and free < size:
            return False, (f"设备剩余空间不足（剩 {free // 2**30}GB"
                           f" < 需 {size // 2**30}GB）")
        remote = f"{remote_dir.rstrip('/')}/{os.path.basename(local_path)}"
        try:
            result = self.adb.push_with_progress(
                local_path, remote, on_progress=on_progress,
                on_start=on_start, on_rate=on_rate, timeout=3600.0)
        except AdbError as exc:
            return False, f"推送失败: {exc}"
        if result.ok:
            # 媒体文件（视频/图片/音频）推送后触发系统媒体扫描，
            # 让 Quest 的图库/播放器立即能看到（MediaStore 索引）
            ext = os.path.splitext(local_path)[1].lower()
            if ext in (".mp4", ".mkv", ".avi", ".webm", ".mov", ".3gp",
                       ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp",
                       ".mp3", ".wav", ".flac", ".ogg", ".m4a"):
                self.scan_media_file(remote)
            # 推送完成后重启文件管理器，强制刷新目录列表缓存
            # （文件管理器是常驻进程，目录快照不会随 push 自动更新）
            self.refresh_file_manager()
            return True, f"已推送 {os.path.basename(local_path)} → {remote}"
        return False, (result.stdout or result.stderr or "推送失败").strip()[-300:]

    def install_apk(self, local_apk: str) -> Tuple[bool, str]:
        """安装单个 APK（-r 覆盖安装，兼容已装应用）。

        返回 (是否含 Success, 输出摘要)。安装是长操作，timeout 放宽到 180s。
        """
        local_apk = os.path.abspath(local_apk)
        if not os.path.isfile(local_apk):
            return False, f"文件不存在: {local_apk}"
        try:
            result = self.adb.run(["install", "-r", local_apk], timeout=180)
        except AdbError as exc:
            return False, f"安装失败: {exc}"
        out = result.stdout or result.stderr or ""
        # 文件名或错误信息也可能含 Success，只认独立的成功行。
        ok = result.ok and any(line.strip() == "Success" for line in out.splitlines())
        return ok, (out.strip().splitlines()[-1] if out.strip() else "无输出")

    def install_apk_dir(self, local_dir: str) -> List[Tuple[str, bool, str]]:
        """批量安装目录下所有 *.apk。

        返回 [(文件名, 是否成功, 结果摘要)]，供 UI 逐条回显进度。
        """
        local_dir = os.path.abspath(local_dir)
        apks = sorted(glob.glob(os.path.join(local_dir, "*.apk")))
        return self.install_apks(apks)

    def install_apks(self, apks: List[str]) -> List[Tuple[str, bool, str]]:
        """仅安装用户已确认的清单，避免再次扫描时混入新文件。"""
        results: List[Tuple[str, bool, str]] = []
        for apk in apks:
            ok, msg = self.install_apk(apk)
            results.append((os.path.basename(apk), ok, msg))
        return results

    def list_remote_dir(self, remote_path: str) -> List[str]:
        """列出头显目录内容（保留旧接口）。"""
        try:
            out = self.adb.shell(f"ls {remote_path}", timeout=10)
            return [ln for ln in out.splitlines() if ln.strip()]
        except AdbError:
            return []

    def list_remote_dir_parsed(self, remote_path: str) -> List[dict]:
        """解析设备目录列表，区分目录与文件，供设备目录浏览器使用。

        ls -p 输出：目录以 `/` 结尾，文件不带。返回列表，每项 dict：
        {
            "name": 名称,
            "is_dir": 是否目录,
            "is_parent": 是否"返回上级"占位项,
        }
        /sdcard 是符号链接，统一归一化到真实路径 /storage/emulated/0，
        避免浏览器里出现不可点击的链接项。
        """
        path = self.normalize_remote_path(remote_path)
        try:
            # 目录名可能带空格或单引号，沿用设备端统一转义。
            out = self.adb.shell(f"ls -p {self.adb._quote_shell(path)}", timeout=10)
        except AdbError:
            return []
        entries: List[dict] = []
        for line in out.splitlines():
            line = line.strip()
            if not line or line.startswith("total "):
                continue
            is_dir = line.endswith("/")
            name = line.rstrip("/")
            entries.append({"name": name, "is_dir": is_dir, "is_parent": False})
        # 目录优先、文件在后，目录内再按名称排序
        entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
        return entries

    def normalize_remote_path(self, remote_path: str) -> str:
        """把用户可见的路径归一化为可 ls 的真实路径。

        /sdcard 及子路径是符号链接，toybox ls 只显示链接本身而不展开内容，
        统一映射到 /storage/emulated/0。
        """
        p = remote_path.strip()
        if p == "/sdcard" or p.startswith("/sdcard/"):
            p = p.replace("/sdcard", "/storage/emulated/0", 1)
        # 去掉尾部斜杠（根路径除外）
        if p != "/" and p.endswith("/"):
            p = p.rstrip("/")
        return p

    def delete_remote(self, remote_path: str) -> Tuple[bool, str]:
        """删除设备端文件或目录（目录递归）。

        adb shell rm 需处理路径中的特殊字符（空格/括号/中文），用单引号包裹。
        返回 (是否成功, 说明文本)。
        """
        path = self.normalize_remote_path(remote_path)
        quoted = self.adb._quote_shell(path)
        try:
            self.adb.shell(f"rm -rf {quoted}", timeout=15)
            return True, f"已删除 {self._display_path(path)}"
        except AdbError as exc:
            return False, f"删除失败: {exc}"

    def copy_remote(self, src_path: str, dst_path: str) -> Tuple[bool, str]:
        """复制设备端文件/目录到目标路径。

        adb shell cp 的目标若是已存在目录，会把源复制到该目录下并保留原名；
        否则作为完整新路径。返回 (是否成功, 说明文本)。
        """
        src = self.normalize_remote_path(src_path)
        dst = self.normalize_remote_path(dst_path)
        q_src = self.adb._quote_shell(src)
        q_dst = self.adb._quote_shell(dst)
        try:
            self.adb.shell(f"cp -r {q_src} {q_dst}", timeout=15)
            return True, f"已复制 → {self._display_path(dst)}"
        except AdbError as exc:
            return False, f"复制失败: {exc}"

    def move_remote(self, src_path: str, dst_path: str) -> Tuple[bool, str]:
        """移动设备端文件/目录到目标路径。

        adb shell mv，源与目标在文件系统内移动（不走网络）。返回 (是否成功, 说明文本)。
        """
        src = self.normalize_remote_path(src_path)
        dst = self.normalize_remote_path(dst_path)
        q_src = self.adb._quote_shell(src)
        q_dst = self.adb._quote_shell(dst)
        try:
            self.adb.shell(f"mv {q_src} {q_dst}", timeout=15)
            return True, f"已移动到 {self._display_path(dst)}"
        except AdbError as exc:
            return False, f"移动失败: {exc}"

    def rename_remote(self, remote_path: str, new_name: str) -> Tuple[bool, str]:
        """重命名设备端文件/目录（在原目录内改名为 new_name）。

        用 adb shell mv 实现，目标 = 源目录 + 新名字。new_name 可为中文/
        特殊字符，经引号转义后安全。返回 (是否成功, 说明文本)。
        """
        src = self.normalize_remote_path(remote_path)
        # 目标 = 源所在目录 + 新名字
        parent = src.rstrip("/").rsplit("/", 1)[0] or "/"
        new_name = new_name.strip()
        if new_name in ("", ".", "..") or "/" in new_name or "\x00" in new_name:
            return False, "新名称不能为空、不能含斜杠或非法字符"
        dst = f"{parent}/{new_name}"
        q_src = self.adb._quote_shell(src)
        q_dst = self.adb._quote_shell(dst)
        try:
            # 同名目录会令 mv 改为移入目录。先拒绝冲突，再用 -n 防止
            # 检查之后出现的同名文件被覆盖。部分实现跳过时仍返回 0，
            # 因此还要核对源已消失且目标存在，包括悬空符号链接。
            exists = f"[ -e {q_dst} ] || [ -L {q_dst} ]"
            status = self.adb.shell(
                f"if {exists}; then echo conflict; "
                f"elif mv -n {q_src} {q_dst} && "
                f"[ ! -e {q_src} ] && [ ! -L {q_src} ] && ( {exists} ); "
                "then echo renamed; else exit 1; fi", timeout=15)
            if status.strip() == "conflict":
                return False, f"目标已存在，未覆盖：{new_name}"
            if status.strip() != "renamed":
                return False, "无法确认重命名结果，请刷新目录"
            return True, f"已重命名为 {new_name}"
        except AdbError as exc:
            return False, f"重命名失败: {exc}"

    def scan_media_file(self, remote_path: str) -> bool:
        """触发系统媒体扫描，让新推送的文件立即出现在 Quest 文件管理器/播放器。

        Quest 的图库/播放器读取的是 Android MediaStore 数据库，新文件不会
        自动入索引，必须发送 MEDIA_SCANNER_SCAN_FILE 广播通知系统扫描。
        路径用 file:// 形式（URL 编码中文，避免广播解析失败）。
        返回是否成功。
        """
        path = self.normalize_remote_path(remote_path)
        from urllib.parse import quote
        file_uri = "file://" + quote(path)
        try:
            self.adb.shell(
                f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE "
                f"-d {file_uri}", timeout=15)
            return True
        except AdbError:
            return False

    def refresh_file_manager(self) -> bool:
        """刷新 Quest 官方文件管理器列表缓存，让新推送的文件立即可见。

        Quest 的官方文件管理器是 com.oculus.systemutilities 的
        FileManagerActivity（进程 :file_manager）。它打开目录时对列表做
        快照，新 push 进来的文件不会自动出现在已打开的列表里（MediaStore
        扫描广播只对图库/播放器生效，对文件管理器目录快照无效）。
        该进程非 persistent，force-stop 后用户下次打开会重新枚举目录并看到
        新文件。注意不要 force-stop com.android.documentsui —— 那是另一套
        隐藏的 Android 原生文件界面，和官方文件管理器同名但 UI 不同，
        停它会干扰用户正在查看的窗口。返回是否成功。
        """
        try:
            self.adb.shell("am force-stop com.oculus.systemutilities", timeout=10)
            return True
        except AdbError:
            return False

    @staticmethod
    def _display_path(remote_path: str) -> str:
        """把真实设备路径显示为 /sdcard 形式。"""
        return remote_path.replace("/storage/emulated/0", "/sdcard", 1)

    def capture_screenshot(self, remote_path: str = "/sdcard/Pictures/questpanel_shot.png") -> str:
        """截取头显画面并保存到指定路径，返回该路径。"""
        try:
            self.adb.shell(f"screencap -p {remote_path}", timeout=30)
            return remote_path
        except AdbError:
            return ""

    def screenrecord(self, duration_s: int = 15,
                     remote_path: str = "/sdcard/Movies/questpanel_record.mp4") -> str:
        """录制头显画面（后台进行，最长 duration_s 秒），返回路径。"""
        try:
            self.adb.shell(f"screenrecord --time-limit {duration_s} {remote_path}", timeout=duration_s + 30)
            return remote_path
        except AdbError:
            return ""

"""APK 与 OBB 归档校验。始终流式解压到私有临时目录，禁止使用归档路径落盘。"""

from __future__ import annotations

import os
import re
import shutil
import stat
import struct
import zipfile
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


def apk_package(path: Path) -> str:
    """仅读 Android 二进制 XML 的 manifest.package，不执行包内任何代码。"""
    with zipfile.ZipFile(path) as apk:
        info = apk.getinfo("AndroidManifest.xml")
        if info.file_size > 16 * 1024**2:
            raise ValueError("APK 清单过大")
        data = apk.read(info)
    if data[:4] != b"\x03\x00\x08\x00":
        raise ValueError("无效的 Android 二进制清单")
    offset = 8
    pool = None
    while offset + 8 <= len(data):
        kind, header, size = struct.unpack_from("<HHI", data, offset)
        if not 8 <= header <= size <= len(data) - offset:
            raise ValueError("清单分块越界")
        if kind == 1:
            # 字符串池的字符串偏移是相对于字符串数据区起点的字节数。
            count, _, flags, start = struct.unpack_from("<IIII", data, offset + 8)
            pool = (offset, header, count, flags, start)
        elif kind == 0x102 and pool:
            def read_string(index):
                base, hdr, n, encoding, table = pool
                if index >= n:
                    raise ValueError("无效的字符串索引")
                pos = base + table + struct.unpack_from("<I", data, base + hdr + index * 4)[0]
                if encoding & 0x100:
                    # UTF-8 模式先给字符数，再给字节数，两者均为变长编码。
                    pos += 2 if data[pos] & 128 else 1
                    pos += 2 if data[pos] & 128 else 1
                    return data[pos:data.index(b"\0", pos)].decode("utf-8")
                length = struct.unpack_from("<H", data, pos)[0]
                if length > 1024:
                    raise ValueError("清单关键字段过长")
                return data[pos + 2:pos + 2 + length * 2].decode("utf-16-le")

            ext = offset + header
            _, tag, first, stride, total = struct.unpack_from("<IIHHH", data, ext)
            if read_string(tag) != "manifest" or stride < 20 or ext + first + stride * total > offset + size:
                raise ValueError("无效的 manifest 节点")
            for i in range(total):
                ns, key, _, _, _, typ, val = struct.unpack_from("<IIIHBBI", data, ext + first + i * stride)
                if ns == 0xffffffff and read_string(key) == "package" and typ == 3:
                    return validate_package(read_string(val))
            break
        offset += size
    raise ValueError("无法确认 APK 包名")


def validate_package(package: str) -> str:
    """包名将用于构造目标目录，拒绝路径和 shell 特殊字符。"""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+", package):
        raise ValueError("无效的应用包名")
    return package


def check_cancel(cancelled):
    """在复制块或设备命令之间响应取消。"""
    if cancelled():
        raise InterruptedError("已取消，已完成的设备操作不会自动撤销")


@contextmanager
def prepare_bundle(source, cancelled=lambda: False):
    """接受单 APK 或一份 APK 加标准 main/patch OBB，拒绝路径穿越、链接及过量解压。"""
    source = Path(source)
    check_cancel(cancelled)
    if source.suffix.lower() == ".apk":
        yield apk_package(source), source, []
        return
    if source.suffix.lower() != ".zip":
        raise ValueError("仅支持 APK 或 ZIP")
    with TemporaryDirectory(prefix="quest-install-") as tmp, zipfile.ZipFile(source) as archive:
        entries = archive.infolist()
        if len(entries) > 256 or sum(e.file_size for e in entries) > min(
                64 * 1024**3, shutil.disk_usage(tmp).free - 128 * 1024**2):
            raise ValueError("归档过大或本地临时目录空间不足")
        apk, obbs, names = None, [], set()
        for entry in entries:
            name = entry.filename
            mode = stat.S_IFMT(entry.external_attr >> 16)
            if (entry.flag_bits & 1 or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                    or ":" in name or "\\" in name or entry.orig_filename != name
                    or any(part in ("", ".", "..") for part in name.rstrip("/").split("/"))):
                raise ValueError("归档含不安全路径、链接或加密条目")
            if entry.is_dir():
                continue
            leaf = name.split("/")[-1]
            if leaf.lower() in names:
                raise ValueError("压缩包存在重名文件")
            names.add(leaf.lower())
            if leaf.lower().endswith(".apk") and apk is None:
                target = apk = Path(tmp) / "package.apk"
            elif re.fullmatch(r"(main|patch)\.[0-9]+\.[a-zA-Z0-9_.]+\.obb", leaf):
                target = Path(tmp) / leaf
                obbs.append(target)
            else:
                raise ValueError("ZIP 仅支持一个 APK 及标准 main/patch OBB 文件")
            # 只使用经过白名单验证的文件名，绝不调用 extractall。
            with archive.open(entry) as src, target.open("xb") as dst:
                while True:
                    check_cancel(cancelled)
                    block = src.read(1024**2)
                    if not block:
                        break
                    dst.write(block)
        if not apk:
            raise ValueError("归档缺少 APK")
        package = apk_package(apk)
        if any(p.name.split(".", 2)[2] != package + ".obb" for p in obbs):
            raise ValueError("OBB 文件与 APK 包名不一致")
        yield package, apk, obbs

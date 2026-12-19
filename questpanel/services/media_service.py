"""仅分享选中文件，按字节区间播放，并支持头显端断点续传。"""

import hashlib
import html
import mimetypes
import re
import secrets
import shlex
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit


def local_addresses():
    """只列出本机局域网 IPv4 接口，避免监听所有网卡。"""
    from ipaddress import ip_address
    try:
        addresses = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        # 离线时仍可使用本地影音库。
        return []
    return sorted({ip for ip in addresses if ip_address(ip).is_private
                   and not ip_address(ip).is_loopback and not ip_address(ip).is_unspecified})


class MediaShare:
    """每次启动生成新地址，只读访问固定文件白名单。"""

    def __init__(self, files, address):
        token = "/" + secrets.token_urlsafe(24) + "/"
        entries = {token + str(i) + "/" + quote(p.name): p for i, p in enumerate(files)}
        links = "".join(f'<li><a href="{key}">{html.escape(p.name)}</a></li>'
                        for key, p in entries.items())
        page = ('<!doctype html><meta charset="utf-8"><title>QuestPanel</title>'
                '<style>body{background:#121c30;color:white;font:24px sans-serif;'
                'margin:6%}li{margin:20px}a{color:#84dcff}</style>'
                '<h1>QuestPanel · 影音库</h1><ul>' + links + '</ul>').encode()

        class Handler(BaseHTTPRequestHandler):
            """支持播放器发出的 HEAD 及单区间 Range 请求。"""

            def log_message(self, *args):
                # 不在终端输出含随机口令的地址。
                pass

            def do_HEAD(self):
                self.do_GET()

            def do_GET(self):
                self.connection.settimeout(20)
                if stopped.is_set():
                    self.send_error(410)
                    return
                key = urlsplit(self.path).path
                if key == token:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(page)))
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    if self.command == "GET":
                        self.wfile.write(page)
                    return
                path = entries.get(key)
                if not path or not path.is_file():
                    self.send_error(404)
                    return
                with path.open("rb") as src:
                    size = src.seek(0, 2)
                    start, end = 0, size - 1
                    requested = self.headers.get("Range")
                    if requested:
                        m = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", requested)
                        if m and any(m.groups()):
                            first, last = m.groups()
                            start = int(first) if first else max(0, size - int(last))
                            if first and last:
                                end = min(end, int(last))
                        else:
                            start = size
                        if start > end:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.end_headers()
                            return
                    self.send_response(206 if requested else 200)
                    if requested:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.send_header("Content-Length", str(end - start + 1))
                    self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    src.seek(start)
                    remaining = end - start + 1
                    while self.command == "GET" and remaining and not stopped.is_set():
                        data = src.read(min(262144, remaining))
                        if not data:
                            break
                        self.wfile.write(data)
                        remaining -= len(data)

        stopped = self.stopped = threading.Event()
        self.server = ThreadingHTTPServer((address, 0), Handler)
        self.url = f"http://{address}:{self.server.server_port}{token}"
        threading.Thread(target=self.server.serve_forever, args=(0.1,), daemon=True).start()

    def close(self):
        """停止接收新连接及已有请求的数据发送。"""
        self.stopped.set()
        self.server.shutdown()
        self.server.server_close()


def upload(adb, path, checkpoint, progress):
    """先按源文件摘要定位临时文件，完成后校验整文件，拒绝覆盖成品。"""
    total = path.stat().st_size
    if total <= 0:
        raise ValueError("无法传输空文件")
    digest = hashlib.sha256()
    with path.open("rb") as src:
        while True:
            checkpoint()
            block = src.read(8 << 20)
            if not block:
                break
            digest.update(block)
            progress(src.tell() * 10 // total, "计算文件摘要")
        sha = digest.hexdigest()
        dest = shlex.quote("/sdcard/Movies/" + path.name)
        part = "/sdcard/Movies/.questpanel-" + sha + ".part"
        # 文件名始终经过引用，临时文件只用十六进制摘要。
        info = adb.shell(f"mkdir -p /sdcard/Movies && if [ -e {dest} ]; then echo exists; "
                         f"elif [ -f {part} ]; then stat -c %s {part}; else echo 0; fi").strip()
        if info == "exists":
            raise FileExistsError("头显已有同名文件，未覆盖")
        offset = int(info)
        if not 0 <= offset <= total:
            raise ValueError("临时文件大小异常")
        src.seek(offset)
        while offset < total:
            checkpoint()
            data = src.read(min(16 << 20, total - offset))
            if not data:
                raise IOError("源文件发生变化")
            # -T 关闭伪终端，原样传输二进制数据。失败后按实际文件长度继续。
            cmd = adb._build_cmd(["shell", "-T", f"cat >> {part}"])
            result = subprocess.run(cmd, input=data, capture_output=True, timeout=120,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode:
                raise IOError(result.stderr.decode("utf8", "replace")[:200] or "传输中断")
            offset += len(data)
            progress(10 + offset * 85 // total, f"{offset / 1048576:.1f} / {total / 1048576:.1f} MB")
        checkpoint()
        progress(96, "核对设备 SHA-256")
        actual = adb.shell(f"sha256sum {part}", timeout=1800).split()
        if not actual or actual[0] != sha:
            # 仅移除本任务的损坏分片，防止重试一直停在相同的错误位置。
            if actual and re.fullmatch("[0-9a-f]{64}", actual[0]):
                adb.shell(f"rm -f {part}")
            raise IOError("摘要不一致，请重试")
        checkpoint()
        adb.shell(f"mv -n {part} {dest} && test ! -e {part}")
        progress(100, "已校验并保存至 Movies")

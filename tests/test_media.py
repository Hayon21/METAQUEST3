"""临时文件和模拟设备验证，不连接头显。"""
import sys
import tempfile
import hashlib
import unittest
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "questpanel"))
from services.media_service import MediaShare, upload


class MediaTests(unittest.TestCase):
    """验证只读链接、拖动播放及分段续传。"""

    def test_range(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "demo.mp4"
            path.write_bytes(b"123456")
            share = MediaShare([path], "127.0.0.1")
            try:
                url = urlsplit(share.url)
                for key, status, data in [(url.path + "0/demo.mp4", 206, b"234"), ("/", 404, None)]:
                    client = HTTPConnection(url.netloc, timeout=3)
                    client.request("GET", key, headers={"Range": "bytes=1-3"})
                    response = client.getresponse()
                    self.assertEqual(response.status, status)
                    if data:
                        self.assertEqual(response.read(), data)
                    client.close()
            finally:
                share.close()

    def test_resume(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "demo.mp4"
            path.write_bytes(b"123456")
            adb = Mock()
            adb.shell.side_effect = ["2", hashlib.sha256(path.read_bytes()).hexdigest(), ""]
            with patch("services.media_service.subprocess.run") as run:
                run.return_value.returncode = 0
                upload(adb, path, lambda: None, Mock())
                self.assertEqual(run.call_args.kwargs["input"], b"3456")
                self.assertIn("mv -n", adb.shell.call_args.args[0])

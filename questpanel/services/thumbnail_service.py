"""通过 Windows 外壳读取本地影音缩略图，不上传文件或加载远程 URL。"""
import ctypes as ct
import os
import uuid
from ctypes import wintypes as wt
from PySide6.QtGui import QImage


def thumbnail(path):
    """工作线程独立初始化 COM，提取图像后释放 GDI 和接口句柄。"""
    if os.name != "nt" or str(path).startswith("\\\\") or not path.is_file():
        return QImage()
    ole = ct.windll.ole32
    if ole.CoInitializeEx(None, 0) not in (0, 1):
        return QImage()
    factory = ct.c_void_p()
    bitmap = wt.HBITMAP()
    try:
        iid = ct.create_string_buffer(uuid.UUID("bcc18b79-ba16-442f-80c4-8a59c30c463b").bytes_le)
        create = ct.windll.shell32.SHCreateItemFromParsingName
        create.argtypes = [wt.LPCWSTR, ct.c_void_p, ct.c_void_p, ct.POINTER(ct.c_void_p)]
        if create(str(path.resolve()), None, iid, ct.byref(factory)) != 0:
            return QImage()
        # IShellItemImageFactory 继承 IUnknown，第四个方法为 GetImage。
        table = ct.cast(factory, ct.POINTER(ct.POINTER(ct.c_void_p))).contents
        get_image = ct.WINFUNCTYPE(ct.c_long, ct.c_void_p, wt.SIZE, wt.UINT,
                                   ct.POINTER(wt.HBITMAP))(table[3])
        if get_image(factory, wt.SIZE(192,108), 8, ct.byref(bitmap)) == 0 and bitmap.value:
            return QImage.fromHBITMAP(bitmap.value).copy()
        return QImage()
    finally:
        if bitmap.value:
            ct.windll.gdi32.DeleteObject(bitmap)
        if factory.value:
            ct.WINFUNCTYPE(wt.ULONG, ct.c_void_p)(table[2])(factory)
        ole.CoUninitialize()

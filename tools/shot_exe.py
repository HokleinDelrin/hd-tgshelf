# -*- coding: utf-8 -*-
"""对**已发布的 exe** 截图：启动 → 等它把列表拉回来 → 按窗口客户区裁一张 PNG。

    python tools\\shot_exe.py docs\\gui-03-exe-main.png --wait 14

坐标说明：本进程不是 DPI aware（GetSystemMetrics 给逻辑像素），而 ImageGrab 给物理像素，
所以统一乘 full.size / GetSystemMetrics(0) 换算，别再靠 winfo_* 猜。
"""
from __future__ import annotations

import argparse
import ctypes
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

from PIL import ImageGrab

EXE = Path(r"C:\All\Software\TgShelf\TG网盘.exe")
TITLE = "TG网盘 — Telegram 网盘"


def find_window(title: str, tries: int = 160) -> int:
    u = ctypes.windll.user32
    for _ in range(tries):
        hwnd = u.FindWindowW(None, title)
        if hwnd:
            return hwnd
        time.sleep(0.25)
    return 0


def print_window(hwnd: int):
    """用 PrintWindow 直接把窗口画进位图：不受遮挡、不需要窗口在前台。"""
    from PIL import Image
    u = ctypes.windll.user32
    g = ctypes.windll.gdi32
    rect = wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w < 100 or h < 100:
        return None

    class BMIH(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                    ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    hdc = u.GetDC(hwnd)
    mem = g.CreateCompatibleDC(hdc)
    bmp = g.CreateCompatibleBitmap(hdc, w, h)
    g.SelectObject(mem, bmp)
    ok = u.PrintWindow(hwnd, mem, 2)                 # PW_RENDERFULLCONTENT
    bi = BMIH()
    bi.biSize = ctypes.sizeof(BMIH)
    bi.biWidth, bi.biHeight = w, -h
    bi.biPlanes, bi.biBitCount = 1, 32
    buf = ctypes.create_string_buffer(w * h * 4)
    g.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
    g.DeleteObject(bmp)
    g.DeleteDC(mem)
    u.ReleaseDC(hwnd, hdc)
    if not ok:
        return None
    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
    return img


def grab_screen_crop(hwnd: int):
    u = ctypes.windll.user32
    rect = wintypes.RECT()
    u.GetClientRect(hwnd, ctypes.byref(rect))
    pt = wintypes.POINT(0, 0)
    u.ClientToScreen(hwnd, ctypes.byref(pt))
    full = ImageGrab.grab()
    scale = full.size[0] / float(u.GetSystemMetrics(0))
    box = (int(pt.x * scale), int(pt.y * scale),
           int((pt.x + rect.right) * scale), int((pt.y + rect.bottom) * scale))
    return full.crop(box)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--wait", type=float, default=14.0)
    a = ap.parse_args()

    proc = subprocess.Popen([str(EXE), "gui", "--autoclose", str(int(a.wait + 8))],
                            cwd=str(EXE.parent))
    hwnd = find_window(TITLE)
    if not hwnd:
        print("找不到窗口，exe 可能没起来")
        proc.terminate()
        return 1
    print("hwnd =", hwnd)
    time.sleep(a.wait)

    u = ctypes.windll.user32
    if not u.IsWindow(hwnd):
        print("窗口已经关掉了（autoclose 太短？）")
        return 1
    u.ShowWindow(hwnd, 9)                                    # SW_RESTORE
    u.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0003)             # HWND_TOPMOST, NOMOVE|NOSIZE
    u.BringWindowToTop(hwnd)
    u.SetForegroundWindow(hwnd)
    time.sleep(1.5)

    img = print_window(hwnd)
    src = "PrintWindow"
    if img is None or img.getextrema()[0][1] == 0:
        img = grab_screen_crop(hwnd)
        src = "screen-crop"
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    print("saved %s  %dx%d  %d bytes  via %s"
          % (out, img.size[0], img.size[1], out.stat().st_size, src))
    try:
        proc.wait(timeout=40)
    except subprocess.TimeoutExpired:
        proc.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""扫码登录面板的离屏冒烟测试：不联网，只验「按钮/二维码区域/窗口底边」。

跑法：python tools\\qr_smoke.py
输出：GEO 行（窗口底边 vs 工作区底边）、二维码矩阵尺寸、状态框内容、qr_smoke.png
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tkinter as tk                       # noqa: E402

import tgshelf as t                        # noqa: E402


class StubApp:
    """LoginPanel 只用这几个属性；done() 的收尾逻辑这里不触发。"""

    def __init__(self, root):
        self.root = root
        self.args = None
        self.client = None
        self.login_panel = None
        self.chat = "me"
        self.lbl_chat = tk.Label(root)
        self.ui_cfg = {}

    def submit(self, coro):
        coro.close()
        raise RuntimeError("smoke test 里没有 loop")

    def status(self, text):
        print("STATUS", text)

    def on_refresh(self):
        print("REFRESH")

    def apply_login_state(self, res, err=""):
        print("APPLY_LOGIN_STATE", res)


def main() -> int:
    root = tk.Tk()
    # 不能 withdraw()：LoginPanel 是 root 的 transient 子窗，root 隐藏时子窗不会 map
    root.geometry("200x100+-3000+-3000")
    app = StubApp(root)
    p = t.LoginPanel(app)
    p.win.deiconify()
    p.win.lift()
    root.update()

    note0 = p.geometry_note
    print("BEFORE_QR", note0, "| geo", p.win.geometry())

    url = "tg://login?token=" + "A" * 24
    p.qr_area(True)                       # 点「扫码登录」后做的事
    p.qr_paint(url)
    root.update()
    time.sleep(0.6)
    root.update()

    print("AFTER_QR", p.geometry_note, "| geo", p.win.geometry())
    print("QR_URL", p.var_qr_url.get()[:40], "...")
    print("REPORT", p.txt_report.get("1.0", "end").strip().replace("\n", " | "))
    print("CANVAS_ITEMS", len(p.cv_qr.find_all()))
    print("BUTTON", p.btn_qr.cget("text"))

    shot = ROOT / "tools" / "qr_smoke.png"
    try:
        from PIL import ImageGrab
        x, y = p.win.winfo_rootx(), p.win.winfo_rooty()
        w, h = p.win.winfo_width(), p.win.winfo_height()
        ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(shot)
        print("SHOT", shot, shot.stat().st_size)
    except Exception as e:
        print("SHOT_FAIL", type(e).__name__, e)

    p.qr_area(False)
    root.update()
    print("AFTER_HIDE", p.geometry_note, "| geo", p.win.geometry())
    p.close()
    root.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

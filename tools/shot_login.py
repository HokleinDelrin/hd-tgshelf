# -*- coding: utf-8 -*-
"""验收截图：登录面板三态（默认 / 校验失败 / 状态检查结果）。

    python tools\\shot_login.py docs

不联网：第 3 张的三行是**注入的演示数据**（真跑 do_check 需要真 session + 代理），
避免把真实账号的手机尾号/用户名截进仓库。窗口临时置顶，抓完自己退出。
"""
from __future__ import annotations

import contextlib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tkinter as tk  # noqa: E402

import tgshelf as T  # noqa: E402


def capture_window(win, out: Path) -> tuple[int, int]:
    """抓窗口矩形存 PNG（优先 win32 GetWindowRect：含标题栏；拿不到退回 Tk 度量）。"""
    from PIL import ImageGrab
    import ctypes
    from ctypes import wintypes

    full = ImageGrab.grab()
    # ImageGrab 给物理像素，tk / GetWindowRect 给逻辑像素：1.25 缩放下必须换算，
    # 否则裁出来会偏左上一截（上一版就是这么截成 596 宽、右边被切掉的）。
    sx = full.size[0] / float(win.winfo_screenwidth())
    sy = full.size[1] / float(win.winfo_screenheight())
    box = None
    try:
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        rect = wintypes.RECT()
        pt = wintypes.POINT(0, 0)
        if ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(rect)) \
                and rect.right > 1 and ctypes.windll.user32.ClientToScreen(
                    hwnd, ctypes.byref(pt)):
            box = (int(pt.x * sx), int(pt.y * sy),
                   int((pt.x + rect.right) * sx), int((pt.y + rect.bottom) * sy))
    except Exception:
        box = None
    if box is None:
        x, y = win.winfo_rootx(), win.winfo_rooty()
        box = (int(x * sx), int(y * sy),
               int((x + win.winfo_width()) * sx), int((y + win.winfo_height()) * sy))
    out.parent.mkdir(parents=True, exist_ok=True)
    img = full.crop(box)
    img.save(out)
    return img.size


def pump(root, win, ms: int = 400) -> None:
    end = time.time() + ms / 1000.0
    while time.time() < end:
        root.update()
        time.sleep(0.02)


def demo_report() -> dict:
    """第 3 张要展示的「登录状态失效」场景（注入数据，不连网）。"""
    sess_file, exists = T.session_file_for(T.SESSION)
    line1 = ("session：%s —— 存在，修改于 %s" % (sess_file, T._fmt_mtime(sess_file))
             if exists else "session：%s —— 不存在" % sess_file)
    return {
        "ok": False,
        "level": "error",
        "lines": [
            line1,
            "GetMe：失败 —— RuntimeError: 连不上 Telegram（代理 socks5://127.0.0.1:7897）",
            "代理：socks5://127.0.0.1:7897 —— 不通",
        ],
        "advice": "代理不通：先开 Clash/V2Ray（默认 127.0.0.1:7897），"
                  "或 set TG_PROXY=socks5://127.0.0.1:7897 后重开。",
        "api_changed": False,
    }


def main() -> int:
    out_dir = Path(sys.argv[1] if len(sys.argv) > 1 else "docs")
    out_dir.mkdir(parents=True, exist_ok=True)

    root = tk.Tk()
    T._utf8()
    # 不能用 root.withdraw()：Tk 会把 Toplevel 一起 withdraw（state=withdrawn、rect=1x1）。
    # 让 root 全透明，面板才真正 map 到屏幕上。
    with contextlib.suppress(Exception):
        root.attributes("-alpha", 0.0)
    app = T.GuiApp(root, chat=T.chat_default(), args=T.build_parser().parse_args(["gui"]))
    T.gui_build(app)
    print(app.geometry_note)
    print(app.theme_note)

    panel = T.LoginPanel(app)
    panel.win.deiconify()
    panel.win.lift()
    try:
        panel.win.attributes("-topmost", True)
    except Exception:
        pass
    print(panel.geometry_note)
    # api_id 不原样进仓库截图：只露前 4 位（它和 api_hash 一起才是凭据）。
    if panel.saved_api_id:
        panel.var_api_id.set(str(panel.saved_api_id)[:4] + "••••")
    pump(root, panel.win, 500)

    # 1) 默认态：+86 中国大陆、号码空、按钮置灰
    out1 = out_dir / "gui-04-login-panel.png"
    size1 = capture_window(panel.win, out1)
    print("1) %s %dx%d  国家=%r 预览=%r 按钮=%r"
          % (out1, size1[0], size1[1], panel.var_country.get(),
             panel.var_preview.get(), str(panel.btn_send.cget("state"))))

    # 2) 校验失败：号码带了 + 和国家码 → 红字提示 + 按钮置灰
    panel.var_local.set("+86 138")
    pump(root, panel.win, 350)
    out2 = out_dir / "gui-05-login-invalid.png"
    size2 = capture_window(panel.win, out2)
    print("2) %s %dx%d  预览=%r 提示=%r 按钮=%r"
          % (out2, size2[0], size2[1], panel.var_preview.get(),
             panel.var_hint.get(), str(panel.btn_send.cget("state"))))

    # 3) 状态检查结果：三行事实 + 建议（演示数据）
    panel.var_local.set("13800000000")
    rep = demo_report()
    panel.show_report(rep)
    pump(root, panel.win, 350)
    out3 = out_dir / "gui-06-login-check.png"
    size3 = capture_window(panel.win, out3)
    print("3) %s %dx%d  文本末行=%r" % (out3, size3[0], size3[1],
                                     panel.txt_report.get("1.0", "end").strip()
                                     .splitlines()[-1][:50]))

    panel.close()
    app.shutdown()
    root.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(main())

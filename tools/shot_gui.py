# -*- coding: utf-8 -*-
"""验收截图：起一个真 GUI，等它把数据拉回来，用 Pillow 抓窗口区域存 PNG。

    python tools\\shot_gui.py docs\\gui-01-main.png --wait 9          # 真实运行（联网读列表）
    python tools\\shot_gui.py docs\\gui-02-sort-search.png --demo     # 假数据演示排序+搜索

窗口会临时置顶，截完自己退出，不留进程。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tkinter as tk  # noqa: E402

import tgshelf as T  # noqa: E402


def capture_window(root, out: Path) -> tuple[int, int]:
    """抓窗口客户区并存 PNG。DPI 缩放（tk 逻辑像素 vs 屏幕物理像素）在这里统一。"""
    from PIL import ImageGrab
    import ctypes
    from ctypes import wintypes
    hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
    rect = wintypes.RECT()
    ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(rect))
    pt = wintypes.POINT(0, 0)
    ctypes.windll.user32.ClientToScreen(hwnd, ctypes.byref(pt))
    full = ImageGrab.grab()                       # 物理像素
    sx = full.size[0] / float(root.winfo_screenwidth())
    sy = full.size[1] / float(root.winfo_screenheight())
    x, y = int(pt.x * sx), int(pt.y * sy)
    w, h = int(rect.right * sx), int(rect.bottom * sy)
    out.parent.mkdir(parents=True, exist_ok=True)
    img = full.crop((x, y, x + w, y + h))
    img.save(out)
    return img.size


def demo_entries() -> list:
    now = T.datetime.now(T.timezone.utc)

    def mk(i, name, size, mins, topic="文档"):
        return T.Entry(9000 + i, name, size,
                       T.datetime.fromtimestamp(now.timestamp() - mins * 60, T.timezone.utc),
                       topic_id=3, topic=topic)

    return [
        mk(1, "2026-11-20 整机备份.zip", 3_400_000_000, 5),
        mk(2, "会议录屏.mp4", 812_000_000, 40, "视频"),
        mk(3, "invoice-2026-11.pdf", 240_000, 90),
        mk(4, "照片打包-三亚.zip", 1_200_000_000, 150, "照片"),
        mk(5, "tgshelf-1.0.0.zip", 94_000_000, 220),
        mk(6, "读书笔记.md", 12_000, 300),
    ]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--wait", type=float, default=9.0)
    ap.add_argument("--demo", action="store_true",
                    help="注入假数据演示「点表头排序 + 搜索过滤」（不联网）")
    a = ap.parse_args()

    root = tk.Tk()
    args = T.build_parser().parse_args(["gui"])
    app = T.GuiApp(root, chat=T.chat_default(), args=args)
    T.gui_build(app)
    print(app.geometry_note)
    print(app.theme_note)

    if a.demo:
        app.apply_login_state({"ok": True, "id": 1, "name": "冰冰", "username": "",
                               "phone": "+8613800003951"})
        app.entries = demo_entries()
        app.groups = {3: app.entries}
        app.sort_col, app.sort_desc = "name", True          # 文件名 ▼
        app.var_search.set("zip")                            # 命中 2 / 共 6
        app.render_files(None)
        app.lbl_count.configure(text="6 个文件 / 5.51 GB")
        app.status("演示：点「文件名」表头 → 降序；搜索框输入 zip → 命中 3 / 共 6")
    else:
        root.after(150, app.bootstrap)

    def shot() -> None:
        root.update_idletasks()
        root.lift()
        with_ctx = {}
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        root.after(200, do_grab)

    def do_grab() -> None:
        root.update_idletasks()
        root.update()
        out = Path(a.out)
        size = capture_window(root, out)
        print("saved %s  %dx%d  %d bytes" % (out, size[0], size[1], out.stat().st_size))
        print("login=%r btn_login_visible=%r match=%r queue=%r"
              % (app.lbl_me.cget("text"), bool(app.btn_login.winfo_manager()),
                 app.lbl_match.cget("text"), app.var_queue.get()))
        for name in ("identity", "lbl_me", "btn_logout", "btn_login",
                     "lbl_queue", "btn_cancel", "lbl_status", "progress"):
            wdg = getattr(app, name, None)
            if wdg is None:
                continue
            print("  %-11s manager=%-6r mapped=%-5r x=%-4d y=%-4d w=%-4d h=%d"
                  % (name, wdg.winfo_manager(), bool(wdg.winfo_ismapped()),
                     wdg.winfo_x(), wdg.winfo_y(), wdg.winfo_width(), wdg.winfo_height()))
        try:
            app.shutdown()
        except Exception:
            pass
        root.destroy()

    root.after(int(a.wait * 1000), shot)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""下载链路实测（真联网）：挑列表里最小的文件下载一次，验证

  1. 落点用的是「保存到」里的目录（默认 %USERPROFILE%\\Downloads\\TG网盘）
  2. 分片并行 download_file_parallel 真能收完并改名（无 .part 残留）
  3. 队列状态栏在那段时间里有「队列 / 进行中」字样

    python tools\\test_download.py

跑完会把 ui_settings.json 的 confirm_download 复原成 true。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tkinter as tk  # noqa: E402

import tgshelf as T  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cancel-after", type=float, default=0.0,
                    help="下大文件并在 N 秒后点「取消」，验证分片循环被中断 + .part 清理")
    a = ap.parse_args()

    root = tk.Tk()
    args = T.build_parser().parse_args(["gui"])
    app = T.GuiApp(root, chat=T.chat_default(), args=args)
    T.gui_build(app)
    app.ui_cfg = T.ui_settings_save(confirm_download=False)     # 测试不弹确认框
    print("dest =", app.dest)

    res: dict = {"ok": None, "job": None, "t0": 0.0, "queue_seen": set()}

    def poll() -> None:
        job = res["job"]
        if job is not None:
            res["queue_seen"].add(app.var_queue.get())
            if job.state in ("完成", "失败", "已取消"):
                res["ok"] = job.state
                return
        if time.monotonic() - res["t0"] > 180:
            res["ok"] = "超时"
            return
        root.after(300, poll)

    def start() -> None:
        cand = [e for e in app.entries if e.size]
        if not cand:
            res["ok"] = "列表为空"
            return
        e = (max(cand, key=lambda x: x.size) if a.cancel_after
             else min(cand, key=lambda x: x.size))
        print("pick: %s  %s  msg_id=%d" % (e.name, T.human_size(e.size), e.msg_id))
        res["t0"] = time.monotonic()
        app.enqueue_download(e)
        res["job"] = app.job
        if a.cancel_after:
            root.after(int(a.cancel_after * 1000), app.on_cancel_download)
        poll()

    root.after(200, app.bootstrap)
    root.after(9000, start)
    root.after(200_000, root.destroy)          # 硬兜底
    root.mainloop()

    job = res["job"]
    print("state =", res["ok"])
    if job is not None:
        final = Path(job.dest) / job.name
        part = Path(str(final) + ".part")
        print("dest  = %s" % job.dest)
        print("file  = %s  exists=%s  size=%s  远端=%s  .part残留=%s"
              % (final, final.exists(),
                 T.human_size(final.stat().st_size) if final.exists() else "-",
                 T.human_size(job.entry.size), part.exists()))
        print("queue_lines_seen = %s" % sorted(res["queue_seen"]))
    T.ui_settings_save(confirm_download=True)
    if a.cancel_after:
        ok = (res["ok"] == "已取消" and job is not None
              and not (Path(job.dest) / job.name).exists()
              and not (Path(str(Path(job.dest) / job.name) + ".part")).exists())
        print("取消后：目标文件存在=%s  .part 存在=%s"
              % ((Path(job.dest) / job.name).exists() if job else "-",
                 (Path(str(Path(job.dest) / job.name) + ".part")).exists() if job else "-"))
    else:
        ok = (res["ok"] == "完成" and job is not None
              and (Path(job.dest) / job.name).exists()
              and (Path(job.dest) / job.name).stat().st_size == job.entry.size)
    print("RESULT:", "OK" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""测下载速度：默认代理 vs 直连 vs 多连接并发（同一文件）。"""
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import tgshelf  # noqa: E402

BUCKET = 4451716465
TARGET = 161          # 1.剧情-Vol.0(序章).zip 9.4MB
DEST = ROOT / "tmp_dl" / "speed"


async def once(skip_proxy: bool, tag: str):
    class A:
        proxy = ""
        no_proxy = skip_proxy
    args = A()
    dest = DEST / tag
    dest.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    try:
        async with tgshelf.open_client(args) as client:
            t_conn = time.time() - t0
            peer = await client.get_entity(BUCKET)
            msg = await client.get_messages(peer, ids=TARGET)
            p = await asyncio.wait_for(
                client.download_media(msg, file=str(dest / (msg.file.name or "x"))),
                timeout=300)
            dt = time.time() - t0
            size = Path(p).stat().st_size
            print(f"{tag}: conn={t_conn:.1f}s total={dt:.1f}s {size} B "
                  f"-> {size/dt/1024:.0f} KB/s")
            Path(p).unlink()
    except Exception as e:
        print(f"{tag}: FAIL {type(e).__name__}: {e}")


async def main():
    await once(False, "proxy")
    await once(True, "direct")


asyncio.run(main())

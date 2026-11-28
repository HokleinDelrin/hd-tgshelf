# -*- coding: utf-8 -*-
"""测并发下载吞吐：N 个独立连接各取同一文件的不同片段，看聚合速度。"""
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
TARGET = 161           # 9.4MB
SLICE = 1_600_000
N = 6


async def main():
    clients = []
    extra = await tgshelf.open_extra_clients(None, N)
    clients = extra
    peer = None
    async for d in clients[0].iter_dialogs():
        if (d.title or "") == "tgshelf":
            peer = d.entity
            break
    if peer is None:
        raise SystemExit("bucket dialog not found on extra client")
    msg = await clients[0].get_messages(peer, ids=TARGET)
    print("file:", msg.file.name, msg.file.size,
          "doc_id:", msg.document.id, "dc:", msg.document.dc_id)

    async def grab(c, off, tag):
        got = 0
        t0 = time.time()
        try:
            async for chunk in c.iter_download(msg, offset=off, limit=SLICE):
                got += len(chunk)
        except Exception as e:
            print(f"  {tag} err {type(e).__name__}: {e}")
        return got, time.time() - t0

    t0 = time.time()
    res = await asyncio.gather(*[grab(c, i * SLICE, f"s{i}") for i, c in enumerate(clients)])
    dt = max(r[1] for r in res)
    total = sum(r[0] for r in res)
    print(f"parallel N={N}: {total} B in {dt:.1f}s -> {total/dt/1024:.0f} KB/s "
          f"({total/dt/1024/1024:.2f} MB/s)")
    for c in clients:
        await c.disconnect()


asyncio.run(main())

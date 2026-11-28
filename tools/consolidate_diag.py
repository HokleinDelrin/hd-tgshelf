# -*- coding: utf-8 -*-
"""诊断：列桶内文件消息（含桶内 msg_id），按话题，并测一次小文件下载速度。"""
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
CFG = json.loads((ROOT / "bucket.json").read_text(encoding="utf-8"))
TOPICS = {k: v for k, v in CFG["topics"].items() if k != "General"}


async def main():
    async with tgshelf.open_client(None) as client:
        peer = await client.get_entity(BUCKET)
        per = {}
        allf = []
        for name, tid in TOPICS.items():
            items = []
            async for m in client.iter_messages(peer, reply_to=tid):
                f = getattr(m, "file", None)
                if not f:
                    continue
                items.append({"tid": tid, "id": m.id, "name": f.name or f"<photo {m.id}>",
                              "size": int(f.size or 0)})
            per[name] = len(items)
            allf += items
        print("per-topic:", per, "total", len(allf))

        small = sorted([x for x in allf if 0 < x["size"] < 3_000_000],
                       key=lambda x: x["size"])
        pick = small[-1]
        print("probe:", pick)
        dest = ROOT / "tmp_dl" / "diag"
        dest.mkdir(parents=True, exist_ok=True)
        msg = await client.get_messages(peer, ids=pick["id"])
        t0 = time.time()
        out = await asyncio.wait_for(
            client.download_media(msg, file=str(dest / pick["name"]), progress_callback=None),
            timeout=120)
        dt = time.time() - t0
        p = Path(out)
        print(f"downloaded {p.name} {p.stat().st_size}B in {dt:.1f}s "
              f"({p.stat().st_size/dt/1024:.0f} KB/s)")
        print("bucket files json:", json.dumps(allf, ensure_ascii=False)[:400])


asyncio.run(main())

# -*- coding: utf-8 -*-
"""收尾计数：桶总量、分话题计数、源对话消息数是否未变（不下载任何文件）。"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import tgshelf  # noqa: E402

BUCKET = 4451716465
STATE = ROOT / "state" / "consolidate"
SRC_IDS = {"Work in class": -4965002510, "Galgame": -1002931098046,
           "💾": -4707309822, "Pictures": -4854194654,
           "Some tools and softwares": -1002852648885,
           "hh": -1002950055949, "文档": -1002994021479}


async def main():
    cfg = json.loads((ROOT / "bucket.json").read_text(encoding="utf-8"))
    topics = {k: v for k, v in cfg["topics"].items() if k != "General"}
    baseline = json.loads((STATE / "baseline.json").read_text(encoding="utf-8"))
    out = {"topics_cfg": cfg["topics"]}
    async with tgshelf.open_client(None) as client:
        peer = await client.get_entity(BUCKET)
        out["bucket_total"] = (await client.get_messages(peer, limit=0)).total
        per = {}
        for name, tid in topics.items():
            n, tot = 0, 0
            async for m in client.iter_messages(peer, reply_to=tid):
                f = getattr(m, "file", None)
                if not f:
                    continue
                n += 1
                tot += int(f.size or 0)
            per[name] = {"files": n, "bytes": tot}
        out["per_topic"] = per
        after = {}
        for t, did in SRC_IDS.items():
            ent = await client.get_entity(did)
            after[t] = (await client.get_messages(ent, limit=0)).total
        out["baseline"], out["after"] = baseline, after
        out["unchanged"] = all(baseline.get(k) == v for k, v in after.items())
    (STATE / "verify.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("bucket_total", "per_topic", "unchanged")},
                     ensure_ascii=False, indent=1))
    print("baseline:", baseline)
    print("after   :", out["after"])


asyncio.run(main())

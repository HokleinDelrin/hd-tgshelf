# -*- coding: utf-8 -*-
"""只读盘点：源对话文件清单 + 各对话消息总数基线 + 桶现状。

输出 state/consolidate/inventory.json 与 state/consolidate/baseline.json
不复制、不删除、不发送任何消息。
"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import tgshelf  # noqa: E402

OUT = ROOT / "state" / "consolidate"
OUT.mkdir(parents=True, exist_ok=True)

# 自建文件桶（creator=True）。OtherGames 已知为空，仍会扫一遍做验证。
SOURCES = [
    ("Work in class", -4965002510),
    ("Galgame", -1002931098046),
    ("💾", -4707309822),
    ("Pictures", -4854194654),
    ("Some tools and softwares", -1002852648885),
    ("hh", -1002950055949),
    ("文档", -1002994021479),
    ("OtherGames", -1002995000000),
]
BUCKET = 4451716465
SUBSCRIBED = [
    "黄油中心", "淫叔馆", "黄油仓库", "里番", "黄油分享",
]


def file_meta(m):
    f = getattr(m, "file", None)
    if not f:
        return None
    name = f.name or ""
    return {
        "name": name,
        "size": int(f.size or 0),
        "ext": (getattr(f, "ext", "") or "").lower(),
        "mime": getattr(f, "mime_type", "") or "",
        "id": m.id,
        "date": m.date.isoformat() if m.date else "",
        "grouped_id": getattr(m, "grouped_id", None),
    }


async def main():
    async with tgshelf.open_client(None) as client:
        me = await client.get_me()
        print(f"login: {me.id} @{me.username} {me.first_name}")

        inv = {}
        baseline = {}
        for title, did in SOURCES:
            entry = {"id": did, "title": title}
            try:
                ent = await client.get_entity(did)
                entry["resolved_title"] = getattr(ent, "title", "")
                entry["creator"] = bool(getattr(ent, "creator", False))
                msgs = await client.get_messages(ent, limit=0)
                entry["total_messages"] = msgs.total
                baseline[title] = msgs.total
                files = []
                async for m in client.iter_messages(ent):
                    meta = file_meta(m)
                    if meta:
                        files.append(meta)
                entry["file_count"] = len(files)
                entry["files"] = files
                print(f"{title:<26} total={msgs.total:<6} files={len(files)}")
            except Exception as e:
                entry["error"] = f"{type(e).__name__}: {e}"
                print(f"{title:<26} ERROR {type(e).__name__}: {e}")
            inv[title] = entry

        # 桶现状
        bucket = {}
        try:
            b = await client.get_entity(BUCKET)
            bm = await client.get_messages(b, limit=0)
            bucket["title"] = getattr(b, "title", "")
            bucket["total_messages"] = bm.total
            from telethon.tl.functions.channels import GetForumTopicsRequest
            try:
                t = await client(GetForumTopicsRequest(
                    channel=b, offset_date=None, offset_id=0, offset_topic=0, limit=100))
                bucket["topics"] = [
                    {"id": x.id, "title": x.title, "closed": x.closed}
                    for x in t.topics
                ]
            except Exception as e:
                bucket["topics_error"] = f"{type(e).__name__}: {e}"
            print(f"BUCKET total={bm.total} topics={bucket.get('topics')}")
        except Exception as e:
            bucket["error"] = f"{type(e).__name__}: {e}"
            print(f"BUCKET ERROR {e}")

        # 订阅频道（只记录数量，不动）
        subs = {}
        for name in SUBSCRIBED:
            try:
                d = await client.get_dialogs()
                break
            except Exception:
                pass
        try:
            async for d in client.iter_dialogs():
                t = getattr(d, "title", "") or ""
                if any(s in t for s in SUBSCRIBED):
                    subs[t] = d.id
        except Exception as e:
            subs["_error"] = str(e)

        (OUT / "inventory.json").write_text(
            json.dumps({"sources": inv, "bucket": bucket, "subscribed": subs},
                       ensure_ascii=False, indent=1), encoding="utf-8")
        (OUT / "baseline.json").write_text(
            json.dumps(baseline, ensure_ascii=False, indent=1), encoding="utf-8")
        print("written:", OUT / "inventory.json")


asyncio.run(main())

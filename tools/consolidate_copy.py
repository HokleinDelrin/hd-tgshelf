# -*- coding: utf-8 -*-
"""把 plan.json 里的文件消息按话题转发（复制）进 tgshelf 桶。

- 只 forward，drop_author=True，top_msg_id=<话题 id>；源消息不动、不发消息给人。
- 每批 50 条，批间 sleep 1s；整批失败降级为逐条，失败的记进 failures。
- 话题缺则建，建完回读 GetForumTopicsRequest 写回 bucket.json。
"""
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import tgshelf  # noqa: E402
from telethon.tl.functions.messages import (  # noqa: E402
    CreateForumTopicRequest, GetForumTopicsRequest, ForwardMessagesRequest,
)
from telethon.errors import FloodWaitError  # noqa: E402

BUCKET = 4451716465
WANT = ["学业", "Galgame", "工具", "图片", "其他"]
BATCH = 50
STATE = ROOT / "state" / "consolidate"


async def read_topics(client, peer):
    t = await client(GetForumTopicsRequest(
        peer=peer, offset_date=None, offset_id=0, offset_topic=0, limit=100))
    return {x.title: x.id for x in t.topics}


async def ensure_topics(client, peer):
    existing = await read_topics(client, peer)
    created = {}
    for title in WANT:
        if title in existing:
            continue
        try:
            r = await client(CreateForumTopicRequest(peer=peer, title=title))
            created[title] = r.updates
            print(f"  created topic {title}")
        except FloodWaitError as e:
            print(f"  floodwait {e.seconds}s on create {title}")
            await asyncio.sleep(e.seconds + 2)
            r = await client(CreateForumTopicRequest(peer=peer, title=title))
        await asyncio.sleep(1)
    topics = await read_topics(client, peer)
    return topics, created


async def main():
    d = json.loads((STATE / "plan.json").read_text(encoding="utf-8"))
    plan = d["plan"]
    rows = {(r["src"], r["id"]): r for r in d["rows"] if not r["dup"]}

    async with tgshelf.open_client(None) as client:
        peer = await client.get_entity(BUCKET)
        print(f"bucket: {getattr(peer,'title','')} id={BUCKET}")

        topics, _ = await ensure_topics(client, peer)
        print("topics now:", topics)

        # 写回 bucket.json（保留原有键）
        bp = ROOT / "bucket.json"
        cfg = json.loads(bp.read_text(encoding="utf-8"))
        cfg["topics"] = {**cfg.get("topics", {}), **topics}
        cfg["topics"]["General"] = cfg["topics"].get("General", 1)
        cfg["consolidated"] = "2026-11-20"
        bp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("bucket.json topics:", cfg["topics"])

        # 按 (话题, 源) 分组
        jobs = {}
        for topic in WANT:
            for item in plan["topics"].get(topic, []):
                jobs.setdefault((topic, item["src"]), []).append(item)

        log = {"topics": {}, "failures": [], "batches": 0}
        t0 = time.time()
        for (topic, src), items in jobs.items():
            tid = topics[topic]
            ent = await client.get_entity(
                {"Work in class": -4965002510, "Galgame": -1002931098046,
                 "💾": -4707309822, "Pictures": -4854194654,
                 "Some tools and softwares": -1002852648885,
                 "hh": -1002950055949, "文档": -1002994021479}[src])
            ok = 0
            for i in range(0, len(items), BATCH):
                chunk = items[i:i + BATCH]
                ids = [x["id"] for x in chunk]
                for attempt in (1, 2, 3):
                    try:
                        await client(ForwardMessagesRequest(
                            from_peer=ent, id=ids, to_peer=peer,
                            top_msg_id=tid, drop_author=True,
                        ))
                        ok += len(chunk)
                        log["batches"] += 1
                        break
                    except FloodWaitError as e:
                        print(f"  floodwait {e.seconds}s -> sleep")
                        await asyncio.sleep(e.seconds + 2)
                    except Exception as e:
                        if attempt == 3:
                            # 降级逐条
                            for x in chunk:
                                try:
                                    await client(ForwardMessagesRequest(
                                        from_peer=ent, id=[x["id"]], to_peer=peer,
                                        top_msg_id=tid, drop_author=True))
                                    ok += 1
                                except Exception as e2:
                                    log["failures"].append(
                                        {"topic": topic, "src": src, "id": x["id"],
                                         "name": x["name"], "error": f"{type(e2).__name__}: {e2}"})
                                await asyncio.sleep(0.4)
                        else:
                            await asyncio.sleep(2)
                await asyncio.sleep(1)
            log["topics"].setdefault(topic, {})[src] = ok
            print(f"  {topic:<9} <- {src:<24} {ok}/{len(items)}")

        log["elapsed_s"] = round(time.time() - t0, 1)
        (STATE / "copy_log.json").write_text(
            json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
        total = sum(v for t in log["topics"].values() for v in t.values())
        print(f"forwarded={total} failures={len(log['failures'])} "
              f"batches={log['batches']} elapsed={log['elapsed_s']}s")
        for f in log["failures"][:10]:
            print("  FAIL", f["topic"], f["src"], f["name"], f["error"])


asyncio.run(main())

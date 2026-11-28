#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""删掉 e2e 测试留下的消息（文件名以 e2e- 开头）。只在验收脚本反复跑时用。

    python tools/purge_e2e.py --chat me [--dry]
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tgshelf as T  # noqa: E402


async def go(a) -> int:
    args = T.build_parser().parse_args(["ls"])
    async with T.open_client(args) as client:
        entity = await T.resolve_entity(client, a.chat)
        ids, titles = [], []
        async for m in client.iter_messages(entity, limit=a.limit):
            f = getattr(m, "file", None)
            name = getattr(f, "name", "") or "" if f else ""
            txt = getattr(m, "message", "") or ""
            if name.startswith(a.prefix) or (not f and pref_hit(txt, a.prefix)):
                ids.append(m.id)
                titles.append(name or txt.splitlines()[0][:40] if txt else name)
        print("命中 %d 条：%s" % (len(ids), ids[:8]))
        if a.dry or not ids:
            return 0
        for i in range(0, len(ids), 100):
            await client.delete_messages(entity, ids[i:i + 100])
        print("已删除 %d 条" % len(ids))
    return 0


def pref_hit(text: str, prefix: str) -> bool:
    return ("《" + prefix) in text or prefix in text


def main() -> int:
    ap = argparse.ArgumentParser(prog="purge_e2e.py")
    ap.add_argument("--chat", default="me")
    ap.add_argument("--prefix", default="e2e-")
    ap.add_argument("--limit", type=int, default=400)
    ap.add_argument("--dry", action="store_true")
    return asyncio.run(go(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())

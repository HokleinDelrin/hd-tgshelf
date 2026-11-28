#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""删掉自己发的压测消息（caption 里带 `dir=_tgshelf_bench` 的那些）。

只动这一种标记，绝不碰别的消息。默认先 dry-run 打印清单：
    python tools/rmbench.py --chat me
真删：
    python tools/rmbench.py --chat me --yes
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tgshelf as ts  # noqa: E402

MARK = "_tgshelf_bench"


def is_bench(e) -> bool:
    """caption 的 dir= 行或正文里带 _tgshelf_bench 就算压测消息（dir 被解析到 e.dir）。"""
    return MARK in (getattr(e, "dir", "") or "") or MARK in (getattr(e, "caption", "") or "")


async def run(args) -> int:
    ns = argparse.Namespace(proxy=args.proxy, no_proxy=args.no_proxy)
    async with ts.open_client(ns) as client:
        ent = await ts.resolve_entity(client, args.chat)
        if args.ids:
            ids = [int(x) for x in args.ids.replace(",", " ").split()]
            print("按 msg_id 删除：%s" % ids)
            if not args.yes:
                print("dry-run：加 --yes 才真删。")
                return 0
            from telethon.tl import functions
            await client(functions.messages.DeleteMessagesRequest(ids, revoke=True))
            print("已删除 msg_id: %s" % ", ".join(str(i) for i in ids))
            return 0
        entries = await ts.fetch_entries(client, ent, limit=None)
        hits = [e for e in entries if is_bench(e)]
        if not hits:
            print("没有 %s 的压测消息（已经删干净了）" % MARK)
            return 0
        print("找到 %d 条（%s）：" % (len(hits), ts.chat_title(ent)))
        for e in hits:
            print("  #%d  %-10s %s" % (e.msg_id, ts.human_size(e.size), e.name))
        if not args.yes:
            print("\ndry-run：加 --yes 才真删。")
            return 0
        from telethon.tl import functions
        await client(functions.messages.DeleteMessagesRequest(
            [e.msg_id for e in hits], revoke=True))
        print("\n已删除 msg_id: %s" % ", ".join(str(e.msg_id) for e in hits))
    return 0


def main() -> int:
    p = argparse.ArgumentParser(prog="rmbench.py")
    p.add_argument("--chat", default="me")
    p.add_argument("--proxy", default="")
    p.add_argument("--no-proxy", action="store_true")
    p.add_argument("--yes", action="store_true", help="真删（否则只列清单）")
    p.add_argument("--ids", default="", help="按 msg_id 删，空格或逗号分隔（例：\"168 169\"）")
    args = p.parse_args()
    ts._utf8()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分卷/合并的真跑验收（会真实连 Telegram、真实上传下载）。

    python tools/e2e_split.py --size-mb 200 --topic 1
    python tools/e2e_split.py --size-mb 2100 --keep

断言（任何一条不满足就非零退出）：
  1. 上传产生的分组消息数 ≥2，且每一卷 < 2 GB，说明消息存在；
  2. 列表里只出现「一行」（group_splits 之后大小是合计）；
  3. 下载自动合并，合并后 sha256 与源文件一致、大小一致，目标目录里没有 .part、
     也没有 .tgshelf-dl-* 临时目录；
  4. 合并中途取消（cancel）→ DownloadCancelled，且同样没有残留。

输出：最后一行是 JSON（机器可读），过程日志走 stderr 之外的标准输出。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tgshelf as T  # noqa: E402

GB = 1024 ** 3
LIMIT = 2 * GB


def log(msg: str) -> None:
    print("[e2e] " + msg, flush=True)


def make_file(path: Path, size_mb: int) -> Path:
    """随机内容分块写入：整份随机是为了让 sha256 有区分度，分块是为了不爆内存。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    left = int(size_mb * 1024 * 1024)
    chunk = 8 * 1024 * 1024
    with open(path, "wb") as f:
        while left > 0:
            n = min(chunk, left)
            f.write(T.os.urandom(n))
            left -= n
    return path


async def notices(client, entity, tid: int, needle: str) -> list[str]:
    out: list[str] = []
    kw = {"limit": 300}
    if tid != T.GENERAL_TOPIC:
        kw["reply_to"] = tid
    async for m in client.iter_messages(entity, **kw):
        txt = getattr(m, "message", "") or ""
        if needle and needle in txt and not getattr(m, "document", None):
            out.append(txt)
    return out


def leftovers(dest: Path) -> list[str]:
    return sorted(p.name for p in dest.iterdir()
                  if p.name.endswith(".part") or p.name.startswith(".tgshelf-dl-"))


async def main_async(a) -> int:
    if a.piece_mb:
        T.SPLIT_PIECE = int(a.piece_mb) * 1024 * 1024
        log("临时单卷上限改成 %s（只为小流量跑通逻辑；产品默认 %s）"
            % (T.human_size(T.SPLIT_PIECE), T.human_size(1900 * 1024 * 1024)))
    args = T.build_parser().parse_args(["ls"])
    tid = int(a.topic)
    src = Path(a.src).expanduser() if a.src else (ROOT / "tmp_e2e" / ("split_%dmb.bin" % a.size_mb))
    if not src.exists() or a.regen:
        log("造测试文件 %s (%d MB)…" % (src, a.size_mb))
        make_file(src, a.size_mb)
    size = src.stat().st_size
    t_sha = time.time()
    sha_src = T.sha256_file(src)
    log("源文件 %s  %s  sha256=%s…  （本地算摘要 %.1fs）"
        % (src.name, T.human_size(size), sha_src[:16], time.time() - t_sha))
    plan = T.split_plan(size)
    if len(plan) < 2:
        log("! 这个大小切不出 2 卷（SPLIT_PIECE=%s），换更大的 --size-mb"
            % T.human_size(T.SPLIT_PIECE))
        return 2

    result: dict = {"src": str(src), "size": size, "sha256": sha_src,
                    "plan_volumes": len(plan)}
    stamp = time.strftime("%H%M%S")
    tag = "e2e-%s-%dmb" % (stamp, a.size_mb)
    name = "%s_%s.bin" % (tag, src.stem[:24])

    async with T.open_client(args) as client:
        entity = await T.resolve_entity(client, a.chat)
        log("→ %s  话题=%s(%d)" % (T.chat_title(entity), T.topic_name(tid), tid))

        # ---------- 1) 上传（自动分卷） ----------
        last = [0.0]

        def cb(sent, total):
            now = time.monotonic()
            if now - last[0] > 3 or sent >= total:
                last[0] = now
                log("  上传 %s / %s  %.1f%%"
                    % (T.human_size(sent), T.human_size(total),
                       (sent / total * 100.0) if total else 0.0))

        info: dict = {}
        # 用带时间戳的名字，避免和历史残留同名文件串成一组；同盘硬链接零拷贝
        work = src
        if src.name != name:
            work = src.parent / name
            with T.contextlib.suppress(Exception):
                if work.exists():
                    work.unlink()
                T.os.link(src, work)          # 硬链接：同一份数据，不复制
            if not work.exists():
                shutil.copyfile(src, work)
        t0 = time.time()
        msg, up, snd, vols = await T.upload_file_auto(
            client, entity, work, dir_="e2e-split", extra="", workers=a.workers,
            topic_id=tid, resume=True, info=info, progress=cb)
        el = time.time() - t0
        log("上传完成：%d 卷，用时 %.1fs，平均 %s" % (vols, el, T.human_speed(size / max(el, 1e-6))))
        result.update(upload_volumes=vols, upload_seconds=round(el, 1),
                      first_msg=msg.id, plan_matches=info.get("split_total") == vols)

        # ---------- 2) 列表：只有一行、每卷 < 2 GB、说明消息存在 ----------
        entries = await T.fetch_entries(client, entity, limit=None, topic_id=tid)
        rows = [e for e in entries if e.name == name]
        if len(rows) != 1:
            log("! 期望列表里只有 1 行，实际 %d 行：%s" % (len(rows), [(e.name, e.size) for e in rows]))
            return 3
        row = rows[0]
        raw = [e for e in entries if e.split_base == name]
        # 每卷真实字节数看 caption 的 bytes=（服务端 file.size 会按 512 KB 块虚高）
        per = sorted(int(p.split_bytes or p.size) for p in row.parts) if row.parts else []
        log("列表行：%s  %s  卷数=%d  各卷=%s"
            % (row.name, T.human_size(row.size), row.split_total,
               [T.human_size(x) for x in per]))
        if not row.parts or row.split_total < 2:
            log("! 没有合并成一组（parts=%d total=%d）" % (len(row.parts), row.split_total))
            return 4
        if any(x >= LIMIT for x in per):
            log("! 有卷 >= 2 GB：%s" % [T.human_size(x) for x in per])
            return 5
        if sum(per) != size or row.size != size:
            log("! 各卷合计 %d / 列表行 %d ≠ 源 %d" % (sum(per), row.size, size))
            return 6
        txt = await notices(client, entity, tid, "《%s》" % name)
        log("说明消息：%d 条" % len(txt))
        if not txt:
            log("! 没有找到人类可读的说明消息")
            return 7
        result.update(list_rows=len(rows), raw_part_rows=len(raw), parts=per,
                      notice=bool(txt), notice_text=txt[0].splitlines()[0][:80])

        # ---------- 3) 下载 → 自动合并 → 校验 ----------
        dest = Path(a.dest).expanduser().resolve()
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)

        def cb2(done, total):
            now = time.monotonic()
            if now - last[0] > 3 or done >= total:
                last[0] = now
                log("  下载 %s / %s" % (T.human_size(done), T.human_size(total)))

        t1 = time.time()
        final, got, sha = await T.download_entry(
            client, entity, row, dest, workers=a.workers, progress=cb2)
        dl = time.time() - t1
        left = leftovers(dest)
        log("下载合并：%s  %s  sha256=%s…  用时 %.1fs  残留=%s"
            % (final.name, T.human_size(got), (sha or "")[:16], dl, left or "无"))
        ok = (final.name == name and got == size and sha == sha_src and not left)
        result.update(download_seconds=round(dl, 1), merged_sha256=sha,
                      sha_match=sha == sha_src, size_match=got == size,
                      leftovers=left, download_ok=ok)
        if not ok:
            log("! 下载合并校验失败")
            return 8

        # ---------- 4) 合并中途取消 → 立即停 + 无残留 ----------
        dest2 = dest.parent / (dest.name + "-cancel")
        shutil.rmtree(dest2, ignore_errors=True)
        dest2.mkdir(parents=True, exist_ok=True)
        ev = threading.Event()
        hits = {"n": 0}

        def cb3(done, total):
            hits["n"] += 1
            if hits["n"] >= 2:
                ev.set()

        cancelled = False
        try:
            await T.download_entry(client, entity, row, dest2, workers=a.workers,
                                   progress=cb3, cancel=ev)
            log("! 取消测试失败：居然下完了")
        except T.DownloadCancelled:
            cancelled = True
        except asyncio.CancelledError:
            cancelled = True
        left2 = leftovers(dest2)
        files2 = sorted(p.name for p in dest2.iterdir())
        log("取消测试：cancelled=%s 目录内容=%s 残留=%s" % (cancelled, files2, left2 or "无"))
        result.update(cancel_ok=bool(cancelled) and not left2 and not files2,
                      cancel_dir=files2)
        if not (cancelled and not left2 and not files2):
            return 9

        # ---------- 清理 ----------
        if not a.keep:
            ids = [p.msg_id for p in row.parts]
            with T.contextlib.suppress(Exception):
                await client.delete_messages(entity, ids)
            log("已删除测试用的 %d 条分卷消息（--keep 可保留）" % len(ids))
        else:
            log("保留测试消息：%s" % [p.msg_id for p in row.parts])

    print("E2E_RESULT " + json.dumps(result, ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="e2e_split.py")
    ap.add_argument("--size-mb", type=int, default=200)
    ap.add_argument("--src", default="")
    ap.add_argument("--chat", default="me")
    ap.add_argument("--topic", type=int, default=T.GENERAL_TOPIC)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--dest", default=str(ROOT / "tmp_e2e" / "dl"))
    ap.add_argument("--keep", action="store_true", help="保留远端测试消息")
    ap.add_argument("--regen", action="store_true", help="重新生成测试文件")
    ap.add_argument("--piece-mb", type=int, default=0,
                    help="临时把单卷上限改成 N MB（小流量跑通分组逻辑用；0=用产品的默认值）")
    a = ap.parse_args()
    try:
        return asyncio.run(main_async(a))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

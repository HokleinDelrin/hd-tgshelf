#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tgshelf 上传吞吐基准。

量三件事，再决定参数：
  1) 到 Telegram DC 的 RTT（PingRequest ×10，取中位数）
  2) 单 part（512 KB）耗时 → 单连接理论上限 = part_size / RTT
  3) part_size 扫描（512 / 1024 / 2048 KB）与并发扫描（4 / 8 / 16 路）

用法：
  python tools/bench.py                          # 全部（含 20 MB 上传扫描）
  python tools/bench.py --skip-upload            # 只测 RTT 和单 part
  python tools/bench.py --size-mb 20 --workers 4 8 16 --part-kb 512
"""
from __future__ import annotations

import argparse
import asyncio
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tgshelf as ts  # noqa: E402


async def bench_rtt(client, n: int = 10) -> dict:
    from telethon.tl import functions
    samples = []
    for i in range(n):
        t0 = time.monotonic()
        await client(functions.PingRequest(ping_id=i + 1))
        samples.append((time.monotonic() - t0) * 1000.0)
    med = statistics.median(samples)
    return {"n": n, "median_ms": med, "min_ms": min(samples), "max_ms": max(samples),
            "samples": samples}


async def bench_single_part(client, part_size: int = ts.PART_SIZE, reps: int = 5) -> dict:
    """顺序发 reps 个 512 KB part，量单块往返耗时（不建消息，服务端临时文件会自己过期）。"""
    from telethon.tl import functions
    data = os.urandom(part_size)
    file_id = 424242424242
    total = reps
    times = []
    for i in range(reps):
        t0 = time.monotonic()
        ok = await client(functions.upload.SaveBigFilePartRequest(file_id, i, total, data))
        dt = time.monotonic() - t0
        if not ok:
            raise RuntimeError("part %d 被拒" % i)
        times.append(dt)
    med = statistics.median(times)
    return {"part_kb": part_size // 1024, "reps": reps, "median_s": med,
            "min_s": min(times), "max_s": max(times),
            "kb_per_s": (part_size / 1024) / med}


def make_file(path: Path, mb: int) -> Path:
    """分块写 mb 大小的随机文件（一次 os.urandom 几十 MB 会吃掉内存峰值）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    chunk = 8 * 1024 * 1024
    left = mb * 1024 * 1024
    with open(path, "wb") as f:
        while left > 0:
            n = min(chunk, left)
            f.write(os.urandom(n))
            left -= n
    return path


async def bench_part_size(client, entity, path: Path, part_kbs: list[int]) -> list[dict]:
    """telethon.upload_file 的 part_size 扫描。>512 KB 会被 telethon 直接拒绝，
    因为 MTProto 的 saveBigFilePart 块偏移是固定的 512 KB。"""
    rows = []
    size = path.stat().st_size
    for kb in part_kbs:
        t0 = time.monotonic()
        try:
            await client.upload_file(str(path), part_size_kb=kb)
            dt = time.monotonic() - t0
            rows.append({"part_kb": kb, "secs": dt, "kbps": size / 1024 / dt, "note": "ok"})
        except Exception as e:
            rows.append({"part_kb": kb, "secs": time.monotonic() - t0, "kbps": 0.0,
                         "note": "%s: %s" % (type(e).__name__, e)})
    return rows


async def bench_workers(client, entity, path: Path, workers_list: list[int]) -> list[dict]:
    """自己实现的并发上传：每档并发各传一次（建消息后立刻删掉，不留垃圾）。"""
    from telethon.tl import functions
    size = path.stat().st_size
    rows = []
    for wk in workers_list:
        t0 = time.monotonic()
        msg, up_secs, send_secs = await ts.upload_file_parallel(
            client, entity, path, caption="[tgshelf] dir=_tgshelf_bench", workers=wk)
        total = time.monotonic() - t0
        rows.append({"workers": wk, "total_s": total, "upload_s": up_secs,
                     "send_s": send_secs, "mbps_upload": size / up_secs / 1048576,
                     "mbps_total": size / total / 1048576, "msg_id": msg.id})
        log_ = "  并发 %2d 路：传输 %.2fs  %.2f MB/s   建消息 %.2fs   总 %.2f MB/s  msg_id=%d" % (
            wk, up_secs, size / up_secs / 1048576, send_secs,
            size / total / 1048576, msg.id)
        print(log_, flush=True)
        try:
            await client(functions.messages.DeleteMessagesRequest([msg.id], revoke=True))
        except Exception as e:
            print("  （删消息失败：%s）" % e, flush=True)
    return rows


async def bench_conns(client, args, entity, path: Path, conns_list: list[int],
                      workers: int) -> list[dict]:
    """并发数扫完发现没用，就查「是不是单连接被限速」：加连接再看总量。

    额外连接用 StringSession（同一个 auth key、独立 TCP），不去抢 session 文件。
    """
    from telethon.tl import functions
    size = path.stat().st_size
    rows = []
    for n in conns_list:
        extras = await ts.open_extra_clients(args, n - 1)
        pool = [client] + extras
        try:
            t0 = time.monotonic()
            msg, up_secs, send_secs = await ts.upload_file_parallel(
                pool, entity, path, caption="[tgshelf] dir=_tgshelf_bench",
                workers=workers)
            total = time.monotonic() - t0
            rows.append({"conns": n, "upload_s": up_secs, "total_s": total,
                         "mbps": size / up_secs / 1048576, "msg_id": msg.id})
            print("  %d 条连接 × %d 路：传输 %.2fs  %.2f MB/s   建消息 %.2fs  msg_id=%d" % (
                n, workers, up_secs, size / up_secs / 1048576, send_secs, msg.id),
                flush=True)
            try:
                await client(functions.messages.DeleteMessagesRequest([msg.id], revoke=True))
            except Exception as e:
                print("  （删消息失败：%s）" % e, flush=True)
        finally:
            await ts.close_clients(extras)
    return rows


def fmt_mbps(kbps: float) -> str:
    return "%.2f MB/s" % (kbps / 1024.0)


async def main(args) -> int:
    print("tgshelf 上传基准", flush=True)
    tags = dict(no_proxy=args.no_proxy, proxy=args.proxy)
    ns = argparse.Namespace(**tags)

    async with ts.open_client(ns) as client:
        entity = await ts.resolve_entity(client, "me")
        print("→ %s" % ts.chat_title(entity), flush=True)

        # 1) RTT
        rtt = await bench_rtt(client, args.rtt_reps)
        print("\n[1] RTT（PingRequest ×%d）" % rtt["n"])
        print("    中位数 %.0f ms   最小 %.0f   最大 %.0f" % (
            rtt["median_ms"], rtt["min_ms"], rtt["max_ms"]), flush=True)

        # 2) 单 part
        sp = await bench_single_part(client, ts.PART_SIZE, reps=args.part_reps)
        print("\n[2] 单 part（%d KB，顺序发 %d 个）" % (sp["part_kb"], sp["reps"]))
        print("    单块耗时 中位数 %.0f ms（%.0f–%.0f）" % (
            sp["median_s"] * 1000, sp["min_s"] * 1000, sp["max_s"] * 1000))
        print("    单块等效吞吐 %s" % fmt_mbps(sp["kb_per_s"]), flush=True)

        # 3) 单连接理论上限
        ceil_bps = ts.PART_SIZE / max(rtt["median_ms"] / 1000.0, 1e-3)
        measured = 242.0 * 1024     # 5 MB 实测 242 KB/s
        print("\n[3] 单连接理论上限 = part_size / RTT = %d KB / %.0f ms = %s" % (
            ts.PART_SIZE // 1024, rtt["median_ms"], fmt_mbps(ceil_bps / 1024)))
        print("    实测（5 MB 上传 21.2 s）= 242 KB/s；"
              "理论上限 / 实测 = %.1f×" % (ceil_bps / measured))
        print("    单块往返实测 %s ⇒ 顺序上传天花板 %s" % (
            fmt_mbps(sp["kb_per_s"]), fmt_mbps(sp["kb_per_s"])))
        auto = ts.auto_workers(rtt["median_ms"])
        print("    自动并发档位：%d 路（RTT %.0f ms）" % (auto, rtt["median_ms"]), flush=True)

        if args.skip_upload:
            return 0

        # 4) part_size 扫描 + 并发扫描（20 MB）
        tmp = ROOT / "tmp_bench_src"
        path = make_file(tmp / "bench_20mb.bin", args.size_mb)
        print("\n[4] 源文件 %s  %.2f MB" % (path.name, path.stat().st_size / 1048576))

        print("\n[4a] telethon.upload_file part_size 扫描")
        rows = await bench_part_size(client, entity, path, args.part_kb)
        for r in rows:
            if r["kbps"]:
                print("    %4d KB/part：%.2fs  %s" % (
                    r["part_kb"], r["secs"], fmt_mbps(r["kbps"])))
            else:
                print("    %4d KB/part：不可用（%s）" % (r["part_kb"], r["note"]))
        print("    结论：MTProto 的 saveBigFilePart 块偏移固定 512 KB，"
              "调大 part_size 不合法（服务端会按 512 KB 切，文件会坏）", flush=True)

        print("\n[4b] 并发扫描（自实现 raw 上传，512 KB/part）")
        wrows = await bench_workers(client, entity, path, args.workers)
        best = max(wrows, key=lambda r: r["mbps_upload"])
        print("    最优：%d 路  %.2f MB/s" % (best["workers"], best["mbps_upload"]), flush=True)

        print("\n[4c] 多连接扫描（同一 auth key，每连接 %d 路）" % args.conn_workers)
        crows = await bench_conns(client, ns, entity, path, args.conns, args.conn_workers)
        bc = max(crows, key=lambda r: r["mbps"])
        print("    最优：%d 条连接  %.2f MB/s" % (bc["conns"], bc["mbps"]), flush=True)
        path.unlink(missing_ok=True)
        try:
            tmp.rmdir()
        except OSError:
            pass
    return 0


def build() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bench.py")
    p.add_argument("--proxy", default="", help="同 tgshelf，默认走系统代理")
    p.add_argument("--no-proxy", action="store_true")
    p.add_argument("--rtt-reps", type=int, default=10)
    p.add_argument("--part-reps", type=int, default=5)
    p.add_argument("--size-mb", type=int, default=20, help="扫描用文件大小（MB）")
    p.add_argument("--part-kb", type=int, nargs="+", default=[512, 1024, 2048])
    p.add_argument("--workers", type=int, nargs="+", default=[4, 8, 16])
    p.add_argument("--conns", type=int, nargs="+", default=[1, 2, 4],
                   help="多连接扫描：各档连接数")
    p.add_argument("--conn-workers", type=int, default=8,
                   help="多连接扫描时每条连接几路并发")
    p.add_argument("--skip-upload", action="store_true", help="只测 RTT / 单 part")
    return p


if __name__ == "__main__":
    ts._utf8()
    args = build().parse_args()
    try:
        raise SystemExit(asyncio.run(main(args)))
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as e:
        print("\n[错误] %s: %s" % (type(e).__name__, e))
        raise SystemExit(1)

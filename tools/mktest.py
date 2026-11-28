#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成自测文件（不进 git）。

默认建两个小文件；要压测大文件用参数：
    python tools/mktest.py --size-mb 500 --name bench_500mb.bin
    python tools/mktest.py --size-mb 1024 --name bench_1gb.bin --out tgshelf/tmp_bench_src

关键：**分块生成**（8 MB 一轮 os.urandom 循环写），
一次 os.urandom(500MB) 会把内存峰值抬到几百 MB，还容易被系统当成异常进程。
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent


def make_random(path: Path, size_mb: int, chunk_mb: int = 8) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    chunk = chunk_mb * 1024 * 1024
    left = size_mb * 1024 * 1024
    with open(path, "wb") as f:
        while left > 0:
            n = min(chunk, left)
            f.write(os.urandom(n))
            left -= n
    return path


def make_small() -> list[Path]:
    b5 = HERE / "tgshelf_test_5mb_tgshelf_test_20261120.bin"
    b5.write_bytes(os.urandom(5 * 1024 * 1024))

    t1 = HERE / "tgshelf_test_1mb_tgshelf_test_20261120.txt"
    chunks, n, i = [], 0, 0
    while n < 1024 * 1024:
        s = f"{i:06d} tgshelf test line abcdefghijklmnopqrstuvwxyz 0123456789\n"
        chunks.append(s)
        n += len(s.encode())
        i += 1
    t1.write_bytes("".join(chunks).encode("utf-8")[: 1024 * 1024])
    return [b5, t1]


def main() -> int:
    ap = argparse.ArgumentParser(prog="mktest.py")
    ap.add_argument("--size-mb", type=int, default=0, help="建一个大文件，单位 MB")
    ap.add_argument("--name", default="", help="大文件名（默认 random_<N>mb.bin）")
    ap.add_argument("--out", default="", help="输出目录（默认 tools/）")
    ap.add_argument("--chunk-mb", type=int, default=8, help="每轮回写多少 MB（默认 8）")
    a = ap.parse_args()

    made: list[Path] = []
    if a.size_mb:
        name = a.name or "random_%dmb.bin" % a.size_mb
        out = Path(a.out).expanduser().resolve() if a.out else HERE
        made.append(make_random(out / name, a.size_mb, a.chunk_mb))
    else:
        made.extend(make_small())

    for p in made:
        print(p.name, p.stat().st_size, p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

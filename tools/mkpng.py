# -*- coding: utf-8 -*-
"""造一张指定大小的真 PNG（随机像素、zlib 压缩，纯标准库）。"""
import os
import struct
import sys
import zlib


def chunk(tag: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def make_png(path: str, target_bytes: int, w: int = 256, h: int = 256) -> int:
    raw = bytearray()
    for y in range(h):
        raw.append(0)                      # filter type 0
        raw.extend(os.urandom(w * 3))      # 随机像素，压不小
    body = zlib.compress(bytes(raw), 1)
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"tEXt", b"Comment\x00" + b"tgshelf topic test")
           + chunk(b"IDAT", body)
           + chunk(b"IEND", b""))
    # 需要的话补一块 tEXt 把体积凑到 target_bytes
    pad = target_bytes - len(png)
    if pad > 12:
        filler = os.urandom(pad - 12).replace(b"\x00", b"x")
        png = (png[:-12] + chunk(b"tEXt", b"Pad\x00" + filler) + png[-12:])
    with open(path, "wb") as f:
        f.write(png)
    return len(png)


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "topic_test.png"
    size = int(sys.argv[2]) if len(sys.argv) > 2 else 200 * 1024
    n = make_png(out, size)
    print("%s  %d bytes (%.1f KB)" % (out, n, n / 1024))

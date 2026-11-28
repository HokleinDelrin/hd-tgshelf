#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 assets/app.ico（打包用）。跑一次就够，产物进 git。

    python tools/mkicon.py
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "app.ico"
BG = (32, 96, 190)
FG = (255, 255, 255)
ACCENT = (94, 186, 255)


def draw(size: int) -> Image.Image:
    s = size * 4                                # 4x 超采样，缩下来边缘干净
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = int(s * 0.22)
    d.rounded_rectangle([0, 0, s - 1, s - 1], radius=r, fill=BG)
    # 云/抽屉：三层横条 = 「架子上摞着的文件」
    for i, (y, w, c) in enumerate(((0.34, 0.52, FG), (0.50, 0.62, FG), (0.66, 0.44, ACCENT))):
        bw = int(s * w)
        bh = int(s * 0.09)
        x = (s - bw) // 2
        yy = int(s * y)
        d.rounded_rectangle([x, yy, x + bw, yy + bh], radius=bh // 2, fill=c)
    # 向上的箭头 = 上传
    cx = s // 2
    ah = int(s * 0.20)
    d.polygon([(cx, int(s * 0.13)), (cx - ah // 2, int(s * 0.13) + ah),
               (cx + ah // 2, int(s * 0.13) + ah)], fill=ACCENT)
    return img.resize((size, size), Image.LANCZOS)


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    sizes = [16, 24, 32, 48, 64, 128, 256]
    imgs = [draw(n) for n in sizes]
    imgs[-1].save(OUT, format="ICO", sizes=[(n, n) for n in sizes],
                  append_images=imgs[:-1])
    print("已生成 %s  %.1f KB  尺寸 %s" % (OUT, OUT.stat().st_size / 1024,
                                          sizes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
